from pathlib import Path


ADMIN_HTML = Path(__file__).parents[1] / "backend" / "static" / "index.html"


def test_action_buttons_do_not_turn_table_cells_into_flex_containers():
    html = ADMIN_HTML.read_text(encoding="utf-8")

    assert '<td class="row-actions">' not in html
    assert html.count('<td><div class="row-actions">') == 2

