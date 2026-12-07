// 「把這題送給管理部」的確認視窗（工具間助理 V2-S2）。
// 先顯示將送出的完整內容（提交人、問題全文、助理的查詢結果），員工可以補充說明；按「確認送出」才送，取消、按空白處、Esc 都不會送出任何東西。
// 問題由伺服器從員工自己的對話組出來。畫面只送補充說明與選填的部門 ID。
import { ApiError, api } from "./api.js";
import { h } from "./dom.js";
import { icon } from "./icons.js";

const TITLE_ID = "submit-title";

function field(label, value, extraClass = "") {
  return h("div", { class: `dlg-field ${extraClass}`.trim() }, h("div", { class: "dlg-label" }, label), h("div", { class: "dlg-value" }, value));
}

// 回傳 Promise：送成功 → {sent_at}（呼叫端把這則回答改成「已送給管理部」）；取消或關掉 → null。
export function openSubmitDialog(messageId) {
  return new Promise((resolve) => {
    const opener = document.activeElement;
    const body = h("div", { class: "dlg-body" }, h("p", { class: "dlg-note", role: "status" }, "讀取中…"));
    const foot = h("div", { class: "dlg-foot" });
    const closeButton = h("button", { class: "dlg-x", type: "button", "aria-label": "關閉", title: "關閉", onclick: () => close(null) }, icon("x", 18));
    const dialog = h("div", { class: "dlg", role: "dialog", "aria-modal": "true", "aria-labelledby": TITLE_ID, tabindex: "-1" },
      h("div", { class: "dlg-head" }, h("h2", { id: TITLE_ID }, "把這題送給管理部"), closeButton), body, foot);
    const overlay = h("div", { class: "dlg-scrim" }, dialog);
    let busy = false;
    let finished = false;

    function close(result) {
      if (finished || busy) return;
      finished = true;
      overlay.remove();
      document.removeEventListener("keydown", onKey, true);
      if (opener && typeof opener.focus === "function") opener.focus();
      resolve(result);
    }

    function onKey(event) {
      if (event.key === "Escape") {
        event.stopPropagation(); // 不要讓 Esc 同時縮小外面的浮動視窗
        close(null);
      } else if (event.key === "Tab") {
        const items = [...dialog.querySelectorAll("button, textarea, select, [href]")].filter((el) => !el.disabled);
        if (!items.length) return;
        const first = items[0];
        const last = items[items.length - 1];
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    }

    function showMessage(text, tone = "") {
      body.replaceChildren(h("p", { class: `dlg-note ${tone}`.trim(), role: tone === "bad" ? "alert" : "status" }, text));
      foot.replaceChildren(h("button", { class: "btn small", type: "button", onclick: () => close(null) }, "關閉"));
    }

    function showForm(data) {
      const preview = data.preview;
      const departments = data.departments || [];
      const department = departments.length ? h("select", { id: "submit-department" },
        h("option", { value: "" }, "不指定部門"),
        departments.map((item) => h("option", { value: item.id }, item.path))) : null;
      const note = h("textarea", {
        id: "submit-note", rows: 3, maxlength: preview.note_max, placeholder: "例如：這是客戶 A 在問的（選填）", "aria-label": "補充說明（選填）",
      });
      const counter = h("span", { class: "dlg-count" }, `0 / ${preview.note_max}`);
      note.addEventListener("input", () => { counter.textContent = `${note.value.length} / ${preview.note_max}`; });
      const message = h("p", { class: "dlg-note bad", role: "alert", hidden: true });
      const confirm = h("button", { class: "btn primary small", type: "button" }, "確認送出");
      const cancel = h("button", { class: "btn small", type: "button", onclick: () => close(null) }, "取消");
      body.replaceChildren(
        h("p", { class: "dlg-intro" }, "管理部會在「助理代送」列表收到下面這些內容。你按「確認送出」之前，什麼都不會送出。"),
        field("提交人", preview.submitter),
        field("問題", preview.question, "quote"),
        field("助理的查詢結果", preview.result),
        department ? h("div", { class: "dlg-field" },
          h("label", { class: "dlg-label", for: "submit-department" }, "這題應該問哪個部門？（選填）"), department) : null,
        h("div", { class: "dlg-field" }, h("label", { class: "dlg-label", for: "submit-note" }, "補充說明（選填）"), note, counter),
        message);
      foot.replaceChildren(cancel, confirm);
      note.focus();
      confirm.addEventListener("click", async () => {
        if (busy) return;
        busy = true;
        confirm.disabled = true;
        cancel.disabled = true;
        closeButton.disabled = true;
        confirm.textContent = "送出中…";
        message.hidden = true;
        try {
          const payload = { note: note.value };
          if (department?.value) payload.department_id = department.value;
          const result = await api("POST", `/api/messages/${encodeURIComponent(messageId)}/submission`, payload);
          busy = false;
          close({ sent_at: result.sent_at || null });
        } catch (error) {
          busy = false;
          message.textContent = error instanceof ApiError ? error.message : "送出時發生問題，這次沒有送成。請稍後再試。";
          message.hidden = false;
          confirm.disabled = false;
          cancel.disabled = false;
          closeButton.disabled = false;
          confirm.textContent = "再送一次";
        }
      });
    }

    overlay.addEventListener("mousedown", (event) => { if (event.target === overlay) close(null); });
    document.addEventListener("keydown", onKey, true);
    document.body.append(overlay);
    dialog.focus();

    api("GET", `/api/messages/${encodeURIComponent(messageId)}/submission`).then((data) => {
      if (finished) return;
      if (data.submission && data.submission.status === "sent") {
        showMessage("這一題已經送給管理部了。");
      } else if (!data.eligible) {
        showMessage("這則回答有查到公司資料，不需要送給管理部；如果覺得答得不對，請按「沒幫助」。");
      } else if (!data.ready) {
        showMessage("管理部的待辦系統還沒有設定好，暫時不能送出。請洽管理部。", "bad");
      } else {
        showForm(data);
      }
    }).catch((error) => {
      if (!finished) showMessage(error instanceof ApiError ? error.message : "現在連不上助理，請稍後再試。", "bad");
    });
  });
}
