from fastapi import APIRouter
from fastapi.responses import JSONResponse

from . import database

router = APIRouter(tags=["health"])


@router.get("/livez")
def livez():
    return {"status": "ok"}


@router.get("/readyz")
def readyz():
    """Confirms the pool reaches Postgres and search_path resolves.
    Deliberately does NOT check Ollama -- readiness means "can this instance
    serve query/status reads"; a slow/down Ollama should surface as a
    per-request failure, not pull the whole service out of rotation."""
    try:
        with database.db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
    except Exception as exc:
        return JSONResponse({"status": "not_ready", "detail": str(exc)}, status_code=503)
    return {"status": "ok"}
