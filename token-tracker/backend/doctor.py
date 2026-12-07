"""上線前自我檢查（企劃書 V1-S5-04）：部署後在容器裡執行一次，確認設定齊全、資料庫結構到位、
沒有把測試資料或示範帳號帶進正式環境。

    sudo docker compose exec token-tracker python -m backend.doctor

每一項回報 OK／WARN／FAIL；只要有 FAIL，結束代碼就是 1。只讀取，不修改任何資料。
"""

import json
import os
import re
import sys
from dataclasses import asdict, dataclass

from . import database, iam_directory
from .config import config

OK, WARN, FAIL = "OK", "WARN", "FAIL"
REQUIRED_TABLES = ("accounts", "snapshots", "alert_state", "preferences", "audit_log", "period_history", "daily_usage")
# 本機開發與示範用的帳號名稱（例如 admin_cli.py bootstrap-demo 建立的 meeting_user／meeting_admin）。
DEMO_NAME = re.compile(r"(^|[._-])(demo|test|tester|example|sample|dummy|meeting_user|meeting_admin|mkuser|mkboss|quser|qadmin)([._-]|\d|$)", re.I)
DEMO_LABEL = re.compile(r"模擬|測試|示範|demo|test", re.I)
AGENT_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "agent", "token_tracker_agent.py")


@dataclass
class Check:
    level: str
    name: str
    detail: str


def _examples(items, limit: int = 5) -> str:
    items = sorted(set(items))
    return "、".join(items[:limit]) + (f" 等 {len(items)} 個" if len(items) > limit else "")


def check_settings() -> list[Check]:
    checks = []
    checks.append(Check(OK if config.db_password else FAIL, "資料庫密碼", "已設定" if config.db_password else "TOKEN_TRACKER_DB_PASSWORD 沒設定，連不上資料庫"))
    checks.append(Check(OK if config.gateway_secret_configured else FAIL, "session 簽章金鑰",
                        "已設定" if config.gateway_secret_configured else "TOKEN_TRACKER_GATEWAY_SECRET 沒設定：每次重啟都會隨機產生，所有人都要重新登入"))
    checks.append(Check(OK if config.oauth_client_secret else FAIL, "中央 IAM 憑證",
                        "已設定" if config.oauth_client_secret else "TOKEN_TRACKER_IAM_CLIENT_SECRET 沒設定：無法登入、送不出提醒、也無法對名單"))
    checks.append(Check(OK if config.link_key else WARN, "連結碼金鑰",
                        "已設定（連結碼以金鑰做 HMAC 保管）" if config.link_key else "TOKEN_TRACKER_LINK_KEY 沒設定：連結碼只用單純的雜湊保管；資料庫或備份檔外流時沒有第二道防線，也無法讓還原到測試環境的連結碼失效"))
    checks.append(Check(OK if config.maintenance_enabled else WARN, "背景工作",
                        "已啟用（補存歷史、久未回報提醒、對名單、清理）" if config.maintenance_enabled else "TOKEN_TRACKER_MAINTENANCE_ENABLED=false：不會補存歷史、不會提醒、不會清除失去角色的成員"))
    checks.append(Check(OK if os.path.exists(AGENT_FILE) else FAIL, "回報程式檔案", "可供下載" if os.path.exists(AGENT_FILE) else "agent/token_tracker_agent.py 不存在，使用者下載不到"))
    return checks


def check_database() -> tuple[list[Check], bool]:
    try:
        database.fetch_one("SELECT 1 AS ok")
    except Exception as exc:
        return [Check(FAIL, "資料庫連線", f"連不上（{type(exc).__name__}）：請確認 TOKEN_TRACKER_DB_PASSWORD 與 token-tracker-migrate 有成功執行")], False
    checks = [Check(OK, "資料庫連線", f"已連上（schema {config.db_schema}）")]
    present = {row["table_name"] for row in database.fetch_all("SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (config.db_schema,))}
    missing = [name for name in REQUIRED_TABLES if name not in present]
    checks.append(Check(FAIL if missing else OK, "資料表與 migration", f"缺少 {_examples(missing)}：token-tracker-migrate 沒有成功執行" if missing else f"{len(REQUIRED_TABLES)} 張資料表都在"))
    purge = database.fetch_one("SELECT to_regprocedure('purge_old_audit()') IS NOT NULL AS present")
    checks.append(Check(OK if purge and purge["present"] else FAIL, "稽核清理函式", "存在" if purge and purge["present"] else "purge_old_audit() 不存在"))
    return checks, not missing


def check_data(holders: dict | None) -> list[Check]:
    checks = []
    owners = [row["owner_username"] for row in database.fetch_all("SELECT DISTINCT owner_username FROM accounts")]
    total = database.fetch_one("SELECT count(*) AS n FROM accounts")["n"]
    checks.append(Check(OK, "已連結的帳號", f"{total} 個帳號，{len(owners)} 位成員"))

    demo_owners = [name for name in owners if DEMO_NAME.search(name)]
    checks.append(Check(FAIL if demo_owners else OK, "沒有示範／測試成員的連結",
                        f"這些成員看起來是測試或示範帳號：{_examples(demo_owners)}。請在網頁以管理者身分停用它們的連結" if demo_owners else "沒有發現"))
    labels = [row["display_name"] for row in database.fetch_all("SELECT display_name FROM accounts") if DEMO_LABEL.search(row["display_name"])]
    checks.append(Check(WARN if labels else OK, "沒有示範名稱的帳號", f"帳號名稱像測試資料：{_examples(labels)}" if labels else "沒有發現"))

    legacy = database.fetch_one("SELECT count(*) AS n FROM accounts WHERE link_token_hash NOT LIKE 'v2$%%'")["n"]
    if config.link_key:
        checks.append(Check(OK if not legacy else WARN, "連結碼保管格式", "全部已用金鑰保管" if not legacy else f"{legacy} 個舊格式的連結碼（該帳號下一次回報時會自動升級）"))

    if holders is not None:
        orphans = [name for name in owners if name not in holders]
        checks.append(Check(WARN if orphans else OK, "成員都還有角色", f"這些成員已不具備 quota:user／quota:admin（下一輪對名單時會清除）：{_examples(orphans)}" if orphans else "都有"))
        demo_holders = [name for name in holders if DEMO_NAME.search(name)]
        checks.append(Check(FAIL if demo_holders else OK, "沒有示範帳號持有角色",
                            f"示範／測試帳號持有額度監控角色：{_examples(demo_holders)}。正式環境不要跑 bootstrap-demo，請到中央 IAM 收回" if demo_holders else "沒有發現"))
    return checks


def check_iam() -> tuple[list[Check], dict | None]:
    try:
        holders = iam_directory.list_role_holders()
    except iam_directory.DirectoryUnavailable as exc:
        return [Check(FAIL, "中央 IAM", f"問不到名單：{exc}")], None
    admins = [name for name, info in holders.items() if config.admin_role in info.get("roles", [])]
    checks = [Check(OK, "中央 IAM", f"連得上，憑證有效；{len(holders)} 位成員持有角色")]
    checks.append(Check(OK if admins else WARN, "有管理者", f"{len(admins)} 位 quota:admin" if admins else "沒有任何人持有 quota:admin：沒有人看得到全公司總覽與稽核紀錄（請在中央 IAM 授權）"))
    return checks, holders


def run_checks() -> list[Check]:
    checks = check_settings()
    db_checks, tables_ok = check_database()
    checks += db_checks
    iam_checks, holders = check_iam()
    checks += iam_checks
    if tables_ok:
        checks += check_data(holders)
    return checks


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    checks = run_checks()
    if "--json" in argv:
        print(json.dumps([asdict(check) for check in checks], ensure_ascii=False, indent=2))
    else:
        for check in checks:
            print(f"[{check.level:<4}] {check.name}：{check.detail}")
        counts = {level: sum(1 for c in checks if c.level == level) for level in (OK, WARN, FAIL)}
        print(f"\n共 {len(checks)} 項：OK {counts[OK]}、WARN {counts[WARN]}、FAIL {counts[FAIL]}")
        if counts[FAIL]:
            print("有 FAIL：先處理再上線。")
    return 1 if any(c.level == FAIL for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
