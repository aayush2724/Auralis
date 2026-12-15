from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import fitz
from langchain_community.vectorstores import FAISS
from langchain_google_genai import GoogleGenerativeAIEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

from src.rag.retriever import VECTORSTORE_PATH, load_qualified_corpus, register_vectorstore

logger = logging.getLogger("auralis.ingest")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "models/text-embedding-004")
MAX_FILE_BYTES = 10_000_000
MAX_FILES = 1000

def _integrity_key() -> bytes:
    value = os.getenv("VECTORSTORE_INTEGRITY_KEY", "")
    if len(value) < 32:
        raise RuntimeError("VECTORSTORE_INTEGRITY_KEY must be configured with at least 32 characters")
    return value.encode("utf-8")

def _load_documents(data_dir: Path) -> list[dict[str, Any]]:
    root = data_dir.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Input path must be a directory")
    files = sorted(root.rglob("*"))
    if len(files) > MAX_FILES:
        raise ValueError("Document count limit exceeded")
    output: list[dict[str, Any]] = []
    for path in files:
        if path.is_symlink() or not path.is_file():
            continue
        resolved = path.resolve(strict=True)
        if root not in resolved.parents:
            raise ValueError("Document path escaped the configured input directory")
        suffix = path.suffix.lower()
        if suffix not in {".pdf", ".csv", ".md"}:
            continue
        size = path.stat().st_size
        if size < 1 or size > MAX_FILE_BYTES:
            raise ValueError("Document size limit exceeded")
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        source = f"document-{digest[:16]}{suffix}"
        records: list[tuple[str, int]] = []
        if suffix == ".pdf":
            if not raw.startswith(b"%PDF-"):
                raise ValueError("PDF signature check failed")
            with fitz.open(stream=raw, filetype="pdf") as pdf:
                if pdf.page_count > 500:
                    raise ValueError("PDF page limit exceeded")
                for number, page in enumerate(pdf):
                    text = page.get_text("text").strip()
                    if text:
                        records.append((text, number + 1))
        elif suffix == ".csv":
            text_data = raw.decode("utf-8-sig", errors="strict")
            for number, row in enumerate(csv.reader(text_data.splitlines()), 1):
                joined = " | ".join(cell[:2000] for cell in row if cell.strip())
                if joined:
                    records.append((joined[:8000], number))
                    if len(records) > 10_000:
                        raise ValueError("CSV row limit exceeded")
        else:
            text_data = raw.decode("utf-8", errors="strict")
            if "\x00" in text_data:
                raise ValueError("Text document contains binary data")
            records.append((text_data[:1_000_000], 1))
        for text, locator in records:
            output.append({
                "text": text,
                "metadata": {
                    "source_file": source,
                    "source_sha256": digest,
                    "locator": locator,
                    "doc_type": suffix[1:],
                },
            })
    return output

def _write_corpus(documents: list[dict[str, Any]], vectorstore_path: Path) -> None:
    key = _integrity_key()
    vectorstore_path.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "created_at": datetime.now(timezone.utc).isoformat(), "documents": documents}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    signature = hmac.new(key, canonical, hashlib.sha256).hexdigest()
    envelope = json.dumps({"payload": payload, "hmac_sha256": signature}, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    fd, temp_name = tempfile.mkstemp(prefix=".corpus-", dir=vectorstore_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(envelope)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_name, 0o600)
        os.replace(temp_name, vectorstore_path / "corpus.json")
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)

def ingest_directory(data_dir: str | Path, vectorstore_path: str | Path | None = None) -> int:
    if os.getenv("ALLOW_KB_INGESTION", "").lower() != "true":
        raise RuntimeError("Knowledge-base ingestion is disabled")
    if os.getenv("RAG_ENABLED", "").lower() != "true":
        raise RuntimeError("RAG_ENABLED must be true before ingestion")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Gemini embeddings are unavailable")
    target = Path(vectorstore_path or VECTORSTORE_PATH)
    existing = load_qualified_corpus(target)
    if (target / "corpus.json").exists() and existing is None:
        raise RuntimeError("Existing corpus failed integrity validation; refusing to reuse it")
    documents = list(existing["documents"]) if existing else []
    new_docs = _load_documents(Path(data_dir))
    if not new_docs:
        raise ValueError("No supported non-empty documents were found")
    documents.extend(new_docs)
    if sum(len(x["text"]) for x in documents) > 100_000_000:
        raise ValueError("Knowledge corpus size limit exceeded")
    _write_corpus(documents, target)
    embeddings = GoogleGenerativeAIEmbeddings(model=EMBEDDING_MODEL, google_api_key=api_key)
    vectorstore = FAISS.from_texts(
        [item["text"] for item in documents],
        embeddings,
        metadatas=[item["metadata"] for item in documents],
    )
    register_vectorstore(vectorstore)
    return len(new_docs)

def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Explicitly ingest validated knowledge documents")
    parser.add_argument("--dir", required=True)
    parser.add_argument("--vectorstore", default=str(VECTORSTORE_PATH))
    args = parser.parse_args(argv)
    ingest_directory(args.dir, args.vectorstore)

if __name__ == "__main__":
    main()
