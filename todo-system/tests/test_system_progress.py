"""系統板的四個進度來源與對應規則（不經過 API，直接測真正的函式）：
Git 提交紀錄（真的 git、臨時 repo）、docs/HANDOFF.md 的解析（含真正的那份檔案）、TODO 卡片與知識庫條目怎麼對到系統（別名）、
以及系統登記（system_registry）跟中央 IAM 登記的系統、repo 的目錄、HANDOFF 的小節對得起來。"""

import ast
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend import progress_git, progress_handoff, progress_todo, system_progress, system_registry as registry
from backend.config import config

ROOT = Path(__file__).resolve().parents[2]


# ── Git ──────────────────────────────────────────────────────────────────

def test_git_reads_commits_of_one_directory_newest_first(git_repo):
    git_repo.commit({"todo-system/a.py": "1", "central-iam/x.py": "1"}, "feat(all): 一起改", days_ago=40)
    git_repo.commit({"todo-system/a.py": "2"}, "feat(todo): 第二次", days_ago=3)
    git_repo.commit({"central-iam/x.py": "2"}, "fix(iam): 只動 IAM", days_ago=1)
    todo = progress_git.commits("todo-system")
    assert [item["subject"] for item in todo] == ["feat(todo): 第二次", "feat(all): 一起改"], "只算動到這個目錄的提交"
    assert [item["subject"] for item in progress_git.commits("central-iam")] == ["fix(iam): 只動 IAM", "feat(all): 一起改"]
    first = todo[0]
    assert set(first) == {"sha", "short", "date", "author", "subject"} and first["author"] == "測試者" and len(first["short"]) >= 7
    assert abs((datetime.fromisoformat(first["date"]) - (datetime.now(timezone.utc) - timedelta(days=3))).total_seconds()) < 120
    head = progress_git.head()
    assert head["subject"] == "fix(iam): 只動 IAM" and head["short"] == progress_git.commits("central-iam")[0]["short"]
    assert progress_git.commits("") == [] and progress_git.commits("nope-system") == []


def test_git_can_read_a_file_at_head_without_a_working_directory(git_repo):
    git_repo.commit({"docs/HANDOFF.md": "# 第一版"}, "docs: 第一版")
    git_repo.commit({"docs/HANDOFF.md": "# 第二版"}, "docs: 第二版")
    assert progress_git.read_file("docs/HANDOFF.md") == "# 第二版"
    assert progress_git.read_file("docs/不存在.md") is None


def test_git_that_cannot_be_read_degrades_instead_of_failing(tmp_path):
    config.git_dir = str(tmp_path / "no-such-repo" / ".git")
    progress_git.clear_cache()
    assert progress_git.head() is None and progress_git.commits("todo-system") == [] and progress_git.read_file("docs/HANDOFF.md") is None
    assert "Git" in progress_git.last_error


def test_git_results_are_cached_until_cleared(git_repo):
    git_repo.commit({"todo-system/a.py": "1"}, "第一筆")
    assert len(progress_git.commits("todo-system")) == 1
    git_repo.commit({"todo-system/a.py": "2"}, "第二筆")
    assert len(progress_git.commits("todo-system")) == 1, "快取期間不重讀"
    progress_git.clear_cache()
    assert len(progress_git.commits("todo-system")) == 2


def test_git_is_read_only(git_repo):
    git_repo.commit({"todo-system/a.py": "1"}, "第一筆")
    before = sorted(path.relative_to(git_repo.root).as_posix() for path in (git_repo.root / ".git").rglob("*") if path.is_file())
    progress_git.head(); progress_git.commits("todo-system"); progress_git.read_file("todo-system/a.py")
    after = sorted(path.relative_to(git_repo.root).as_posix() for path in (git_repo.root / ".git").rglob("*") if path.is_file())
    assert before == after, "讀 Git 不會在 .git 裡新增任何檔案"


# ── HANDOFF ──────────────────────────────────────────────────────────────

SAMPLE = """# 換裝置接手說明

## 2. 其他
### central-iam
| 項目 | 狀態 |
| --- | --- |
| 不該出現 | 這是第 2 章的 |

## 3. 目前進度（以 main 為準）

### central-iam
| 項目 | 狀態 |
| --- | --- |
| 維護模式 | 已完成 |
| 主題同步 | 已推送；meeting 容器待重建 |
| 組織樹 | 已推送（migration `0031`）；**待部署** |
| 不用重建的 | 已推送，**不需要重建**容器 |

### mk-dashboard-system（行銷課專案管理平台）
| 項目 | 狀態 |
| --- | --- |
| 第一期 | 2026-11-04 完成，**尚未部署**（步驟見 README） |

### edutrack-system
EduTrack 移植（P1–P6）已推送，寄信功能預設關閉。

## 4. 之後
### 不該出現
| 項目 | 狀態 |
| a | b |
"""


def test_handoff_is_read_per_system_with_conservative_pending_flags():
    parsed = progress_handoff.parse(SAMPLE)
    assert list(parsed) == ["central-iam", "mk-dashboard-system", "edutrack-system"], "只讀「3. 目前進度」，小節名稱取括號前的第一個詞"
    iam = {item["title"]: item for item in parsed["central-iam"]}
    assert set(iam) == {"維護模式", "主題同步", "組織樹", "不用重建的"}
    assert [title for title, item in iam.items() if item["pending"]] == ["主題同步", "組織樹"], "待重建、待部署算；「不需要重建」不算"
    assert "待重建" in iam["主題同步"]["evidence"] and iam["組織樹"]["summary"] == "已推送（migration 0031）"
    assert parsed["mk-dashboard-system"][0]["pending"] is True and "尚未部署" in parsed["mk-dashboard-system"][0]["evidence"]
    prose = parsed["edutrack-system"]
    assert len(prose) == 1 and prose[0]["title"] == "說明" and prose[0]["pending"] is False and "EduTrack" in prose[0]["status"]
    assert progress_handoff.parse("") == {} and progress_handoff.parse("# 沒有目前進度") == {}


def test_the_real_handoff_file_has_a_section_for_every_registered_system():
    parsed = progress_handoff.parse((ROOT / "docs" / "HANDOFF.md").read_text(encoding="utf-8"))
    for client_id, info in registry.REGISTRY.items():
        if info["handoff"]:
            assert info["handoff"] in parsed and parsed[info["handoff"]], f"{client_id} 在 HANDOFF.md 找不到「{info['handoff']}」小節"
    assert all(item["status"] for items in parsed.values() for item in items)


# ── 系統登記與別名 ───────────────────────────────────────────────────────

def test_registry_covers_every_iam_system_and_every_directory_exists():
    source = (ROOT / "central-iam" / "iam" / "config.py").read_text(encoding="utf-8")
    labels = set(ast.literal_eval(re.search(r"DOWNSTREAM_SYSTEM_LABELS\s*=\s*(\{.*?\n\})", source, re.S).group(1))) | {"central-iam"}
    assert labels <= set(registry.REGISTRY), f"中央 IAM 登記的系統沒有登記在 system_registry：{sorted(labels - set(registry.REGISTRY))}"
    for client_id, info in registry.REGISTRY.items():
        if info["dir"]:
            assert (ROOT / info["dir"]).is_dir(), f"{client_id} 的目錄 {info['dir']} 不存在"
        assert info["aliases"], f"{client_id} 至少要有一個預設別名"


def test_alias_matching_is_precise():
    mentions = registry.mentions
    assert mentions("RAG 子系統要做權限", ["RAG"]) == "RAG" and mentions("rag-system 部署", ["rag-system"]) == "rag-system"
    assert mentions("storage 規劃", ["RAG"]) is None and mentions("aragon", ["RAG"]) is None, "英文別名要是完整單字"
    assert mentions("fragment", ["rag"]) is None
    assert mentions("會議系統錄音辨識", ["會議系統"]) == "會議系統" and mentions("新的會議紀錄", ["會議系統"]) is None
    assert mentions("Edutrack 月報", ["EduTrack"]) == "EduTrack", "不分大小寫"
    assert mentions("", ["TODO"]) is None and mentions("x", []) is None
    assert registry.unique(["a", "  管理部   TODO ", "管理部 todo", "TODO", "x"]) == ["管理部 TODO", "TODO"], "太短的與重複的（不分大小寫）去掉"
    names = registry.default_aliases("todo", "管理部 TODO（看板）")
    assert "todo-system" in names and "管理部 TODO" in names and "todo" not in [name.lower() for name in names], "代號太像一般單字（todo）不拿來比對"
    assert "meeting-system" in registry.default_aliases("meeting-system", "") and "edutrack" in registry.default_aliases("edutrack", "")


def card(**over):
    base = {"id": 1, "title": "一張卡片", "done": False, "done_at": None, "due_date": None, "created_at": datetime.now(timezone.utc), "updated_at": datetime.now(timezone.utc),
            "list_title": "開發", "board_id": 1, "board_title": "開發紀錄", "labels": [], "members": [], "last_comment": None}
    return {**base, **over}


def test_cards_are_matched_by_title_or_label_only_with_evidence():
    now = datetime.now(timezone.utc)
    cards = [
        card(id=1, title="會議系統：錄音檔辨識", members=["boss"]),
        card(id=2, title="別的事", labels=["會議系統"]),
        card(id=3, title="無關", last_comment={"body": "提到會議系統", "author": "x", "at": now}),
        card(id=4, title="會議系統：舊的完成", done=True, done_at=now - timedelta(days=5)),
        card(id=5, title="會議系統：很久以前完成", done=True, done_at=now - timedelta(days=90)),
    ]
    found = progress_todo.cards_for(cards, ["會議系統"])
    assert [item["id"] for item in found["open"]] == [1, 2] or [item["id"] for item in found["open"]] == [2, 1]
    assert {item["id"]: item["evidence"] for item in found["open"]} == {1: "標題含「會議系統」", 2: "標籤「會議系統」含「會議系統」"}
    assert [item["id"] for item in found["done"]] == [4] and found["openCount"] == 2 and found["doneCount"] == 1, "留言與內文不算、30 天前完成的不算"
    assert progress_todo.cards_for(cards, []) == {"open": [], "openCount": 0, "done": [], "doneCount": 0}


def test_status_entries_are_matched_by_subject_or_title():
    entries = [
        {"id": 1, "subject": "AI 會議整理系統", "title": "會議系統目前的狀態", "body": "已上線", "managed": "auto", "updated_at": datetime.now(timezone.utc)},
        {"id": 2, "subject": "別的專案", "title": "別的", "body": "x", "managed": "auto", "updated_at": datetime.now(timezone.utc)},
    ]
    found = progress_todo.status_for(entries, ["AI 會議整理系統"])
    assert [item["id"] for item in found] == [1] and found[0]["evidence"] == "名稱含「AI 會議整理系統」"
    assert progress_todo.status_for(entries, ["沒有"]) == []


def test_pending_evidence_is_the_whole_sentence_that_says_so():
    long_status = "前面很多字" * 40 + "待重建" + "後面很多字" * 40
    parsed = progress_handoff.parse("## 3. 目前進度\n\n### rag-system\n| 項目 | 狀態 |\n| --- | --- |\n"
                                    "| 修正 | 已完成、測試過。**待部署（要重建 rag-system）**，部署後自己補完；其他說明 |\n"
                                    f"| 很長 | {long_status} |\n")
    short, long = parsed["rag-system"]
    assert short["evidence"] == "待部署（要重建 rag-system），部署後自己補完", "以句號、分號為界，只留提到待部署的那一句（畫面上「還沒完成」就顯示這一句）"
    assert "待重建" in long["evidence"] and len(long["evidence"]) <= progress_handoff.EVIDENCE_LIMIT + 2 and long["evidence"].startswith("…") and long["evidence"].endswith("…"), "太長的句子留下前後一段"


# ── 狀態規則 ─────────────────────────────────────────────────────────────

def test_state_rules_are_fixed_and_visible(git_repo, monkeypatch):
    git_repo.commit({"docs/HANDOFF.md": "## 3. 目前進度\n\n### rag-system\n| 項目 | 狀態 |\n| --- | --- |\n| 關鍵字檢索 | 已推送；待重建 |\n\n### compute-center\n| 項目 | 狀態 |\n| --- | --- |\n| 整併 | 已完成 |\n",
                     "todo-system/a.py": "1", "meeting-system/a.py": "1", "rag-system/a.py": "1"}, "feat: 全部", days_ago=60)
    git_repo.commit({"meeting-system/a.py": "2"}, "fix(meeting): 剛改", days_ago=2)
    monkeypatch.setattr(progress_todo, "load_cards", lambda: [card(id=9, title="運算中心 接入", members=["boss"])])
    monkeypatch.setattr(progress_todo, "load_status_entries", lambda: [])
    snapshot = system_progress.Snapshot()
    states = {cid: snapshot.progress(cid, name, [])["state"] for cid, name in (("rag-system", "RAG"), ("meeting-system", "會議"), ("todo", "TODO"), ("compute-center", "運算中心"))}
    assert states == {"rag-system": "deploy", "meeting-system": "clear", "todo": "clear", "compute-center": "open"}, \
        "有進行中的卡片→有未完成的事；沒有卡片但有待部署→只剩待部署；兩者都沒有→目前沒有待辦（最近有沒有提交不影響，meeting-system 兩天前才改過）"
    rag = snapshot.progress("rag-system", "RAG", [])
    assert rag["handoff"]["pendingCount"] == 1 and system_progress.summary(rag)["pendingDeploy"] == 1
    assert system_progress.summary(rag)["remaining"] == [{"kind": "deploy", "title": "關鍵字檢索"}], "還剩什麼：待部署項目只帶標題"
    meeting = snapshot.progress("meeting-system", "會議", [])
    assert meeting["lastUpdate"]["source"] == "Git" and meeting["lastUpdate"]["text"] == "fix(meeting): 剛改"
    assert meeting["git"]["recent14"] == 1 and meeting["git"]["recent30"] == 1 and len(meeting["git"]["commits"]) == 2
    compute = snapshot.progress("compute-center", "運算中心", [])
    assert compute["lastUpdate"]["source"] == "TODO" and compute["todo"]["openCount"] == 1
    brief = system_progress.summary(compute)
    assert [(item["kind"], item["title"]) for item in brief["remaining"]] == [("card", "運算中心 接入")] and brief["remaining"][0]["id"] == 9 and brief["remaining"][0]["dueDate"] is None
    assert brief["members"] == ["boss"] and "commits" not in brief and "items" not in str(brief)
    assert system_progress.sources()["git"]["head"]["subject"] == "fix(meeting): 剛改" and system_progress.sources()["handoff"]["available"] is True


def test_external_systems_have_no_git_or_handoff_but_still_get_cards(git_repo, monkeypatch):
    git_repo.commit({"docs/HANDOFF.md": "## 3. 目前進度\n"}, "docs")
    monkeypatch.setattr(progress_todo, "load_cards", lambda: [card(id=1, title="CRM 報價單修正")])
    monkeypatch.setattr(progress_todo, "load_status_entries", lambda: [])
    crm = system_progress.Snapshot().progress("crm", "CRM", [])
    assert crm["git"]["tracked"] is False and crm["git"]["commits"] == [] and crm["handoff"]["items"] == []
    assert crm["todo"]["openCount"] == 1 and crm["state"] == "open"
