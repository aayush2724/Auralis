from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, HTTPException, UploadFile, status
from starlette.concurrency import run_in_threadpool

from src.api.auth import User, require_roles
from src.api.schemas import KBIngestResponse, KBStatsResponse
from src.rag.ingest import ingest_directory
from src.rag.retriever import VECTORSTORE_PATH, load_qualified_corpus

router = APIRouter()
ALLOWED_EXTENSIONS = {".pdf", ".csv", ".md"}
MAX_UPLOAD_BYTES = min(int(os.getenv("MAX_KB_UPLOAD_BYTES", "10485760")), 10_000_000)

@router.post("/ingest", response_model=KBIngestResponse)
async def kb_ingest(
    files: Annotated[list[UploadFile], File(...)],
    current_user: User = require_roles("admin"),
) -> KBIngestResponse:
    if os.getenv("ALLOW_KB_INGESTION", "").lower() != "true":
        raise HTTPException(status_code=503, detail="Knowledge-base ingestion is disabled")
    if not files or len(files) > 20:
        raise HTTPException(status_code=400, detail="Provide between 1 and 20 files")
    upload_base = Path(os.getenv("KB_UPLOAD_DIR", "data/uploads")).resolve()
    upload_base.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="auralis-upload-", dir=upload_base) as temp_name:
            temp_dir = Path(temp_name).resolve()
            for upload in files:
                filename = Path(upload.filename or "").name
                suffix = Path(filename).suffix.lower()
                if suffix not in ALLOWED_EXTENSIONS:
                    raise HTTPException(status_code=400, detail="Unsupported document type")
                content = await upload.read(MAX_UPLOAD_BYTES + 1)
                if len(content) == 0 or len(content) > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="Document size limit exceeded")
                if suffix == ".pdf":
                    if not content.startswith(b"%PDF-"):
                        raise HTTPException(status_code=400, detail="PDF signature check failed")
                else:
                    try:
                        decoded = content.decode("utf-8-sig" if suffix == ".csv" else "utf-8")
                    except UnicodeDecodeError as exc:
                        raise HTTPException(status_code=400, detail="Text file must use UTF-8") from exc
                    if "\x00" in decoded:
                        raise HTTPException(status_code=400, detail="Text file contains binary data")
                safe_name = f"upload-{len(list(temp_dir.iterdir())):03d}{suffix}"
                target = (temp_dir / safe_name).resolve()
                if temp_dir not in target.parents:
                    raise HTTPException(status_code=400, detail="Invalid upload path")
                target.write_bytes(content)
            chunks = await run_in_threadpool(ingest_directory, temp_dir, VECTORSTORE_PATH)
        return KBIngestResponse(
            files_processed=len(files),
            chunks_added=chunks,
            upload_dir="temporary upload removed after ingestion",
            index_updated=True,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail="Knowledge-base ingestion failed safely") from exc

@router.get("/stats", response_model=KBStatsResponse)
async def kb_stats(current_user: User = require_roles("admin")) -> KBStatsResponse:
    corpus = load_qualified_corpus(VECTORSTORE_PATH)
    if corpus is None:
        return KBStatsResponse(total_documents=0, total_chunks=0, index_path="unavailable", last_updated=None)
    documents = corpus.get("documents", [])
    sources = {item.get("metadata", {}).get("source_file") for item in documents}
    return KBStatsResponse(
        total_documents=len(sources),
        total_chunks=len(documents),
        index_path="integrity-verified corpus",
        last_updated=corpus.get("created_at"),
    )
