from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
def health():
    """Docker healthcheck 用：不需登入、不夾帶任何資料。"""
    return {"status": "ok"}
