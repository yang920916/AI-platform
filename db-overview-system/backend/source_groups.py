"""功能群組：把一個 schema 裡很多張資料表，依功能歸成幾組，方便瀏覽與審查。

只影響顯示（首頁的群組卡片、按群組的關聯圖、群組關聯圖），不改任何資料庫，
也不影響權限與遮罩。設定放在這個檔案，經 Git 修改；沒有設定的 schema 完全不分組。

- patterns 可用 * 萬用字元，例如 "quote_*"。一張表若符合多個群組，取先列出的那組。
- 沒有符合任何群組的資料表（通常是剛新增的）自動歸到「未分類」，畫面上會提示。
- hub 表（例如 users：幾乎每張表都有「建立者」之類的欄位參照它）不計入群組之間的
  關聯，也不畫成連線，否則每個群組都會被它的連線淹沒。
"""

from __future__ import annotations

import fnmatch
from collections import Counter
from dataclasses import dataclass


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    description: str
    patterns: tuple[str, ...]


UNGROUPED = Group("_ungrouped", "未分類", "還沒有歸到任何功能群組的資料表（通常是剛新增的），請補進群組設定。", ())

# (來源, schema) → 群組。CRM 的 109 張資料表分成 15 組；分法由使用者核可。
GROUPS: dict[tuple[str, str], tuple[Group, ...]] = {
    ("crm", "public"): (
        Group("accounts", "帳號與權限", "CRM 的使用者、角色與帳號。", ("users", "user_roles", "accounts")),
        Group(
            "customers", "客戶與聯絡人", "客戶、聯絡人、客戶互動紀錄與潛在客戶（Leads）。",
            ("customers", "customer_types", "contacts", "customer_interactions", "customer_relationship_logs",
             "leads", "lead_interactions", "follow_events"),
        ),
        Group(
            "clinics", "診所與醫師", "診所、醫師，以及醫師與診所的隸屬關係。",
            ("clinics", "doctors", "doctor_clinic_affiliations", "customer_service_clinics", "clinic_prep_templates"),
        ),
        Group("quotes", "報價", "報價單、版本、附件、作廢申請與利潤模擬。", ("quotes", "quote_*")),
        Group(
            "orders", "訂單與合約", "訂單、訂單明細、附件、補件與作廢申請，以及合約與寄售。",
            ("orders", "order_items", "order_attachments", "order_contract_documents", "order_supplement_requests",
             "order_void_requests", "order_void_attachments", "contracts", "consignments"),
        ),
        Group(
            "logistics", "出貨與退換貨調撥", "出貨、退貨、換貨與庫存調撥。",
            ("shipments", "shipment_items", "order_shipments", "order_shipment_lines", "order_shipment_reports",
             "returns", "return_items", "exchanges", "exchange_items", "transfers", "transfer_items", "transfer_attachments"),
        ),
        Group(
            "inventory", "庫存與產品", "產品、規格、批號、庫存餘額與流水、倉位，以及效期退換。",
            ("products", "product_*", "inventory_*", "expiry_*"),
        ),
        Group("pricing", "定價", "定價範本與付款條件。", ("pricing_*", "payment_terms")),
        Group(
            "finance", "收款與財務", "收款、核銷、應收帳款、帳款爭議、財務核對與費用。",
            ("payments", "payment_allocations", "payment_receipts", "payment_receipt_attachments",
             "disputed_payments", "ar_documents", "finance_verifications", "expenses"),
        ),
        Group(
            "commissions", "佣金", "佣金規則、週期、明細與各種分配設定。",
            ("commissions", "commission_*", "customer_commission_allocs", "order_commission_splits",
             "service_clinic_commission_splits"),
        ),
        Group("overseas", "海外訂單", "海外客戶、海外訂單、交付與匯入批次。", ("overseas_*",)),
        Group(
            "surgical", "手術協助與服務", "手術協助、服務類型、借測、失敗案例與業務交接確認。",
            ("surgical_*", "service_types", "field_loan_records", "failure_*", "sales_handin_confirmations"),
        ),
        Group(
            "daily", "日常工作", "日報、拜訪、任務、待辦、行事曆與通知。",
            ("daily_report*", "visits", "tasks", "todos", "calendar_events", "notifications"),
        ),
        Group("approvals", "審核流程", "審核申請、步驟與動作。", ("approval_*",)),
        Group(
            "misc", "其他", "稽核紀錄、文件照片、自訂欄位與系統版本紀錄。",
            ("audit_logs", "document_photos", "custom_field_*", "schema_migrations"),
        ),
    ),
}

HUB_TABLES: dict[tuple[str, str], frozenset[str]] = {
    ("crm", "public"): frozenset({"users"}),
}


def config_for(source: str, schema: str) -> tuple[Group, ...] | None:
    return GROUPS.get((source, schema))


def hubs_for(source: str, schema: str) -> frozenset[str]:
    return HUB_TABLES.get((source, schema), frozenset())


def group_of(groups: tuple[Group, ...], table: str) -> Group:
    for group in groups:
        if any(fnmatch.fnmatchcase(table, pattern) for pattern in group.patterns):
            return group
    return UNGROUPED


def matching_groups(groups: tuple[Group, ...], table: str) -> list[Group]:
    """符合這張表的所有群組（設定正確時只會有一個；給測試檢查重疊用）。"""
    return [g for g in groups if any(fnmatch.fnmatchcase(table, pattern) for pattern in g.patterns)]


def summarize(source: str, schema: str, tables: list[dict], relations: list[dict]) -> dict | None:
    """替 get_subsystem 的結果加上群組資訊：每張表的 group、群組清單與群組之間的關聯數。
    沒有群組設定的 schema 回 None（完全不分組）。"""
    groups = config_for(source, schema)
    if groups is None:
        return None
    hubs = hubs_for(source, schema)
    by_table = {t["name"]: group_of(groups, t["name"]).id for t in tables}

    summary = []
    for group in (*groups, UNGROUPED):
        members = [t for t in tables if by_table[t["name"]] == group.id]
        if not members and group is UNGROUPED:
            continue
        summary.append(
            {
                "id": group.id,
                "name": group.name,
                "description": group.description,
                "table_count": len(members),
                "approx_rows": sum(t["approx_rows"] for t in members),
                "total_bytes": sum(t["total_bytes"] for t in members),
            }
        )

    links: Counter = Counter()
    for rel in relations:
        if rel["ref_schema"] != schema or rel["table"] in hubs or rel["ref_table"] in hubs:
            continue
        a, b = by_table.get(rel["table"]), by_table.get(rel["ref_table"])
        if a is None or b is None or a == b:
            continue
        links[tuple(sorted((a, b)))] += 1

    return {
        "table_groups": by_table,
        "groups": summary,
        "group_links": [{"a": a, "b": b, "count": n} for (a, b), n in sorted(links.items())],
        "hub_tables": sorted(hubs),
    }
