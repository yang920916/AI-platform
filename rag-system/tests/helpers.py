import hashlib
import json


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_snapshot_payload(docs: dict[str, str], metadata: dict | None = None, chunking_version: str = "v1") -> dict:
    """Client-side reimplementation of backend.hashing.compute_manifest_sha256,
    used by tests to build a valid PUT-snapshot body without importing
    backend modules (which need config/env set up first). Must stay in sync
    with backend/hashing.py's algorithm."""
    metadata = metadata or {}
    documents = [
        {
            "external_ref": ref,
            "content": content,
            "content_sha256": sha256_hex(content),
            "metadata": metadata,
            "chunking_strategy": "none",
            "chunking_version": chunking_version,
        }
        for ref, content in docs.items()
    ]
    lines = [
        f"{d['external_ref']}\0{d['content_sha256']}\0"
        f"{json.dumps(d['metadata'], sort_keys=True, separators=(',', ':'), ensure_ascii=False)}\0"
        f"{d['chunking_strategy']}\0{d['chunking_version']}"
        for d in documents
    ]
    lines.sort()
    manifest_sha256 = sha256_hex("\n".join(lines))
    return {"manifest_sha256": manifest_sha256, "documents": documents}
