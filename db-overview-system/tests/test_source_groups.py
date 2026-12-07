"""功能群組設定：CRM 的 109 張資料表分成 15 組，每一張剛好屬於一組。"""

from collections import Counter

from backend import source_groups as sg

# VM 上 CRM 資料庫 public schema 的全部資料表（2026-10-27 由使用者貼出；108 張加 schema_migrations）。
CRM_TABLES = """
accounts approval_actions approval_requests approval_steps ar_documents audit_logs calendar_events clinic_prep_templates
clinics commission_allocation_template_items commission_allocation_templates commission_cycles commission_entries
commission_rules commissions consignments contacts contracts custom_field_definitions custom_field_values
customer_commission_allocs customer_interactions customer_relationship_logs customer_service_clinics customer_types
customers daily_report_customer_status_updates daily_report_stops daily_reports disputed_payments
doctor_clinic_affiliations doctors document_photos exchange_items exchanges expenses expiry_replacements expiry_returns
failure_cases failure_replacements field_loan_records finance_verifications follow_events inventory_balances
inventory_documents inventory_ledger inventory_locations lead_interactions leads notifications order_attachments
order_commission_splits order_contract_documents order_items order_shipment_lines order_shipment_reports
order_shipments order_supplement_requests order_void_attachments order_void_requests orders overseas_customers
overseas_import_batch_customers overseas_import_batch_orders overseas_import_batches overseas_order_deliveries
overseas_order_history overseas_order_items overseas_orders payment_allocations payment_receipt_attachments
payment_receipts payment_terms payments pricing_template_items pricing_templates product_batches product_categories
product_families product_skus products quote_attachments quote_items quote_profit_simulations quote_types
quote_versions quote_void_attachments quote_void_requests quotes return_items returns sales_handin_confirmations
schema_migrations service_clinic_commission_splits service_types shipment_items shipments surgical_assist_attachments
surgical_assist_items surgical_assists surgical_fee_levels tasks todos transfer_attachments transfer_items transfers
user_roles users visits
""".split()

EXPECTED_COUNTS = {
    "帳號與權限": 3, "客戶與聯絡人": 8, "診所與醫師": 5, "報價": 8, "訂單與合約": 9, "出貨與退換貨調撥": 12,
    "庫存與產品": 11, "定價": 3, "收款與財務": 8, "佣金": 9, "海外訂單": 8, "手術協助與服務": 9,
    "日常工作": 8, "審核流程": 3, "其他": 5,
}


def test_the_vm_table_list_has_109_tables():
    assert len(CRM_TABLES) == 109 == len(set(CRM_TABLES))


def test_every_crm_table_belongs_to_exactly_one_group():
    groups = sg.config_for("crm", "public")
    problems = {name: [g.id for g in sg.matching_groups(groups, name)] for name in CRM_TABLES
                if len(sg.matching_groups(groups, name)) != 1}
    assert problems == {}  # 沒有漏掉、也沒有同時符合兩組的資料表


def test_group_sizes_match_the_approved_grouping():
    groups = sg.config_for("crm", "public")
    counts = Counter(sg.group_of(groups, name).name for name in CRM_TABLES)
    assert dict(counts) == EXPECTED_COUNTS
    assert sum(counts.values()) == 109


def test_group_definitions_are_well_formed():
    groups = sg.config_for("crm", "public")
    assert len(groups) == 15
    assert len({g.id for g in groups}) == 15 and len({g.name for g in groups}) == 15
    assert all(g.description and g.patterns for g in groups)
    assert sg.UNGROUPED.id not in {g.id for g in groups}


def test_new_tables_follow_their_prefix_or_fall_into_ungrouped():
    groups = sg.config_for("crm", "public")
    assert sg.group_of(groups, "quote_new_thing").name == "報價"  # 用前綴萬用字元，新表自動歸組
    assert sg.group_of(groups, "overseas_new_thing").name == "海外訂單"
    assert sg.group_of(groups, "brand_new_feature") is sg.UNGROUPED


def test_hub_tables_and_unconfigured_schemas():
    assert sg.hubs_for("crm", "public") == frozenset({"users"})
    assert sg.hubs_for("platform", "iam") == frozenset()
    assert sg.config_for("platform", "iam") is None
    assert sg.summarize("platform", "iam", [], []) is None  # 沒有設定的 schema 完全不分組


def _table(name, rows=10, size=100):
    return {"name": name, "approx_rows": rows, "total_bytes": size}


def _rel(table, ref, schema="public"):
    return {"table": table, "ref_table": ref, "ref_schema": schema}


def test_summary_counts_links_between_groups_but_not_through_hubs():
    tables = [_table("users"), _table("customers", 5, 50), _table("orders", 7, 70), _table("order_items"), _table("mystery")]
    relations = [
        _rel("orders", "customers"),        # 客戶 ↔ 訂單
        _rel("order_items", "orders"),      # 同一組，不算
        _rel("orders", "users"),            # 指向 hub，不算
        _rel("users", "customers"),         # 從 hub 出發，不算
        _rel("orders", "elsewhere", "other_schema"),  # 別的 schema，不算
    ]

    summary = sg.summarize("crm", "public", tables, relations)

    assert summary["table_groups"]["mystery"] == "_ungrouped"
    assert summary["group_links"] == [{"a": "customers", "b": "orders", "count": 1}]
    assert summary["hub_tables"] == ["users"]
    by_id = {g["id"]: g for g in summary["groups"]}
    assert by_id["orders"]["table_count"] == 2 and by_id["orders"]["approx_rows"] == 17
    assert by_id["_ungrouped"]["table_count"] == 1 and by_id["_ungrouped"]["name"] == "未分類"
    assert by_id["accounts"]["table_count"] == 1


def test_ungrouped_group_is_listed_only_when_needed():
    summary = sg.summarize("crm", "public", [_table("users"), _table("customers")], [])
    assert "_ungrouped" not in {g["id"] for g in summary["groups"]}
    assert len(summary["groups"]) == 15  # 沒有資料表的群組也列出（表數 0），畫面上看得到完整分法
