from fastapi import APIRouter, Depends, Path, Response

from . import collections_repo, database, snapshot_service
from .auth import require_system_key
from .schemas import CollectionStatusResponse, GenerationStatus, SnapshotRequest, SnapshotResponse

router = APIRouter(prefix="/v1/collections", tags=["snapshots"])

COLLECTION_KEY_PATTERN = r"^[A-Za-z0-9_-]+$"


@router.put("/{collection_key}/snapshots/{generation}", response_model=SnapshotResponse)
def put_snapshot(
    body: SnapshotRequest,
    response: Response,
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    generation: int = Path(..., ge=1),
    system: str = Depends(require_system_key),
) -> SnapshotResponse:
    # 200：已完成並啟用（或冪等重送）。202：呼叫端帶了 allow_async 且未命中
    # 快取的 chunk 數超過門檻，已收下、由背景 worker 完成，呼叫端輪詢 status。
    # 沒帶 allow_async 的呼叫端（meeting-system 鏡像）永遠不會看到 202。
    result = snapshot_service.ingest_snapshot(system, collection_key, generation, body)
    if result.status == "indexing":
        response.status_code = 202
    return result


@router.get("/{collection_key}/status", response_model=CollectionStatusResponse)
def get_status(
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    system: str = Depends(require_system_key),
) -> CollectionStatusResponse:
    with database.db() as conn:
        collection = collections_repo.get_active_generation_row(conn, system, collection_key)
        if collection is None:
            return CollectionStatusResponse(
                system=system, collection_key=collection_key,
                received_generation=0, active_generation=None, latest_generation=None,
            )
        latest = collections_repo.get_generation_row(conn, collection.id, collection.received_generation)

    latest_status = None
    if latest is not None:
        latest_status = GenerationStatus(
            generation=latest.generation, status=latest.status, document_count=latest.document_count,
            manifest_sha256=latest.manifest_sha256, accepted_at=latest.accepted_at,
            completed_at=latest.completed_at, activated_at=latest.activated_at, error=latest.error,
        )
    return CollectionStatusResponse(
        system=system, collection_key=collection_key,
        received_generation=collection.received_generation,
        active_generation=collection.active_generation,
        latest_generation=latest_status,
    )
