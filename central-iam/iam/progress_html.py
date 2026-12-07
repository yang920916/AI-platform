from iam.icons import card_icon_html


# 「SOS 求救站」卡片區塊裡「管理部 TODO」這張小卡片的樣式——刻意沿用聯絡人卡
# （.contact-card／.contact-icon）同一套玻璃擬態視覺語言，只換一個琥珀色調
# （跟 MAINTENANCE_CARD_CSS 的 .maintenance-badge 同一個顏色），讓它在一排
# 聯絡人卡片中看起來是同一家族、但語意上是「狀態／動作」而不是「人」。
PROGRESS_ENTRY_CARD_CSS = """
.progress-link-card{text-decoration:none;color:inherit;cursor:pointer}
.progress-link-card .contact-icon{background:rgba(240,184,110,.16);color:#f0b86e}
"""


def progress_entry_card_html() -> str:
    """首頁跟 /portal 的「SOS 求救站」區塊共用，插在聯絡人卡片後面，跟
    menu_tile_html／system_card 一樣點下去換頁，不是原地彈窗。

    原本的「施工進度」已經改版成管理部 TODO（獨立子系統 todo-system，看板式、
    TODO:user 檢視／TODO:admin 管理部編輯）。這張卡片仍然連到同一個 /progress，由
    routes/progress.py 依使用者「這次」連進來的網址組出 管理部 TODO 的登入入口，
    卡片本身不需要知道主機名稱或 port。"""
    return (
        '<a class="contact-card progress-link-card" href="/progress">'
        f'<div class="contact-icon">{card_icon_html("maintenance")}</div>'
        '<div class="contact-info"><div class="contact-name">施工進度</div></div>'
        '<div class="contact-ext">查看 →</div>'
        '</a>'
    )
