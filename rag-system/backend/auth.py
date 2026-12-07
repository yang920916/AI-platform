import hmac

from fastapi import Header, HTTPException

from .config import config


def resolve_system(provided_key: str) -> str | None:
    """Constant-time compare provided_key against every configured system
    key; returns the matching system name or None. Empty provided_key always
    returns None without comparing -- mirrors the "no key configured = reject"
    posture already used by meeting-system/app/config.py's
    verify_internal_api_key() and pii-system/backend/config.py's
    equivalent."""
    if not provided_key:
        return None
    matched: str | None = None
    for system_name, key in config.system_api_keys.items():
        if hmac.compare_digest(provided_key, key):
            matched = system_name
    return matched


def require_system_key(x_system_key: str = Header(default="", alias="X-System-Key")) -> str:
    """FastAPI dependency. Every tenant-scoped route handler takes
    `system: str = Depends(require_system_key)` and MUST use only this
    resolved value as the tenant boundary -- never a body or path field."""
    system = resolve_system(x_system_key)
    if system is None:
        raise HTTPException(status_code=401, detail={"error_code": "UNAUTHORIZED", "message": "invalid or missing X-System-Key"})
    return system
