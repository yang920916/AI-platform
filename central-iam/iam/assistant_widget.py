"""工具間首頁右下角的助理浮動視窗。

只負責產生入口與 iframe 外框；對話內容仍全部由 assistant-system 提供，
中央 IAM 不讀取、轉送或保存任何問題與回答。
"""

import html

from iam.icons import card_icon_html


ASSISTANT_WIDGET_HEAD = '<link rel="stylesheet" href="/static/assistant-widget.css">'
ASSISTANT_WIDGET_SCRIPT = '<script src="/static/assistant-widget.js" defer></script>'


def assistant_widget_html(widget_url: str, *, in_maintenance: bool = False) -> str:
    """回傳首頁浮動入口；維護中時只顯示灰色入口與說明連結。"""
    icon = card_icon_html("assistant")
    if in_maintenance:
        return f"""
        <aside class="assistant-dock is-maintenance" aria-label="工具間助理">
          <a class="assistant-launcher assistant-maintenance-link" href="/maintenance/assistant">
            <span class="assistant-launcher-icon">{icon}</span>
            <span class="assistant-launcher-copy"><strong>工具間助理</strong><small>維護中，查看說明</small></span>
          </a>
        </aside>
        """

    safe_url = html.escape(widget_url, quote=True)
    return f"""
    <aside class="assistant-dock" id="assistant-dock" data-assistant-url="{safe_url}" data-state="closed" aria-label="工具間助理">
      <button class="assistant-launcher" id="assistant-launcher" type="button" aria-expanded="false" aria-controls="assistant-panel">
        <span class="assistant-launcher-icon">{icon}</span>
        <span class="assistant-launcher-copy"><strong>工具間助理</strong><small>查公司知識，回答附出處</small></span>
      </button>

      <div class="assistant-minimized" id="assistant-minimized" hidden>
        <button class="assistant-minimized-open" id="assistant-minimized-open" type="button" aria-controls="assistant-panel">
          <span class="assistant-launcher-icon">{icon}</span>
          <span><strong>工具間助理</strong><small>回到對話</small></span>
        </button>
        <button class="assistant-dock-control" id="assistant-minimized-close" type="button" aria-label="關閉工具間助理" title="關閉">×</button>
      </div>

      <section class="assistant-panel" id="assistant-panel" role="dialog" aria-modal="false" aria-label="工具間助理對話視窗" hidden tabindex="-1">
        <header class="assistant-panel-head">
          <div class="assistant-panel-brand">
            <span class="assistant-panel-mark">{icon}</span>
            <span><strong>工具間助理</strong><small>對話只有你本人看得到</small></span>
          </div>
          <div class="assistant-panel-actions">
            <button class="assistant-dock-control" id="assistant-minimize" type="button" aria-label="縮小工具間助理" title="縮小">−</button>
            <button class="assistant-dock-control" id="assistant-close" type="button" aria-label="關閉工具間助理" title="關閉">×</button>
          </div>
        </header>
        <div class="assistant-frame-shell">
          <iframe id="assistant-frame" aria-label="工具間助理對話內容" referrerpolicy="same-origin"></iframe>
          <div class="assistant-frame-loading" id="assistant-frame-loading" role="status">正在開啟工具間助理…</div>
        </div>
      </section>
    </aside>
    """
