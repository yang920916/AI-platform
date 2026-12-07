from fastapi import APIRouter

router = APIRouter()


@router.get("/health")
def health():
    """給 Docker healthcheck 用：不需要登入，也不能夾帶任何運算數據。"""
    return {"status": "ok"}
