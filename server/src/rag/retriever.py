from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
from typing import Any

from langchain_community.vectorstores import FAISS
from langchain_google_genai import GoogleGenerativeAIEmbeddings

logger = logging.getLogger("auralis.retriever")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "models/text-embedding-004")
VECTORSTORE_PATH = Path(os.getenv("VECTORSTORE_PATH", "vectorstore"))
_corpus_name = "corpus.json"
_vectorstore: FAISS | None = None

def _integrity_key() -> bytes:
    value = os.getenv("VECTORSTORE_INTEGRITY_KEY", "")
    if len(value.encode("utf-8")) < 32 or value.strip().lower() in {"changeme", "secret", "replace-me"}:
        raise RuntimeError("VECTORSTORE_INTEGRITY_KEY must be explicitly configured with at least 32 bytes")
    return value.encode("utf-8")

def load_qualified_corpus(vectorstore_path: str | Path | None = None) -> dict[str, Any] | None:
    path = Path(vectorstore_path or VECTORSTORE_PATH) / _corpus_name
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 100_000_000:
        return None
    try:
        envelope = json.loads(path.read_text(encoding="utf-8"))
        payload = envelope["payload"]
        signature = envelope["hmac_sha256"]
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        expected = hmac.new(_integrity_key(), canonical, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(str(signature), expected):
            return None
        if payload.get("version") != 1 or not isinstance(payload.get("documents"), list):
            return None
        docs = payload["documents"]
        if len(docs) > 100_000:
            return None
        for item in docs:
            if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not isinstance(item.get("metadata"), dict):
                return None
            if len(item["text"]) > 100_000:
                return None
        return payload
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return None

def corpus_available() -> bool:
    return os.getenv("RAG_ENABLED", "").lower() == "true" and load_qualified_corpus() is not None

def _build_vectorstore(payload: dict[str, Any]) -> FAISS:
    key = os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Gemini embeddings are unavailable")
    docs = payload["documents"]
    if not docs:
        raise FileNotFoundError("Qualified knowledge corpus is empty")
    embeddings = GoogleGenerativeAIEmbeddings(model=EMBEDDING_MODEL, google_api_key=key)
    return FAISS.from_texts(
        [d["text"] for d in docs],
        embeddings,
        metadatas=[d["metadata"] for d in docs],
    )

def register_vectorstore(vectorstore: FAISS) -> None:
    global _vectorstore
    _vectorstore = vectorstore

def _get_vectorstore(vectorstore_path: Path | None = None) -> FAISS:
    global _vectorstore
    if os.getenv("RAG_ENABLED", "").lower() != "true":
        raise FileNotFoundError("Retrieval is disabled")
    if _vectorstore is None:
        payload = load_qualified_corpus(vectorstore_path)
        if payload is None:
            raise FileNotFoundError("No integrity-verified knowledge corpus is available")
        _vectorstore = _build_vectorstore(payload)
    return _vectorstore

def _reset_cache() -> None:
    global _vectorstore
    _vectorstore = None

def retrieve(query: str, top_k: int = 5, vectorstore_path: Path | None = None) -> list[dict[str, Any]]:
    query = query.strip()
    if not query:
        return []
    vs = _get_vectorstore(vectorstore_path)
    docs = vs.similarity_search(query, k=max(1, min(int(top_k), 20)))
    output = []
    for doc in docs:
        output.append({
            "text": doc.page_content,
            "source_file": str(doc.metadata.get("source_file", "unknown")),
            "chunk_index": doc.metadata.get("chunk_index", 0),
            "source_sha256": doc.metadata.get("source_sha256", ""),
        })
    return output

def format_citations(docs: list[dict[str, Any]]) -> str:
    lines = []
    for i, doc in enumerate(docs, start=1):
        source = Path(str(doc.get("source_file", "unknown"))).name
        chunk = doc.get("chunk_index", "?")
        digest = str(doc.get("source_sha256", ""))[:12]
        lines.append(f"[{i}] {source} (chunk {chunk}, source {digest})")
    return "\n".join(lines)
