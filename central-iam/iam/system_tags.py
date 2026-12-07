"""系統卡片的「標籤」（hash tag 樣式）與 /portal「我的應用系統」的篩選選單。

標籤只是顯示用途：標出這個系統主要是給哪個公司／部門使用，不影響誰能
開啟哪個系統——能不能開啟仍然只看 roles 與 OAuth /authorize 的伺服器端
檢查。標籤的對照資料在 iam.config.SYSTEM_TAGS（跟系統名稱同一個檔案），
這裡只負責把它畫成小標籤、組出篩選選單與前端篩選腳本。

標籤分四種（見 tag_kind）：全公司、公司（範例／示範）、設定，其餘文字
一律視為「部門」標籤（例如「業務部」），所以新增部門只要在
SYSTEM_TAGS 寫上部門名稱，不需要改這個檔案。
"""

import html

from iam.config import TAG_COMPANIES, TAG_COMPANY_WIDE, TAG_SETTINGS

KIND_ALL = "all"
KIND_COMPANY = "company"
KIND_DEPARTMENT = "department"
KIND_SETTINGS = "settings"

# 篩選用的 key：「部門」本身是一個分類（任何有部門標籤的卡片都算），個別
# 部門另外用「dept:部門名稱」，讓選單可以同時提供「所有部門」與單一部門。
_ANY_DEPARTMENT_KEY = "dept"
_DEPARTMENT_KEY_PREFIX = "dept:"


def tag_kind(tag: str) -> str:
    if tag == TAG_COMPANY_WIDE:
        return KIND_ALL
    if tag in TAG_COMPANIES:
        return KIND_COMPANY
    if tag == TAG_SETTINGS:
        return KIND_SETTINGS
    return KIND_DEPARTMENT


def filter_keys(tags) -> list[str]:
    """一張卡片會被哪些篩選項目納入：標籤本身，部門標籤另外加上「部門」
    與「部門:名稱」兩個 key。"""
    keys: list[str] = []
    for tag in tags:
        if tag_kind(tag) == KIND_DEPARTMENT:
            keys.extend((_ANY_DEPARTMENT_KEY, _DEPARTMENT_KEY_PREFIX + tag))
        else:
            keys.append(tag)
    return keys


def card_tag_attr(tags) -> str:
    """放在卡片 <a> 上的 data-tags 屬性，前後都加 "|" 方便前端用
    split("|") 後精確比對，不會讓「業務部」誤中「業務部二課」。"""
    return f' data-tags="|{"|".join(html.escape(key) for key in filter_keys(tags))}|"'


def tag_chips_html(tags) -> str:
    if not tags:
        return ""
    chips = "".join(
        f'<span class="system-tag is-{tag_kind(tag)}">{html.escape(tag)}</span>' for tag in tags
    )
    return f'<div class="system-tags">{chips}</div>'


def filter_menu_html(tag_sets) -> str:
    """tag_sets 是「畫面上實際看得到的每一張卡片」的標籤清單——使用者沒有
    權限的系統不會出現在 /portal，所以選單也不該列出只有那些系統才有的
    分類，否則選了會是一片空白。完全沒有任何標籤時不顯示選單。"""
    counts: dict[str, int] = {}
    departments: list[str] = []
    for tags in tag_sets:
        for key in set(filter_keys(tags)):
            counts[key] = counts.get(key, 0) + 1
        for tag in tags:
            if tag_kind(tag) == KIND_DEPARTMENT and tag not in departments:
                departments.append(tag)

    def option(value: str, label: str) -> str:
        return f'<option value="{html.escape(value)}">{html.escape(label)}（{counts[value]}）</option>'

    options = [f'<option value="">全部（{len(tag_sets)}）</option>']
    for tag in (TAG_COMPANY_WIDE, *TAG_COMPANIES):
        if tag in counts:
            options.append(option(tag, tag))
    if len(departments) == 1:
        options.append(option(_ANY_DEPARTMENT_KEY, "部門"))
    elif departments:
        group = [option(_ANY_DEPARTMENT_KEY, "所有部門")]
        group.extend(option(_DEPARTMENT_KEY_PREFIX + name, name) for name in departments)
        options.append(f'<optgroup label="部門">{"".join(group)}</optgroup>')
    if TAG_SETTINGS in counts:
        options.append(option(TAG_SETTINGS, TAG_SETTINGS))

    if len(options) == 1:
        return ""
    return (
        '<label class="app-filter"><span>依標籤篩選</span>'
        f'<select id="app-filter">{"".join(options)}</select></label>'
    )


# 深色（預設）樣式，跟 MAINTENANCE_CARD_CSS 一樣由 /portal 內嵌；淺色主題
# 的覆寫在 static/theme.css。維護中的卡片整張變灰，標籤也跟著去色，不要
# 在一張灰掉的卡片上還有鮮豔的小標籤。
SYSTEM_TAG_CSS = """
.system-card[hidden]{display:none}
.section-head{flex-wrap:wrap;gap:12px}
.system-tags{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 18px}
.system-card p + .system-tags{margin-top:-8px}
.system-tag{font-size:12px;font-weight:700;line-height:1;padding:5px 9px;border-radius:999px;border:1px solid transparent;white-space:nowrap}
.system-tag.is-all{color:#f5a36a;background:rgba(235,103,14,.14);border-color:rgba(235,103,14,.32)}
.system-tag.is-company{color:#c9b0ff;background:rgba(150,110,255,.14);border-color:rgba(150,110,255,.34)}
.system-tag.is-department{color:#9bbcff;background:rgba(90,140,255,.14);border-color:rgba(90,140,255,.32)}
.system-tag.is-settings{color:#b4b8d6;background:rgba(255,255,255,.07);border-color:rgba(255,255,255,.16)}
.system-card.is-maintenance .system-tag{filter:grayscale(1);opacity:.65}
.app-filter{display:flex;align-items:center;gap:10px}
.app-filter span{flex:none;white-space:nowrap}
.app-filter select{appearance:none;-webkit-appearance:none;font:inherit;font-size:14px;font-weight:700;color:#ffffff;min-width:160px;padding:9px 36px 9px 14px;border:1px solid rgba(255,255,255,.18);border-radius:12px;cursor:pointer;background:rgba(8,10,32,.45) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='8' viewBox='0 0 12 8' fill='none'%3E%3Cpath d='M1 1.5l5 5 5-5' stroke='%23eb670e' stroke-width='1.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") no-repeat right 14px center}
.app-filter select:hover{border-color:rgba(235,103,14,.55)}
.app-filter select:focus-visible{outline:3px solid #f0b86e;outline-offset:2px}
.app-filter select option,.app-filter select optgroup{background:#1a2054;color:#ffffff}
.app-filter-empty{color:#9fa4d1;text-align:center;padding:36px 0;margin:0}
@media(max-width:800px){.app-filter{width:100%}.app-filter select{flex:1}}
"""

# 依選單值顯示／隱藏卡片。瀏覽器回上一頁、重新整理時可能把選單還原成
# 先前的選項，所以載入時也要套用一次，不能假設選單一定在「全部」。
APP_FILTER_SCRIPT = """<script>
(function () {
    var select = document.getElementById('app-filter');
    var grid = document.getElementById('app-grid');
    var empty = document.getElementById('app-filter-empty');
    if (!select || !grid) { return; }
    function apply() {
        var key = select.value;
        var shown = 0;
        grid.querySelectorAll('.system-card').forEach(function (card) {
            var tags = (card.getAttribute('data-tags') || '').split('|');
            var match = !key || tags.indexOf(key) !== -1;
            card.hidden = !match;
            if (match) { shown += 1; }
        });
        if (empty) { empty.hidden = shown > 0; }
    }
    select.addEventListener('change', apply);
    apply();
})();
</script>"""
