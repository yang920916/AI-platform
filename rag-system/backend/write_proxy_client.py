"""Thin client for the reverse-write proxy (Phase 2b Slice 2): rag-system's
admin UI calling back into a source system's own internal write API for
`write_mode='proxied'` collections. Mirrors the same "thin integration
client" convention as meeting-system/rag_mirror_client.py on the other side
of this same relationship -- independent constants read from config, no
retry/circuit-breaker logic (Phase 2b's own explicit scope), failures
surfaced as a plain (ok, generation, message) tuple rather than exceptions,
since the caller (routes_admin.py) always needs to turn this into an HTTP
JSON response either way.

rag-system never writes its own documents/chunks table for a proxied
collection -- these calls are the *only* thing a proxied write does; the
subsequent mirror push back from the source system (already built in
Phase 2 Slice 1) is what actually updates rag-system's own index."""

import httpx

from .config import config


def _target_for(system: str) -> dict[str, str] | None:
    return config.write_proxy_targets.get(system)


def _send(method: str, url: str, api_key: str, payload: dict, timeout: int | None = None) -> tuple[bool, int | None, str]:
    """Uses httpx.request() with an explicit method string (not the
    httpx.post/patch/delete shortcuts) so this one function works for all
    three verbs uniformly -- httpx's own delete() shortcut deliberately
    doesn't accept a body at all, but the underlying knowledge-write API
    (meeting-system/routes_api.py) expects `acting_admin` in a JSON body on
    every verb including DELETE, matching POST/PATCH's shape rather than
    pushing it into a query param just for one of the three."""
    try:
        response = httpx.request(
            method, url, json=payload, headers={"X-Internal-Api-Key": api_key},
            timeout=timeout or config.write_proxy_timeout_seconds,
        )
    except httpx.ReadTimeout:
        return False, None, "來源系統回覆逾時，儲存結果尚未確認。請先確認正本是否已更新，再重試。"
    except httpx.HTTPError as exc:
        return False, None, f"無法連線到來源系統：{exc}"

    try:
        body = response.json()
    except ValueError:
        body = {}
    if response.status_code >= 400:
        detail = body.get("detail") if isinstance(body, dict) else None
        return False, None, detail or f"來源系統回傳錯誤（HTTP {response.status_code}）"
    return True, body.get("generation") if isinstance(body, dict) else None, (body.get("message") if isinstance(body, dict) else None) or "已送出"


def create(system: str, origin_ref: str, payload: dict) -> tuple[bool, int | None, str]:
    target = _target_for(system)
    if target is None:
        return False, None, f"{system} 尚未設定反向寫入代理，無法編輯"
    url = f"{target['base_url']}{target['knowledge_api_prefix']}/{origin_ref}"
    return _send("POST", url, target["api_key"], payload)


def create_bulk(system: str, origin_ref: str, payload: dict) -> tuple[bool, int | None, str]:
    """一次寫入多筆條目（檔案切成數段）：來源系統一次存完、只同步一次索引，整批成功或整批失敗。
    逐筆存加上同步比單筆久，所以用比較長的逾時。"""
    target = _target_for(system)
    if target is None:
        return False, None, f"{system} 尚未設定反向寫入代理，無法編輯"
    url = f"{target['base_url']}{target['knowledge_api_prefix']}/{origin_ref}/bulk"
    return _send("POST", url, target["api_key"], payload, timeout=config.write_proxy_bulk_timeout_seconds)


def update(system: str, origin_ref: str, external_ref: str, payload: dict) -> tuple[bool, int | None, str]:
    target = _target_for(system)
    if target is None:
        return False, None, f"{system} 尚未設定反向寫入代理，無法編輯"
    url = f"{target['base_url']}{target['knowledge_api_prefix']}/{origin_ref}/{external_ref}"
    return _send("PATCH", url, target["api_key"], payload)


def delete(system: str, origin_ref: str, external_ref: str, payload: dict) -> tuple[bool, int | None, str]:
    target = _target_for(system)
    if target is None:
        return False, None, f"{system} 尚未設定反向寫入代理，無法編輯"
    url = f"{target['base_url']}{target['knowledge_api_prefix']}/{origin_ref}/{external_ref}"
    return _send("DELETE", url, target["api_key"], payload)
