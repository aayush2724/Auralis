"""
auralis/src/api/routes/chat.py
───────────────────────────────────
Route handlers for POST /chat, WS /ws/chat and GET /session/{session_id}.

Authorization
-------------
  POST /chat               → requires role: sales_rep | admin
  WS   /ws/chat            → requires role: sales_rep | admin
  GET  /session/{id}       → requires role: admin

POST /chat
----------
  Request  : ChatRequest(session_id, message)
  Response : ChatResponse

  Handler steps (per spec):
    1. Load or create ConversationMemory for session_id.
    2. Call run_graph(message, memory)  →  GraphState.
    3. Call explain(state)              →  ExplanationResult; attach to response.
    4. Persist session via save_session().
    5. Build and return ChatResponse.

GET /session/{session_id}
--------------------------
  Returns all persisted facts for the session from PostgreSQL as
  SessionFactsResponse. Returns found=False (HTTP 200) if no session exists.

OpenAPI docs
------------
  Both endpoints are fully documented and visible at /docs (Feature 14).
  The Authorize button in Swagger UI accepts the JWT issued by POST /auth/token.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Path,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from pydantic import ValidationError

from src.ab.ab_test import ABVariant, assign_variant, static_response
from src.analytics.tracker import log_event
from src.api.auth import User, create_access_token, get_current_user, get_current_user_from_token, require_roles
from src.memory.cache import allow_rate_limit, consume_ws_ticket, issue_ws_ticket
from src.api.schemas import (
    ChatRequest,
    ChatResponse,
    ExplanationResponse,
    RetrievedDoc,
    SessionFactsResponse,
)
from src.graph.graph import run_graph
from src.memory.db import load_session, save_session
from src.memory.memory import ConversationMemory
from src.utils.explainability import explain
from src.utils.logger import log_request
from src.classifier.shared_model import GeminiRateLimitError, GeminiUnavailableError

logger = logging.getLogger("auralis.api.chat")
router = APIRouter()


async def _run_chat_turn(session_id: str, message: str) -> tuple[ChatResponse, dict]:
    # ── Step 0: Determine A/B variant ──────────────────────────────────────────
    variant = await assign_variant(session_id)

    # ── Step 1: Load or create ConversationMemory ─────────────────────────────
    memory = await ConversationMemory.from_session(session_id)

    if variant == ABVariant.STATIC:
        # ── STATIC branch: return canned pitch, skip the graph ────────────────
        response_text = static_response(message)
        do_handoff = False

        # Build a minimal state dict for logging
        state = {
            "user_input": message,
            "response": response_text,
            "confidence": 0.0,
            "objection": {"label": "neutral", "confidence": 0.0, "triggers": []},
            "sentiment": {"label": "neutral", "score": 0.0, "tone_instruction": ""},
            "persona": {"label": "Unknown", "pitch_angle": ""},
            "strategy": "static_pitch",
            "citations": "",
            "should_handoff": False,
            "handoff_trigger": None,
            "handoff_message": "",
            "retrieved_docs": [],
            "variant": "STATIC",
        }

        memory.add(role="user", content=message)
        memory.add(role="assistant", content=response_text)

        facts = memory.get_facts()
        await save_session(session_id, facts)

        explanation = ExplanationResponse(
            objection_reason="A/B test: STATIC variant — graph skipped.",
            persona_reason="A/B test: STATIC variant — graph skipped.",
            sentiment_reason="A/B test: STATIC variant — graph skipped.",
            strategy_reason="A/B test: STATIC variant — fixed pitch returned.",
            trigger_phrases=[],
            confidence_note="N/A for STATIC variant.",
            handoff_reason=None,
        )

        response = ChatResponse(
            response=response_text,
            objection_label="neutral",
            confidence=0.0,
            sentiment="neutral",
            persona="Unknown",
            strategy="static_pitch",
            citations="",
            should_handoff=False,
            handoff_trigger=None,
            explanation=explanation,
            retrieved_docs=[],
            session_id=session_id,
            memory_context=memory.get_context_string(),
        )
    else:
        # ── ADAPTIVE branch: run the full graph pipeline ───────────────────────
        state = run_graph(message, memory)
        state["variant"] = "ADAPTIVE"

        # When handoff triggered, use the handoff_message as the response.
        do_handoff = bool(state.get("should_handoff", False))
        if do_handoff:
            response_text = state.get("handoff_message") or state.get("response", "")
        else:
            response_text = state.get("response", "")

        exp_dict = explain(state)
        explanation = ExplanationResponse(
            objection_reason=exp_dict["objection_reason"],
            persona_reason=exp_dict["persona_reason"],
            sentiment_reason=exp_dict["sentiment_reason"],
            strategy_reason=exp_dict["strategy_reason"],
            trigger_phrases=exp_dict["trigger_phrases"],
            confidence_note=exp_dict["confidence_note"],
            handoff_reason=exp_dict["handoff_reason"],
        )

        facts = memory.get_facts()
        persona_dict = state.get("persona") or {}
        persona_label = persona_dict.get("label")
        if persona_label:
            facts["persona_label"] = persona_label

        await save_session(session_id, facts)

        objection_dict = state.get("objection") or {}
        sentiment_dict = state.get("sentiment") or {}

        retrieved_docs = [
            RetrievedDoc(
                text=d.get("text", ""),
                source_file=d.get("source_file", ""),
                chunk_index=d.get("chunk_index", -1),
                score=d.get("score", 0.0),
            )
            for d in (state.get("retrieved_docs") or [])
        ]

        response = ChatResponse(
            response=response_text,
            objection_label=objection_dict.get("label", "neutral"),
            confidence=float(state.get("confidence", 1.0)),
            sentiment=sentiment_dict.get("label", "neutral"),
            persona=persona_dict.get("label", "Unknown"),
            strategy=state.get("strategy", "discovery_questions"),
            citations=state.get("citations", ""),
            should_handoff=do_handoff,
            handoff_trigger=state.get("handoff_trigger"),
            explanation=explanation,
            retrieved_docs=retrieved_docs,
            session_id=session_id,
            memory_context=memory.get_context_string(),
        )

    asyncio.create_task(
        log_event(
            session_id=session_id,
            state=state,
            did_convert=bool(response.should_handoff),
        )
    )
    return response, state


def _extract_ws_ticket(websocket: WebSocket) -> str | None:
    offered = [item.strip() for item in websocket.headers.get("sec-websocket-protocol", "").split(",")]
    for item in offered:
        if item.startswith("auralis-ticket.") and len(item) > len("auralis-ticket."):
            return item.removeprefix("auralis-ticket.")
    return None

def _owned_session_id(user: User, supplied: str) -> str:
    value = supplied.strip()
    if not value or len(value) > 128 or any(ord(ch) < 32 for ch in value):
        raise HTTPException(status_code=400, detail="Invalid session identifier")
    return f"{user.id}:{value}"

@router.post("/ws-ticket")
async def create_websocket_ticket(current_user: User = Depends(get_current_user)):
    if current_user.role not in {"sales_rep", "admin"}:
        raise HTTPException(status_code=403, detail="Insufficient role")
    if not await allow_rate_limit(f"ws-ticket:{current_user.id}", limit=10):
        raise HTTPException(status_code=429, detail="Too many WebSocket tickets")
    token = create_access_token({"sub": current_user.id, "email": current_user.email, "role": current_user.role})
    try:
        ticket = await issue_ws_ticket(token, ttl=30)
    except Exception as exc:
        raise HTTPException(status_code=503, detail="WebSocket authentication is unavailable") from exc
    return {"ticket": ticket, "expires_in": 30}


# ─── POST /chat ───────────────────────────────────────────────────────────────


@router.post(
    "/chat",
    response_model=ChatResponse,
    summary="Process a customer utterance and generate a sales response.",
    description=(
        "Runs the utterance through parallel objection / sentiment / persona "
        "classifiers, retrieves supporting evidence from the knowledge base, "
        "selects a negotiation strategy, generates a persona-targeted response, "
        "and returns a full decision audit trail.\n\n"
        "**Required role**: `sales_rep` or `admin`.\n\n"
        "**Session memory** is loaded from PostgreSQL on each request and "
        "persisted after the graph completes (Feature 10)."
    ),
    responses={
        400: {"description": "Invalid request — empty session_id or message."},
        401: {"description": "Missing or invalid Bearer token."},
        403: {"description": "Insufficient role. Requires sales_rep or admin."},
        500: {"description": "Internal server error during graph execution."},
    },
)
async def chat(
    request: ChatRequest,
    current_user: User = require_roles("sales_rep", "admin"),
) -> ChatResponse:
    client_session_id = request.session_id.strip()
    message = request.message.strip()
    session_id = _owned_session_id(current_user, client_session_id)

    if not session_id:
        raise HTTPException(
            status_code=400, detail="`session_id` must be a non-empty string."
        )
    if not message:
        raise HTTPException(
            status_code=400, detail="`message` must be a non-empty string."
        )

    start_time = time.perf_counter()
    logger.info(
        "POST /chat | role=%s",
        current_user.role,
    )

    try:
        if not await allow_rate_limit(f"chat:{current_user.id}", limit=60):
            raise HTTPException(status_code=429, detail="Chat rate limit exceeded")
        response, state = await _run_chat_turn(session_id=session_id, message=message)

        # ── Log handoff event if triggered ────────────────────────────────────
        if response.should_handoff:
            logger.info(
                "Handoff triggered | trigger=%s",
                state.get("handoff_trigger", "unknown"),
            )

        # ── Emit structured request log ─────────────────────────────────────
        latency_ms = round((time.perf_counter() - start_time) * 1000, 2)
        log_request(
            {
                "user_input_length": len(message),
                "objection_label": response.objection_label,
                "objection_confidence": response.confidence,
                "sentiment_label": response.sentiment,
                "persona_label": response.persona,
                "strategy_chosen": response.strategy,
                "response_length": len(response.response),
                "latency_ms": latency_ms,
                "should_handoff": response.should_handoff,
                "handoff_trigger": state.get("handoff_trigger"),
            }
        )

        return response.model_copy(update={"session_id": client_session_id})

    except GeminiRateLimitError:
        logger.warning("AI provider rate limit reached")
        raise HTTPException(
            status_code=429,
            detail="AI provider is temporarily rate limited.",
        )
    except GeminiUnavailableError:
        logger.warning("AI provider did not return a classification")
        raise HTTPException(
            status_code=503,
            detail="AI provider is temporarily unavailable.",
        )
    except HTTPException:
        raise  # Re-raise 400/401/403/429 unchanged
    except Exception as exc:
        logger.error("Chat request failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(
            status_code=500,
            detail="The chat request could not be completed.",
        )


# ─── WS /ws/chat ───────────────────────────────────────────────────────────────


@router.websocket("/ws/chat")
async def chat_websocket(websocket: WebSocket) -> None:
    allowed_origins = {v.strip() for v in os.getenv(
        "CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(",") if v.strip()}
    origin = websocket.headers.get("origin")
    if not origin or origin not in allowed_origins:
        await websocket.close(code=4403, reason="Origin is not allowed.")
        return
    if "auralis.v1" not in websocket.headers.get("sec-websocket-protocol", ""):
        await websocket.close(code=4401, reason="WebSocket ticket protocol is required.")
        return
    ticket = _extract_ws_ticket(websocket)
    if not ticket:
        await websocket.close(code=4401, reason="One-time WebSocket ticket is required.")
        return
    try:
        token = await consume_ws_ticket(ticket)
        if not token:
            await websocket.close(code=4401, reason="WebSocket ticket is invalid or expired.")
            return
        user = await get_current_user_from_token(token)
    except Exception:
        await websocket.close(code=4401, reason="WebSocket authentication failed.")
        return

    if user.role not in {"sales_rep", "admin"}:
        await websocket.close(code=4403, reason="Insufficient role.")
        return

    await websocket.accept(subprotocol="auralis.v1")
    logger.info("WS /ws/chat connected | role=%s", user.role)

    try:
        while True:
            payload = await websocket.receive_json()
            try:
                request = ChatRequest.model_validate(payload)
            except ValidationError as exc:
                await websocket.send_json(
                    {
                        "type": "error",
                        "detail": "Invalid payload. Expected: {session_id, message}.",
                        "errors": exc.errors(),
                    }
                )
                continue

            client_session_id = request.session_id.strip()
            message = request.message.strip()
            try:
                session_id = _owned_session_id(user, client_session_id)
            except HTTPException as exc:
                await websocket.send_json({"type": "error", "detail": exc.detail})
                continue
            if not session_id or not message:
                await websocket.send_json(
                    {
                        "type": "error",
                        "detail": "Both `session_id` and `message` must be non-empty.",
                    }
                )
                continue

            if not await allow_rate_limit(f"chat:{user.id}", limit=60):
                await websocket.send_json({"type": "error", "detail": "Chat rate limit exceeded"})
                continue
            start_time = time.perf_counter()
            response, state = await _run_chat_turn(
                session_id=session_id, message=message
            )
            latency_ms = round((time.perf_counter() - start_time) * 1000, 2)

            log_request(
                {
                    "transport": "websocket",
                    "user_input_length": len(message),
                    "objection_label": response.objection_label,
                    "objection_confidence": response.confidence,
                    "sentiment_label": response.sentiment,
                    "persona_label": response.persona,
                    "strategy_chosen": response.strategy,
                    "response_length": len(response.response),
                    "latency_ms": latency_ms,
                    "should_handoff": response.should_handoff,
                    "handoff_trigger": state.get("handoff_trigger"),
                }
            )

            await websocket.send_json(
                {
                    "type": "chat_response",
                    "data": response.model_copy(update={"session_id": client_session_id}).model_dump(),
                }
            )
    except WebSocketDisconnect:
        logger.info("WS /ws/chat disconnected")
    except GeminiUnavailableError:
        logger.warning("AI provider did not return a classification")
        await websocket.send_json({"type": "error", "detail": "AI provider is temporarily unavailable."})
        await websocket.close(code=1011, reason="AI provider unavailable")
    except GeminiRateLimitError:
        logger.warning("AI provider rate limit reached")
        await websocket.send_json({"type": "error", "detail": "AI provider is temporarily rate limited."})
        await websocket.close(code=1011, reason="AI provider rate limited")
    except Exception as exc:
        logger.error("WS /ws/chat failed | error_type=%s", type(exc).__name__)
        await websocket.send_json(
            {
                "type": "error",
                "detail": "The chat request could not be completed.",
            }
        )
        await websocket.close(code=1011, reason="Server error")


# ─── GET /session/{session_id} ────────────────────────────────────────────────


@router.get(
    "/session/{session_id}",
    response_model=SessionFactsResponse,
    summary="Retrieve the full persisted session facts for a customer from PostgreSQL.",
    description=(
        "Returns all extracted profile facts (company, persona, tools, objection "
        "history, budget signal) for the given session_id.\n\n"
        "**Required role**: `admin`.\n\n"
        "Returns `found=false` (HTTP 200) rather than 404 if no session exists, "
        "so callers can distinguish 'no data yet' from a genuine error."
    ),
    responses={
        400: {"description": "Invalid request — empty session_id."},
        401: {"description": "Missing or invalid Bearer token."},
        403: {"description": "Insufficient role. Requires admin."},
        500: {"description": "Internal server error during DB lookup."},
    },
)
async def get_session_facts(
    session_id: str = Path(
        ...,
        description="The unique session identifier used in POST /chat.",
        examples=["user_abc123", "conv_2024_001"],
    ),
    current_user: User = require_roles("admin"),
) -> SessionFactsResponse:
    client_session_id = session_id.strip()
    if not client_session_id:
        raise HTTPException(
            status_code=400, detail="`session_id` must be a non-empty string."
        )

    session_id = _owned_session_id(current_user, client_session_id)

    try:
        facts = await load_session(session_id)

        if not facts:
            # Session not found — return a valid response with found=False
            return SessionFactsResponse(
                session_id=session_id,
                company_name=None,
                persona_label=None,
                tools_mentioned=[],
                objections_raised=[],
                budget_signal=None,
                found=False,
            )

        return SessionFactsResponse(
            session_id=session_id,
            company_name=facts.get("company_name"),
            persona_label=facts.get("persona_label"),
            tools_mentioned=facts.get("tools_mentioned") or [],
            objections_raised=facts.get("objections_raised") or [],
            budget_signal=facts.get("budget_signal"),
            found=True,
        )

    except HTTPException:
        raise
    except Exception as exc:
        logger.error("Session lookup failed", extra={"error_type": type(exc).__name__})
        raise HTTPException(
            status_code=500,
            detail="Session lookup could not be completed.",
        )
