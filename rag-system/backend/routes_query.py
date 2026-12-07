from fastapi import APIRouter, Depends, Path

from . import query_service
from .auth import require_system_key
from .routes_snapshots import COLLECTION_KEY_PATTERN
from .schemas import QueryRequest, QueryResponse

router = APIRouter(prefix="/v1/collections", tags=["query"])


@router.post("/{collection_key}/query", response_model=QueryResponse)
def post_query(
    body: QueryRequest,
    collection_key: str = Path(..., pattern=COLLECTION_KEY_PATTERN),
    system: str = Depends(require_system_key),
) -> QueryResponse:
    return query_service.execute_query(system, collection_key, body)
