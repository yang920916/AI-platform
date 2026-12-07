from backend import subsystems


def test_assistant_schema_has_a_name_description_and_own_migration_tracker():
    label, description = subsystems.display_info("assistant", None)
    assert label == "工具間助理"
    assert "整欄遮罩" in description
    assert subsystems.tracker_for("assistant") == ("assistant", "schema_migrations", "versioned")
