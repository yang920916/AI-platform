"""系統板的「系統設置」（system_setup.py）：從 repo 的 compose.yaml、requirements.txt、Dockerfile 與目錄內容讀出埠、服務、前後端、
最新的 migration；VM 路徑由部署的人設定。重點：只讀白名單裡的東西（不讀 .env、不顯示環境變數的值與綁定位址）、
每一項都標示來源、沒設定的不顯示（不假裝）、不在這個 repo 的系統是空的、讀不到 Git 時說明原因、登記的 compose 服務與目錄真的存在。"""

import json
import re
from pathlib import Path

from backend import progress_git, system_registry, system_setup
from backend.config import config

ROOT = Path(__file__).resolve().parents[2]

COMPOSE = """name: demo
x-common: &common
  restart: unless-stopped
services:
  postgres:
    image: postgres:16
    ports:
      - "${PLATFORM_BIND_ADDRESS:-127.0.0.1}:5432:5432"
  todo-system:
    build: ./todo-system
    environment:
      DB_PASSWORD: ${DB_PASSWORD:-super-secret}
      TODO_GATEWAY_SECRET: ${TODO_GATEWAY_SECRET}
    ports:
      - "${PLATFORM_BIND_ADDRESS:-127.0.0.1}:8010:8009"
    read_only: true
    user: "10001:10001"
    cap_drop:
      - ALL
    security_opt:
      - no-new-privileges:true
  todo-migrate:
    build: ./todo-system
  gpu-thing:
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
"""


def test_parse_compose_reads_ports_and_hardening_but_nothing_secret():
    services = system_setup.parse_compose(COMPOSE)
    assert set(services) == {"postgres", "todo-system", "todo-migrate", "gpu-thing"}
    assert services["postgres"]["ports"] == [(5432, 5432)] and services["todo-system"]["ports"] == [(8010, 8009)]
    todo = services["todo-system"]
    assert todo["read_only"] is True and todo["cap_drop_all"] is True and todo["no_new_privileges"] is True and todo["user"] == "10001:10001"
    assert services["todo-migrate"]["ports"] == [] and services["gpu-thing"]["gpu"] is True and todo["gpu"] is False
    assert "super-secret" not in json.dumps(services) and "GATEWAY" not in json.dumps(services), "環境變數的值與名稱都不讀"
    assert system_setup.parse_compose(None) == {} and system_setup.parse_compose("") == {}


def test_parse_requirements_and_dockerfile():
    assert system_setup.parse_requirements("fastapi>=0.100.0\nuvicorn[standard]>=0.22  # 伺服器\n\n# 註解\npsycopg2-binary>=2.9,<3.0\nPython_Docx>=1.1\n-r other.txt\n") == \
        ["fastapi", "uvicorn", "psycopg2-binary", "python-docx"]
    docker = system_setup.parse_dockerfile("FROM node:20-slim AS frontend-builder\nRUN npm ci\nFROM python:3.11-slim\nCMD [\"python\", \"app.py\"]\n")
    assert docker == {"images": ["node:20-slim", "python:3.11-slim"], "runtime": "python:3.11-slim", "node": "node:20-slim", "cmd": "python app.py"}, "執行的是最後一層，exec 寫法的 CMD 轉成一行"
    assert system_setup.parse_dockerfile(None)["runtime"] is None


def test_build_reads_everything_from_git_and_shows_the_source_of_each_row(git_repo, monkeypatch):
    monkeypatch.setattr(config, "vm_root", "/srv/platform")
    git_repo.commit({
        "compose.yaml": COMPOSE,
        "todo-system/requirements.txt": "fastapi>=0.100\nuvicorn[standard]\npsycopg2-binary\npython-docx\nsomething-private-lib\n",
        "todo-system/Dockerfile": "FROM python:3.11-slim\nCMD [\"uvicorn\"]\n",
        "todo-system/backend/static/js/app.js": "export {}\n", "todo-system/backend/static/index.html": "<html></html>\n",
        "todo-system/migrations/0001_init.sql": "--", "todo-system/migrations/0012_system_progress.sql": "--", "todo-system/migrations/notes.md": "x",
    }, "feat: todo", days_ago=2)
    setup = system_setup.build("todo")
    rows = {row["key"]: row for row in setup["locations"]}
    assert "error" not in setup and setup["commit"] and setup["readAt"]
    assert rows["port"]["value"] == "對外 8010 → 容器 8009" and rows["services"]["value"] == "todo-system、todo-migrate"
    assert rows["vm"]["value"] == "/srv/platform/todo-system" and rows["git"]["value"] == "todo-system/（分支 main）" and rows["client"]["value"] == "todo"
    assert re.fullmatch(r"[0-9a-f]{7,}（\d{4}-\d{2}-\d{2}）", rows["head"]["value"]), "最後提交：短 sha＋日期"
    assert rows["migration"]["value"] == "0012_system_progress", "最新的 migration 檔名（不含 .sql，不理會其他檔案）"
    assert all(row["source"] for row in setup["locations"]), "每一項都標示來源"
    stack = {card["key"]: card for card in setup["stack"]}
    assert stack["backend"]["main"] == "FastAPI" and stack["backend"]["items"] == ["Uvicorn", "psycopg2", "python-docx"], "只顯示認得的套件，不把 requirements 整份攤開"
    assert stack["backend"]["note"] == "Python 3.11，映像 python:3.11-slim" and stack["backend"]["source"] == "requirements.txt、Dockerfile"
    assert stack["frontend"]["main"] == "原生 JavaScript" and stack["frontend"]["items"] == ["沒有打包工具"] and stack["frontend"]["note"] == "靜態檔放在 backend/static/。"
    assert stack["database"]["main"] == "PostgreSQL" and stack["runtime"]["items"] == ["非 root", "唯讀檔案系統", "cap_drop ALL", "no-new-privileges"]
    assert stack["runtime"]["note"] == "compose 服務：todo-system、todo-migrate"
    text = json.dumps(setup, ensure_ascii=False)
    assert "super-secret" not in text and "127.0.0.1" not in text and "SECRET" not in text and "something-private-lib" not in text, "不帶密碼、綁定位址、環境變數與沒登記的套件"


def test_vm_path_only_when_it_is_configured(git_repo, monkeypatch):
    git_repo.commit({"compose.yaml": COMPOSE, "todo-system/requirements.txt": "fastapi\n"}, "feat")
    monkeypatch.setattr(config, "vm_root", "")
    assert "vm" not in {row["key"] for row in system_setup.build("todo")["locations"]}, "VM 上的位置不在 repo 裡，沒設定就不顯示，不猜"


def test_other_stacks_node_build_and_no_requirements(git_repo):
    git_repo.commit({
        "compose.yaml": COMPOSE.replace("todo-system", "edutrack-system").replace("todo-migrate", "other"),
        "edutrack-system/Dockerfile": "FROM node:20-slim AS frontend-builder\nFROM python:3.11-slim\n", "edutrack-system/requirements.txt": "fastapi\npsycopg2-binary\n",
        "edutrack-system/frontend/package.json": "{}",
        "internal-request-portal/Dockerfile": "FROM python:3.11-slim\nCMD [\"python\", \"app.py\"]\n", "internal-request-portal/static/app.js": "x",
    }, "feat")
    edutrack = {card["key"]: card for card in system_setup.build("edutrack")["stack"]}
    assert edutrack["frontend"]["main"] == "Node 建置的前端" and edutrack["frontend"]["items"] == ["Node 20（建置階段）"] and "frontend/" in edutrack["frontend"]["note"]
    portal = {card["key"]: card for card in system_setup.build("internal-request-portal")["stack"]}
    assert portal["backend"]["main"] == "Python" and "啟動：python app.py" in portal["backend"]["note"], "沒有 requirements.txt 的系統，說出怎麼啟動"
    assert portal["database"]["main"] == "SQLite" and portal["database"]["source"] == "系統登記", "讀不出來的資料庫種類才用登記的說明"


def test_systems_outside_the_repo_are_empty_and_unreadable_git_says_why(git_repo):
    git_repo.commit({"compose.yaml": COMPOSE}, "feat")
    crm = system_setup.build("crm")
    assert crm["locations"] == [] and crm["stack"] == [] and "error" not in crm


def test_unreadable_git_is_explained():
    setup = system_setup.build("todo")
    assert setup["locations"] == [] and setup["stack"] == [] and setup["error"] and setup["commit"] is None


def test_git_helpers_tree_branch_and_file_date(git_repo):
    git_repo.commit({"a/一.txt": "1", "a/b/二.txt": "2", "c.txt": "3"}, "feat", days_ago=1)
    assert sorted(progress_git.tree("a")) == ["a/b/二.txt", "a/一.txt"], "中文檔名不會被加引號"
    assert sorted(progress_git.tree("a", recursive=False)) == sorted(["a/b", "a/一.txt"])
    assert progress_git.tree("nope") == [] and progress_git.branch() == "main" and progress_git.file_date("c.txt").startswith("20") and progress_git.file_date("nope.txt") is None


def test_registry_points_at_things_that_really_exist():
    compose = system_setup.parse_compose((ROOT / "compose.yaml").read_text(encoding="utf-8"))
    for client_id, info in system_registry.REGISTRY.items():
        for service in info["compose"]:
            assert service in compose, f"{client_id} 登記的 compose 服務不存在：{service}"
        if info["dir"]:
            assert (ROOT / info["dir"]).is_dir(), f"{client_id} 的目錄不存在"
            assert info["compose"], f"{client_id} 沒登記 compose 服務"
            assert any(compose[name]["ports"] for name in info["compose"]), f"{client_id} 讀不到埠"
        migrations = info.get("migrations")
        if migrations:
            assert (ROOT / migrations).is_dir(), f"{client_id} 的 migration 目錄不存在：{migrations}"
    assert compose["todo-system"]["ports"] == [(8009, 8009)] and compose["central-iam"]["ports"] == [(8000, 8000)]
    assert compose["todo-system"]["read_only"] is True and compose["todo-system"]["cap_drop_all"] is True
