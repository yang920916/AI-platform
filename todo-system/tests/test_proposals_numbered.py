"""repo 裡每一份企劃書都要照固定寫法（V#-S#-##）書寫，管理部 TODO 才抓得到進度（規則見 NEW_SUBSYSTEM_GUIDE.md 6.6.1）。
用真正的解析器（plan_numbering.parse_numbered）讀真正的檔案，不在測試裡另寫一套規則：
  * 前 14 行有「版本：V#」與 2～6 字的「簡稱」；同一個系統（system_registry 的 plans）裡簡稱不重複；
  * 至少一個 `### V#-S#` 階段，每個階段底下至少一個 `V#-S#-##` 小事項；
  * 解析器沒有「讀不準」的地方（沒有編號的待辦、編號對不上階段、重複編號…）。
之後新增或升版企劃書沒照這個寫法，這裡就會失敗，並指出是哪一份、哪裡。"""

from pathlib import Path

from backend import plan_cards, plan_numbering, system_registry

ROOT = Path(__file__).resolve().parents[2]
SKIP_PARTS = {".git", ".claude", ".Codex", "node_modules", ".venv"}


def proposals() -> list[str]:
    found = []
    for file in sorted(ROOT.rglob("*.md")):
        if any(part in SKIP_PARTS for part in file.parts):
            continue
        if not plan_cards.is_plan_filename(file.name):
            continue
        if plan_cards.only_by_naming(file.name) and not plan_numbering.parse_numbered(file.read_text(encoding="utf-8")).looks_like_plan:
            continue
        found.append(file.relative_to(ROOT).as_posix())
    return found


def parsed(path: str) -> plan_numbering.Numbered:
    return plan_numbering.parse_numbered((ROOT / path).read_text(encoding="utf-8"))


def test_there_are_proposals_to_check():
    assert len(proposals()) >= 16, "repo 裡的企劃書不應該憑空變少（有就是搬走或改名了，要同步更新這個測試與 system_registry）"


def test_every_proposal_has_version_and_shortname_in_the_first_lines():
    wrong = {}
    for path in proposals():
        result = parsed(path)
        issues = []
        if result.declared_version is None:
            issues.append("前 14 行沒有「版本：V#」")
        if result.shortname is None:
            issues.append(result.shortname_problem or "前 14 行沒有「簡稱：○○」（2～6 字）")
        if issues:
            wrong[path] = issues
    assert not wrong, f"企劃書開頭要寫版本與簡稱：{wrong}"


def test_every_proposal_has_numbered_stages_and_items_and_nothing_unreadable():
    wrong = {}
    for path in proposals():
        result = parsed(path)
        issues = list(result.problems)
        if not result.stages:
            issues.append("沒有任何「### V#-S# 階段名稱」")
        issues += [f"{stage.label} 底下沒有 V#-S#-## 小事項" for stage in result.stages if not stage.items]
        if issues:
            wrong[path] = issues
    assert not wrong, f"企劃書的階段與小事項要照 V#-S#-## 書寫：{wrong}"


def test_every_proposal_fits_in_what_a_card_attachment_reader_takes():
    """卡片附件最多只讀 MAX_TEXT 個字（plan_sync 讀的是同一個 attachment_text）：企劃書超過就會被截掉，
    後面的階段與事項上傳後卡片不會新增，而且卡片上會出現「文件太長」的提醒。工程規格（API、資料表）請搬到
    「技術備忘」檔（檔名不含「企劃書」），不要讓企劃書長到超過。"""
    from backend.attachment_text import MAX_TEXT

    too_long = {}
    for path in proposals():
        text = (ROOT / path).read_text(encoding="utf-8")
        if len(text) > MAX_TEXT:
            full = plan_numbering.parse_numbered(text)
            cut = plan_numbering.parse_numbered(text[:MAX_TEXT])
            lost = sum(len(stage.items) for stage in full.stages) - sum(len(stage.items) for stage in cut.stages)
            too_long[path] = f"{len(text)} 字，超過上限 {MAX_TEXT}（卡片讀不到 {lost} 個小事項）"
    assert not too_long, f"企劃書太長，上傳到卡片會被截掉：{too_long}"


def test_the_declared_version_covers_every_stage_in_the_document():
    """升版的文件保留舊版本的階段：文件宣告的版本不可小於文件裡出現過的最大 V 數。"""
    wrong = {path: f"宣告 V{result.declared_version}，但文件裡有 V{max(stage.v for stage in result.stages)} 的階段"
             for path in proposals() for result in [parsed(path)]
             if result.stages and result.declared_version is not None and max(stage.v for stage in result.stages) > result.declared_version}
    assert not wrong, wrong


def test_shortnames_are_unique_within_a_system_and_registered_plans_exist():
    """同一個系統有好幾份企劃書時，簡稱用來分開它們：不可重複（否則卡片上的大代辦事項會對不上）。"""
    repeated = {}
    for client_id, info in system_registry.REGISTRY.items():
        names: dict[str, list[str]] = {}
        for path in info.get("plans", []):
            assert (ROOT / path).is_file(), f"{client_id} 登記的企劃書不存在：{path}"
            names.setdefault(parsed(path).shortname or "", []).append(path)
        duplicates = {name: paths for name, paths in names.items() if len(paths) > 1}
        if duplicates:
            repeated[client_id] = duplicates
    assert not repeated, f"同一個系統裡簡稱重複：{repeated}"
