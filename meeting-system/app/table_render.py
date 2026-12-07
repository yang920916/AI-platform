import html


SAFE_TABLE_JS = """
const bindRows = () => {
    element.querySelectorAll('tr[data-row-index]').forEach((row) => {
        row.onclick = () => trigger('click', {index: Number(row.dataset.rowIndex)});
    });
};
bindRows();
watch('value', () => setTimeout(bindRows, 0));
"""


def render_html_table(
    headers: list[str],
    rows: list[list],
    empty_text: str,
    row_indexes: list[int] | None = None,
    row_styles: list[str] | None = None,
) -> str:
    """Render a Safari-safe table whose rows can emit their stable internal index.

    row_styles 是可選的、逐列的inline CSS字串（例如
    "background-color:#fff3cd;border-left:4px solid #e0a800;"），空字串
    代表這一列不需要額外樣式——刻意用inline style而不是另外建CSS
    class/stylesheet，因為這幾個safe-*class名稱目前完全沒有對應的CSS
    定義（這個表格本來就是純HTML、不依賴外部樣式表），inline style是
    唯一保證會生效的做法。預設None，向後相容既有三個呼叫端
    （knowledge_records.py／run_lifecycle.py／candidate_review.py自己的
    其他表格）完全不用改。"""
    if not rows:
        return (
            '<div class="safe-table-empty">'
            f"{html.escape(empty_text)}"
            "</div>"
        )
    head = "".join(f"<th>{html.escape(str(value))}</th>" for value in headers)
    body = []
    for position, row in enumerate(rows):
        cells = "".join(f"<td>{html.escape(str(value))}</td>" for value in row)
        attributes = []
        if row_indexes is not None and position < len(row_indexes):
            attributes.append('class="safe-clickable-row"')
            attributes.append(f'data-row-index="{int(row_indexes[position])}"')
        if row_styles is not None and position < len(row_styles) and row_styles[position]:
            attributes.append(f'style="{html.escape(row_styles[position])}"')
        row_attribute = (" " + " ".join(attributes)) if attributes else ""
        body.append(f"<tr{row_attribute}>{cells}</tr>")
    return (
        '<div class="safe-table-scroll"><table class="safe-data-table">'
        f"<thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody>"
        "</table></div>"
    )
