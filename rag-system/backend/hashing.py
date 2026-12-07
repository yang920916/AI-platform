import hashlib
import json
from typing import TYPE_CHECKING, Iterable

if TYPE_CHECKING:
    from .schemas import SnapshotDocumentIn


def compute_content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def compute_manifest_sha256(documents: Iterable["SnapshotDocumentIn"]) -> str:
    """Deterministic, order-independent hash over the canonical accepted
    document set. Pure function of (external_ref, content_sha256, metadata,
    chunking_strategy, chunking_version) only -- NOT of arrival order, and
    NOT of the caller's own manifest_sha256 assertion.

    This exact algorithm is the contract any future caller (meeting-system's
    Phase 2 adapter) must reproduce to compute a manifest_sha256 the server
    will accept:

      1. Assumes content_sha256 on each document has already been verified
         server-side (see snapshot_service.verify_and_normalize_documents).
      2. Build one canonical line per document:
           external_ref + "\\0" + content_sha256 + "\\0"
           + json.dumps(metadata, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
           + "\\0" + chunking_strategy + "\\0" + chunking_version
      3. Sort lines by external_ref (UTF-8 byte order, i.e. plain string sort).
      4. "\\n".join(sorted_lines).encode("utf-8") -> sha256 -> hexdigest.
    """
    lines = []
    for doc in documents:
        metadata_json = json.dumps(doc.metadata, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        lines.append(
            f"{doc.external_ref}\0{doc.content_sha256}\0{metadata_json}\0{doc.chunking_strategy}\0{doc.chunking_version}"
        )
    lines.sort()
    canonical = "\n".join(lines)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
