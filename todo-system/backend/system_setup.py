"""系統板的「系統設置」：這個系統放在哪、用哪個埠、前後端用什麼做的。全部從 repo 讀（HEAD 的檔案），唯讀、每一項都標示來源。

讀哪些檔案（只讀白名單裡的東西，不讀 .env、不讀設定檔的值）：
  * compose.yaml：服務名稱、連接埠、執行環境的防護設定（唯讀檔案系統、cap_drop ALL、不以 root 執行…）；
  * <系統目錄>/requirements.txt 與 Dockerfile：後端框架、主要套件、Python／映像版本、有沒有 Node 建置階段；
  * <系統目錄> 的檔案清單：前端是原生 JavaScript 還是有打包、最新的 migration 檔名；
  * 部署的人設定的 TODO_VM_ROOT：VM 路徑（VM 上的位置不在 repo 裡；沒設定就不顯示）。
不讀也不顯示：密碼、金鑰、.env、環境變數的值、內網位址（連接埠只顯示數字，不顯示綁定的位址）。
"""

import json
import re
from datetime import datetime, timezone

from . import progress_git as git
from . import system_registry as registry
from .config import config

COMPOSE_PATH = "compose.yaml"
PACKAGE_LABELS = {
    "uvicorn": "Uvicorn", "psycopg2": "psycopg2", "psycopg2-binary": "psycopg2", "httpx": "httpx", "httpx2": "httpx", "requests": "requests",
    "pydantic": "Pydantic", "sqlalchemy": "SQLAlchemy", "jinja2": "Jinja2", "python-docx": "python-docx", "pypdf": "pypdf",
    "faster-whisper": "faster-whisper", "gunicorn": "Gunicorn",
}
FRAMEWORKS = (("fastapi", "FastAPI"), ("django", "Django"), ("flask", "Flask"))
_SERVICE = re.compile(r"[A-Za-z0-9_.-]+:")
_PORT = re.compile(r"(\d+):(\d+)(?:/\w+)?$")
_MIGRATION = re.compile(r"^\d{4}_.+\.sql$")


# ── compose.yaml（只認這個專案用的簡單寫法，不需要完整的 YAML 解析）──────────────────
def parse_compose(text: str | None) -> dict[str, dict]:
    """compose.yaml → {服務名稱: {ports: [(對外, 容器)], read_only, cap_drop_all, no_new_privileges, user, gpu}}。"""
    services: dict[str, dict] = {}
    in_services, current, key = False, None, None
    for raw in (text or "").splitlines():
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            in_services, current, key = stripped.startswith("services:"), None, None
            continue
        if not in_services:
            continue
        if indent == 2 and _SERVICE.fullmatch(stripped):
            current = stripped[:-1]
            services[current] = {"ports": [], "read_only": False, "cap_drop_all": False, "no_new_privileges": False, "user": None, "gpu": False}
            key = None
            continue
        if current is None:
            continue
        service = services[current]
        if "nvidia" in stripped.lower():
            service["gpu"] = True
        if indent == 4:
            name, _, value = stripped.partition(":")
            key = name if re.fullmatch(r"[A-Za-z_]+", name) else None
            value = value.strip().strip("\"'")
            if key == "read_only":
                service["read_only"] = value.lower() == "true"
            elif key == "user":
                service["user"] = value or None
        elif indent >= 6 and stripped.startswith("- "):
            item = stripped[2:].strip().strip("\"'")
            if key == "ports" and _PORT.search(item):
                host, container = _PORT.search(item).groups()
                service["ports"].append((int(host), int(container)))
            elif key == "cap_drop" and item.upper() == "ALL":
                service["cap_drop_all"] = True
            elif key == "security_opt" and "no-new-privileges" in item:
                service["no_new_privileges"] = True
    return services


# ── requirements.txt、Dockerfile ──────────────────────────────────────────────────
def parse_requirements(text: str | None) -> list[str]:
    names = []
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        name = re.split(r"[\s<>=!~;\[]", line, maxsplit=1)[0].lower().replace("_", "-")
        if name:
            names.append(name)
    return names


def parse_dockerfile(text: str | None) -> dict:
    """{images: [所有 FROM 的映像], runtime: 最後一個 FROM（真正執行的那層）, node: Node 建置階段的映像或 None, cmd: CMD 一行}。"""
    images, cmd = [], ""
    for raw in (text or "").splitlines():
        line = raw.strip()
        found = re.match(r"^FROM\s+(?:--\S+\s+)?(\S+)", line, re.IGNORECASE)
        if found:
            images.append(found.group(1))
        elif line.upper().startswith("CMD "):
            cmd = line[4:].strip()
            if cmd.startswith("["):  # exec 寫法 ["python", "app.py"] → python app.py
                try:
                    cmd = " ".join(json.loads(cmd))
                except (ValueError, TypeError):
                    pass
    node = next((image for image in images if image.lower().startswith("node:")), None)
    return {"images": images, "runtime": images[-1] if images else None, "node": node, "cmd": cmd}


def _python_note(image: str | None) -> str:
    if not image:
        return ""
    found = re.match(r"python:(\d+(?:\.\d+)?)", image)
    return f"Python {found.group(1)}，映像 {image}" if found else f"映像 {image}"


# ── 組出畫面要的資料 ────────────────────────────────────────────────────────────────
def _row(key: str, label: str, value: str, source: str) -> dict:
    return {"key": key, "label": label, "value": value, "source": source}


def _port_text(services: dict, names: list[str]) -> str | None:
    for name in names:
        ports = (services.get(name) or {}).get("ports") or []
        if ports:
            host, container = ports[0]
            return str(container) if host == container else f"對外 {host} → 容器 {container}"
    return None


def _latest_migration(directory: str) -> str | None:
    names = sorted(path.rsplit("/", 1)[-1] for path in git.tree(directory, recursive=False) if _MIGRATION.match(path.rsplit("/", 1)[-1]))
    return names[-1].removesuffix(".sql") if names else None


def _locations(client_id: str, info: dict, services: dict, names: list[str]) -> list[dict]:
    directory = info["dir"]
    rows = []
    port = _port_text(services, names)
    if port:
        rows.append(_row("port", "Port", port, "compose.yaml（ports）"))
    if names:
        rows.append(_row("services", "Compose 服務", "、".join(names), "compose.yaml"))
    if config.vm_root:
        rows.append(_row("vm", "VM 路徑", f"{config.vm_root}/{directory}", "設定（TODO_VM_ROOT）＋系統目錄"))
    branch = git.branch()
    rows.append(_row("git", "Git 路徑", f"{directory}/（分支 {branch}）" if branch else f"{directory}/", "Git 倉庫內的目錄"))
    rows.append(_row("client", "中央 IAM 代號", client_id, "中央 IAM 系統清單"))
    last = git.commits(directory, 1)
    if last:
        rows.append(_row("head", "最後提交", f"{last[0]['short']}（{last[0]['date'][:10]}）", "git log（這個目錄）"))
    migrations = info.get("migrations") or f"{directory}/migrations"
    latest = _latest_migration(migrations)
    if latest:
        rows.append(_row("migration", "Migration（最新）", latest, migrations))
    return rows


def _stack(info: dict, services: dict, names: list[str]) -> list[dict]:
    directory = info["dir"]
    files = git.tree(directory)
    requirements_text = git.read_file(f"{directory}/requirements.txt")
    dockerfile_text = git.read_file(f"{directory}/Dockerfile")
    packages = parse_requirements(requirements_text)
    docker = parse_dockerfile(dockerfile_text)
    cards = []

    # 後端
    framework = next((label for name, label in FRAMEWORKS if name in packages), None)
    items = list(dict.fromkeys(PACKAGE_LABELS[name] for name in packages if name in PACKAGE_LABELS and PACKAGE_LABELS[name] != framework))
    sources = [name for name, text in (("requirements.txt", requirements_text), ("Dockerfile", dockerfile_text)) if text is not None]
    if framework or requirements_text is not None or dockerfile_text is not None:
        note = _python_note(docker["runtime"])
        if framework is None and docker["cmd"]:
            note = f"{note}；啟動：{docker['cmd']}".strip("；")
        cards.append({"key": "backend", "label": "後端", "main": framework or "Python", "items": items, "note": note, "source": "、".join(sources)})

    # 前端
    has_package_json = any(path.endswith("/package.json") for path in files)
    scripts = [path for path in files if path.endswith(".js") and "/static/" in f"/{path}"]
    pages = [path for path in files if path.endswith(".html") and "/static/" in f"/{path}"]
    frontend_dir = f"{directory}/frontend"
    if docker["node"]:
        node_version = re.match(r"node:(\d+)", docker["node"].lower())
        where = "frontend/" if any(path.startswith(frontend_dir + "/") for path in files) else "前端目錄"
        cards.append({"key": "frontend", "label": "前端", "main": "Node 建置的前端", "items": [f"Node {node_version.group(1)}（建置階段）" if node_version else "Node（建置階段）"],
                      "note": f"前端在 {where}，由 Dockerfile 的建置階段打包。", "source": "Dockerfile"})
    elif scripts or pages:
        folder = min((path.rsplit("/", 1)[0] for path in scripts + pages), key=len).removeprefix(directory + "/")  # 靜態檔所在的最上層資料夾
        cards.append({"key": "frontend", "label": "前端", "main": "原生 JavaScript" if scripts else "原生 HTML", "items": ["有 package.json" if has_package_json else "沒有打包工具"],
                      "note": f"靜態檔放在 {folder}/。", "source": "目錄內容"})

    # 資料庫
    if any(name.startswith("psycopg2") for name in packages):
        cards.append({"key": "database", "label": "資料庫", "main": "PostgreSQL", "items": ["共用資料庫（compose 的 postgres）"], "note": "", "source": "requirements.txt"})
    elif info.get("database"):
        cards.append({"key": "database", "label": "資料庫", "main": info["database"].split("（", 1)[0], "items": [], "note": info["database"], "source": "系統登記"})

    # 執行環境
    found = [services[name] for name in names if name in services]
    if found:
        main = found[0]
        user = main["user"]
        flags = [label for label, on in (("非 root", bool(user) and user not in ("root", "0", "0:0")), ("唯讀檔案系統", main["read_only"]), ("cap_drop ALL", main["cap_drop_all"]),
                                         ("no-new-privileges", main["no_new_privileges"]), ("GPU", any(service["gpu"] for service in found))) if on]
        cards.append({"key": "runtime", "label": "執行環境", "main": "Docker 容器", "items": flags, "note": f"compose 服務：{'、'.join(name for name in names if name in services)}", "source": "compose.yaml、Dockerfile"})
    return cards


def build(client_id: str) -> dict:
    """這個系統的設置：{commit, readAt, locations, stack}。不在這個 repo 的系統回空清單；Git 讀不到時多一個 error 說明原因。"""
    info = registry.entry(client_id)
    head = git.head()
    result = {"commit": head["short"] if head else None, "readAt": datetime.now(timezone.utc).isoformat(), "locations": [], "stack": []}
    if not info["dir"]:
        return result
    if head is None:
        return {**result, "error": git.last_error or "讀不到 Git 紀錄"}
    services = parse_compose(git.read_file(COMPOSE_PATH))
    names = [name for name in info.get("compose") or [] if name in services]
    return {**result, "locations": _locations(client_id, info, services, names), "stack": _stack(info, services, names)}
