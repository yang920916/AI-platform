"""部署後的自我檢查：  python -m backend.doctor

在 VM 上這樣執行（每次部署或排查問題時跑一次）：
    sudo docker compose exec mk-dashboard-system python -m backend.doctor

一項一項檢查：設定有沒有補齊、資料庫連得上而且帳號權限是最小的、結構是不是最新、中央 IAM 連得上而且
憑證正確、每日提醒的狀態。每項用 ✓（正常）、⚠（要注意但不影響使用）、✗（有問題，要處理）標示，
有任何 ✗ 時結束代碼是 1。不會修改任何資料，也不會印出任何密碼。
"""

import sys
from pathlib import Path

from .config import config
from .database import cursor, transaction
from .errors import ApiError
from .iam_directory import list_iam_users
from .reminders import admin as reminder_admin
from .reminders.runner import local_now

OK, WARN, FAIL = "✓", "⚠", "✗"

EXPECTED_TABLES = (
    "roles", "people", "member_roles", "projects", "project_agenda", "tasks", "responsibility_profiles",
    "sync_state", "audit_log", "reminder_runs", "reminder_deliveries", "user_preferences",
)
STATIC = Path(__file__).resolve().parent / "static"


def check_settings() -> list[tuple[str, str]]:
    results = []
    if config.gateway_secret_configured:
        results.append((OK, "session 簽章金鑰（MK_DASHBOARD_GATEWAY_SECRET）已設定"))
    else:
        results.append((WARN, "沒有設定 MK_DASHBOARD_GATEWAY_SECRET：簽章金鑰每次啟動隨機產生，服務一重啟所有人都要重新登入。請在 .env 設定一個長隨機值"))
    if config.oauth_client_secret:
        results.append((OK, "中央 IAM 憑證（MK_DASHBOARD_IAM_CLIENT_SECRET）已設定"))
    else:
        results.append((FAIL, "沒有設定 MK_DASHBOARD_IAM_CLIENT_SECRET：無法登入，也無法送出每日提醒"))
    results.append((OK if config.secure_cookie else WARN,
                    "cookie 帶 Secure（走 HTTPS）" if config.secure_cookie else "cookie 沒有 Secure 旗標：目前是純 HTTP 內網的預設；若之後改走 HTTPS，請把 PLATFORM_COOKIE_SECURE 設成 true"))
    results.append((OK, f"時區 {config.timezone}，現在 {local_now():%Y/%m/%d %H:%M}；登入有效 {config.session_hours} 小時"))
    missing = [name for name in ("index.html", "vendor/pptxgen.bundle.js", "js/main.js") if not (STATIC / name).exists()]
    results.append((FAIL, f"缺少前端檔案：{'、'.join(missing)}") if missing else (OK, "前端檔案齊全（含本機的 pptxgenjs，不連外部網路）"))
    return results


def check_database() -> list[tuple[str, str]]:
    results = []
    try:
        with transaction() as conn:
            cur = cursor(conn)
            cur.execute("SELECT current_user AS who, rolsuper, rolcreatedb, rolcreaterole FROM pg_roles WHERE rolname = current_user")
            role = cur.fetchone()
            results.append((OK, f"資料庫連得上（{config.db_host}:{config.db_port}/{config.db_name}，帳號 {role['who']}）"))
            if role["rolsuper"] or role["rolcreatedb"] or role["rolcreaterole"]:
                results.append((FAIL, "應用程式的資料庫帳號權限過大（超級使用者／可建資料庫／可建角色），請改回最小權限帳號"))
            else:
                results.append((OK, "應用程式的資料庫帳號是最小權限（不是超級使用者，不能建資料庫或角色）"))
            cur.execute("SELECT has_schema_privilege(current_user, %s, 'CREATE') AS can_create", (config.db_schema,))
            results.append((FAIL, "應用程式帳號可以在資料庫結構裡建立物件，權限過大") if cur.fetchone()["can_create"] else (OK, "應用程式帳號不能修改資料庫結構"))
            cur.execute(
                "SELECT has_table_privilege(current_user, 'audit_log', 'DELETE') AS d, has_table_privilege(current_user, 'audit_log', 'UPDATE') AS u"
            )
            privileges = cur.fetchone()
            results.append((FAIL, "應用程式帳號可以修改或刪除操作紀錄，不符合「紀錄不可竄改」") if privileges["d"] or privileges["u"] else (OK, "操作紀錄在資料庫層不能被修改或刪除"))

            cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (config.db_schema,))
            present = {row["table_name"] for row in cur.fetchall()}
            absent = [name for name in EXPECTED_TABLES if name not in present]
            cur.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_schema = %s AND table_name = 'people' AND column_name = 'nickname'",
                (config.db_schema,),
            )
            if "people" in present and not cur.fetchone():
                absent.append("people.nickname（成員主檔，migration 0004）")
            if absent:
                results.append((FAIL, f"資料庫結構不是最新：缺少 {'、'.join(absent)}。請執行 docker compose up -d --build（會自動套用 migration）"))
            else:
                cur.execute("SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = %s AND p.proname = 'purge_audit_log'", (config.db_schema,))
                results.append((OK, "資料庫結構是最新的") if cur.fetchone() else (FAIL, "缺少 purge_audit_log()（清除過期操作紀錄用），請重新套用 migration"))
                cur.execute(
                    "SELECT (SELECT count(*) FROM projects) AS projects, (SELECT count(*) FROM tasks) AS tasks, (SELECT count(*) FROM people) AS people, "
                    "(SELECT count(*) FROM audit_log) AS audit, (SELECT min(occurred_at) FROM audit_log) AS oldest, (SELECT revision FROM sync_state) AS revision"
                )
                n = cur.fetchone()
                oldest = f"，最早一筆 {n['oldest']:%Y/%m/%d}" if n["oldest"] else ""
                results.append((OK, f"資料：{n['projects']} 個專案、{n['tasks']} 項任務、{n['people']} 位人員；操作紀錄 {n['audit']} 筆{oldest}；修訂號 {n['revision']}"))
                if n["projects"] == 0 and n["tasks"] == 0:
                    results.append((WARN, "目前沒有任何專案與任務（還沒匯入資料？）。匯入正式資料前請保持每日提醒關閉"))
    except Exception as exc:  # 連不上時給白話原因，不印堆疊
        results.append((FAIL, f"資料庫連不上或查詢失敗：{str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__}。請檢查 MK_DASHBOARD_DB_PASSWORD 與 mk-dashboard-migrate 的 log"))
    return results


def check_iam() -> list[tuple[str, str]]:
    if not config.oauth_client_secret:
        return [(WARN, "略過中央 IAM 檢查（沒有設定憑證）")]
    try:
        users = list_iam_users()
    except ApiError as exc:
        return [(FAIL, f"中央 IAM：{exc.message}。請確認 central-iam 在運作、已執行 register-mk-dashboard，且 .env 的 MK_DASHBOARD_IAM_CLIENT_SECRET 與註冊時一致")]
    admins = sum(1 for user in users if config.admin_role in user["roles"])
    results = [(OK, f"中央 IAM 連得上，憑證正確（{len(users)} 位帳號有 MK_Dashboard 角色，其中 {admins} 位主管）")]
    if not admins:
        results.append((WARN, "還沒有任何帳號被授予 MK_Dashboard:admin：請到中央平台「帳號管理 → 指派權限」授權主管"))
    return results


def check_reminders() -> list[tuple[str, str]]:
    status = reminder_admin.status()
    days = "、".join("一二三四五六日"[d - 1] for d in status["days"])
    if not status["enabled"]:
        return [(WARN, "每日提醒目前是關閉的（MK_DASHBOARD_REMINDERS_ENABLED=false）。資料匯入並確認後，記得改成 true")]
    if not status["configured"]:
        return [(FAIL, "每日提醒已開啟，但沒有中央 IAM 憑證，不會送出")]
    results = [(OK, f"每日提醒開啟：週{days} {status['time']} 送出，最晚補送到 {status['catchupUntil']}")]
    last = status["last"]
    if last is None:
        results.append((OK, "還沒有執行過（到了提醒時間才會第一次執行）"))
    elif last["status"] == "ok":
        results.append((OK, f"最近一次 {last['date']}：已送出 {last['sent']}／{last['recipients']} 位"))
    elif last["status"] == "running":
        results.append((OK, f"最近一次 {last['date']}：進行中（已送出 {last['sent']}／{last['recipients']} 位）"))
    else:
        reasons = "；".join(f"{f['name']}：{f['error']}" for f in last["failures"][:3])
        results.append((WARN, f"最近一次 {last['date']}：{'部分失敗' if last['status'] == 'partial' else '全部失敗'}（已送出 {last['sent']}、失敗 {last['failed']}）。{reasons}"))
    return results


def run() -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    for title, check in (("設定", check_settings), ("資料庫", check_database), ("中央 IAM", check_iam), ("每日提醒", check_reminders)):
        results.append(("=", title))
        try:
            results.extend(check())
        except Exception as exc:
            results.append((FAIL, f"{title}檢查時發生錯誤：{type(exc).__name__}"))
    return results


def main() -> int:
    results = run()
    for status, message in results:
        print(f"\n【{message}】" if status == "=" else f"  {status} {message}")
    failures = sum(1 for status, _ in results if status == FAIL)
    warnings = sum(1 for status, _ in results if status == WARN)
    print(f"\n結果：{failures} 項有問題，{warnings} 項要注意。" + ("" if failures else " 沒有需要立刻處理的問題。"))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
