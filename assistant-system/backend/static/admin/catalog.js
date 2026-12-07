// 管理頁的「按鈕目錄」與「送出紀錄」兩個畫面。DOM 一律用 h() 一個節點一個節點建（員工送出的問題是不可信的文字，不解析 HTML）。
import { clear, h } from "/static/widget/dom.js";
import {
  CUSTOM, autoButtonId, bindingText, buttonPreview, collectionOption, documentOption, previewView, roleGroups, roleText, sentHint, sentTiles,
  submissionView, suggestFromSystem,
} from "./format.js";

const $ = (id) => document.getElementById(id);
const PAGE = 50;

function setPressed(group, button) {
  for (const other of group.querySelectorAll("button")) other.setAttribute("aria-pressed", String(other === button));
}

// ───────────── 按鈕目錄 ─────────────

// 文件挑選器：選好知識庫之後，從文件標題挑（可篩選），不用自己填文件編號。RAG 沒有給知識庫編號、或文件清單讀不到時，退回自己輸入編號。
export function docPicker({ request, getCollection, onChange = () => {} }) {
  const scope = h("select", { "aria-label": "綁定範圍" },
    h("option", { value: "all" }, "整個知識庫"), h("option", { value: "doc" }, "只綁某一份文件"));
  const filter = h("input", { type: "text", maxlength: 100, placeholder: "輸入標題關鍵字篩選", "aria-label": "篩選文件標題", autocomplete: "off" });
  const select = h("select", { "aria-label": "文件" });
  const typed = h("input", { type: "text", maxlength: 200, spellcheck: "false", placeholder: "文件編號", "aria-label": "文件編號", hidden: true });
  const note = h("p", { class: "doc-note", role: "status" });
  const box = h("div", { class: "doc-box", hidden: true }, filter, select, typed, note);
  const el = h("div", { class: "doc-picker" }, scope, box);
  let seq = 0;
  let timer = null;

  function useTyping(message) {
    select.hidden = true;
    filter.hidden = true;
    typed.hidden = false;
    note.textContent = message;
  }

  async function load() {
    const collection = getCollection();
    const mine = ++seq;
    if (!collection || !collection.collection_id) {
      useTyping("這個知識庫沒有文件清單可以挑，請直接輸入文件編號。");
      return;
    }
    select.hidden = false;
    filter.hidden = false;
    typed.hidden = true;
    note.textContent = "讀取文件清單…";
    try {
      const data = await request("GET", `/api/admin/buttons/documents?collection_id=${encodeURIComponent(collection.collection_id)}&q=${encodeURIComponent(filter.value.trim())}`);
      if (mine !== seq) return; // 已經換了知識庫或篩選字
      clear(select);
      for (const item of data.documents) select.append(h("option", { value: item.external_ref }, documentOption(item, data.documents)));
      if (!data.documents.length) select.append(h("option", { value: "", disabled: true }, "沒有符合的文件"));
      note.textContent = data.truncated ? "只列出前 500 份，請輸入標題關鍵字縮小範圍。" : `${data.documents.length} 份文件`;
      onChange();
    } catch (error) {
      if (mine === seq) useTyping(`${error.message}（可以直接輸入文件編號）`);
    }
  }

  scope.addEventListener("change", () => {
    box.hidden = scope.value !== "doc";
    if (scope.value === "doc") load();
    onChange();
  });
  filter.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(load, 300);
  });
  select.addEventListener("change", onChange);
  typed.addEventListener("input", onChange);

  return {
    el,
    ref: () => (scope.value !== "doc" ? "" : typed.hidden ? select.value : typed.value.trim()),
    refresh: () => { if (scope.value === "doc") load(); },
    reset: () => { scope.value = "all"; box.hidden = true; },
  };
}

export function initButtons({ request, show }) {
  const els = {
    range: $("btn-range"), add: $("btn-new"), error: $("buttons-error"), message: $("buttons-message"), form: $("button-form"),
    formTitle: $("button-form-title"), cancel: $("button-cancel"), save: $("button-save"), list: $("button-list"), empty: $("button-empty"),
    orphans: $("orphans"), orphanCount: $("orphan-count"), orphanList: $("orphan-list"), tryCard: $("try-card"), urlPick: $("url-pick"), rolePick: $("role-pick"),
    urlHint: $("url-hint"), roleHint: $("role-hint"), urlChips: $("url-chips"), previewBox: $("preview-box"), previewCta: $("preview-cta"),
    previewUrl: $("preview-url"), previewWho: $("preview-who"), previewState: $("preview-state"),
  };
  // autoName／autoId：系統自動帶入的名稱與代號（員工沒動過才會被下一次挑選換掉；使用者自己改過的絕不覆蓋）
  const state = { days: 30, data: null, editing: null, autoName: "", autoId: "" };

  // ---- 右邊的即時預覽：員工會看到的按鈕、去處、誰看得到、狀態
  function paintPreview() {
    const f = els.form.elements;
    const roleInfo = (state.data?.roles || []).find((item) => item.role === f.required_role.value) || null;
    const view = buttonPreview({ name: f.name.value, url: f.url.value, role: f.required_role.value.trim(), enabled: f.enabled.checked }, roleInfo);
    els.previewCta.textContent = view.empty ? view.label : `${view.label} ↗`;
    els.previewCta.dataset.empty = String(view.empty);
    els.previewUrl.textContent = view.where;
    els.previewWho.textContent = view.who;
    els.previewState.textContent = view.state;
    els.previewBox.dataset.enabled = String(view.enabled);
  }

  // ---- 去處的晶片：每個系統一顆＋「自己輸入網址」；挑了就帶入網址。晶片只是 url-pick 這個下拉的另一種畫法，兩邊永遠同步
  function paintChips() {
    clear(els.urlChips);
    const chip = (value, text) => h("button", {
      class: "chip-btn", type: "button", "aria-pressed": String(els.urlPick.value === value), onclick: () => { els.urlPick.value = value; applySystem(); },
    }, text);
    els.urlChips.append(chip("", "自己輸入網址"), ...(state.data?.systems || []).map((item) => chip(item.id, item.name)));
  }

  // ---- 新增／修改按鈕：去處與角色用挑的，挑了就帶入網址、名稱與代號；仍然可以自己輸入
  function fillPickers(button) {
    const data = state.data || { systems: [], roles: [] };
    const fields = els.form.elements;
    clear(els.urlPick);
    els.urlPick.append(h("option", { value: "" }, "（自己輸入網址）"), ...data.systems.map((item) => h("option", { value: item.id }, item.name)));
    const sameSystem = button ? data.systems.find((item) => item.url === button.url) : null;
    els.urlPick.value = sameSystem ? sameSystem.id : "";
    paintChips();
    els.urlHint.textContent = data.directory_ok === false
      ? "中央 IAM 暫時連不上，只能挑工具間首頁；其他系統請直接輸入網址。"
      : "挑一個系統會自動帶入網址（網址裡的 {host} 會換成員工目前連線用的主機名稱）、名稱與代號；也可以改掉或自己輸入。只接受 http(s) 網址或 / 開頭的路徑。";

    clear(els.rolePick);
    els.rolePick.append(h("option", { value: "" }, "所有人（不限制）"));
    for (const group of roleGroups(data.roles)) {
      els.rolePick.append(h("optgroup", { label: group.system }, group.items.map((item) => h("option", { value: item.value }, item.text))));
    }
    els.rolePick.append(h("option", { value: CUSTOM }, "其他角色（自己輸入）"));
    const current = button ? button.required_role : "";
    const known = current === "" || data.roles.some((item) => item.role === current);
    els.rolePick.value = known ? current : CUSTOM;
    fields.required_role.value = current;
    fields.required_role.hidden = els.rolePick.value !== CUSTOM;
    els.rolePick.hidden = false;
    els.roleHint.textContent = data.roles.length
      ? "沒有這個角色的員工不會看到這顆按鈕（不帶員工去沒有權限的地方）。"
      : "中央 IAM 暫時連不上，角色請直接輸入（例如 request:user；留空＝所有人）。";
    if (!data.roles.length) {
      els.rolePick.hidden = true;
      fields.required_role.hidden = false;
    }
  }

  // 挑了系統：帶入網址；名稱與代號只有在「還是空的、或還是上一次自動帶入的」才換掉，使用者自己打的一律不動
  function applySystem() {
    paintChips();
    const system = (state.data?.systems || []).find((item) => item.id === els.urlPick.value);
    if (system) {
      const fields = els.form.elements;
      const suggestion = suggestFromSystem(system);
      fields.url.value = suggestion.url;
      if (!fields.name.value.trim() || fields.name.value === state.autoName) {
        fields.name.value = suggestion.name;
        state.autoName = suggestion.name;
      }
      if (!fields.id.readOnly && suggestion.id && (!fields.id.value.trim() || fields.id.value === state.autoId)) {
        fields.id.value = suggestion.id;
        state.autoId = suggestion.id;
      }
    }
    paintPreview();
  }
  els.urlPick.addEventListener("change", applySystem);
  els.rolePick.addEventListener("change", () => {
    const input = els.form.elements.required_role;
    if (els.rolePick.value === CUSTOM) {
      input.hidden = false;
      input.focus();
    } else {
      input.hidden = true;
      input.value = els.rolePick.value;
    }
    paintPreview();
  });
  // 打字、勾選時預覽跟著變（挑選的動作上面已經直接呼叫 paintPreview）
  for (const type of ["input", "change"]) els.form.addEventListener(type, paintPreview);

  function openForm(button) {
    state.editing = button ? button.id : null;
    els.formTitle.textContent = button ? `修改「${button.name}」` : "新增按鈕";
    const fields = els.form.elements;
    const existing = (state.data?.buttons || []).map((item) => item.id);
    fields.id.value = button ? button.id : autoButtonId(existing);
    fields.id.readOnly = Boolean(button);
    state.autoId = button ? "" : fields.id.value;
    state.autoName = "";
    fields.name.value = button ? button.name : "";
    fields.url.value = button ? button.url : "";
    fields.enabled.checked = button ? button.enabled : true;
    fillPickers(button);
    paintPreview();
    els.form.hidden = false;
    (button ? fields.name : els.urlPick).focus();
    els.form.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function closeForm() {
    els.form.hidden = true;
    state.editing = null;
  }

  async function save(button, values) {
    try {
      await request("PUT", `/api/admin/buttons/${encodeURIComponent(button)}`, values);
      show(els.message, "已儲存。", "ok");
      await load();
      return true;
    } catch (error) {
      show(els.message, error.message, "bad");
      return false;
    }
  }

  els.add.addEventListener("click", () => openForm(null));
  els.cancel.addEventListener("click", closeForm);
  els.form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const f = els.form.elements;
    const id = f.id.value.trim().toLowerCase();
    els.save.disabled = true;
    try {
      if (await save(id, { name: f.name.value, url: f.url.value, required_role: f.required_role.value, enabled: f.enabled.checked })) closeForm();
    } finally {
      els.save.disabled = false;
    }
  });
  els.range.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-days]");
    if (!button) return;
    state.days = Number(button.dataset.days);
    setPressed(els.range, button);
    load();
  });

  // ---- 綁定：知識庫挑看得懂的名稱、文件挑標題
  function bindingForm(button, collections) {
    const select = h("select", { "aria-label": "要綁定的知識庫" }, collections.map((c, index) => h("option", { value: String(index) }, collectionOption(c))));
    const typed = h("input", { type: "text", placeholder: "知識庫名稱", maxlength: 200, "aria-label": "知識庫名稱" });
    const picker = docPicker({ request, getCollection: () => collections[Number(select.value)] });
    const typedRef = h("input", { type: "text", placeholder: "文件編號（選填，留空＝整個知識庫）", maxlength: 200, spellcheck: "false", "aria-label": "文件編號（選填）" });
    const submit = h("button", { class: "btn small", type: "submit" }, "加入綁定");
    // 讀不到知識庫清單（RAG 暫時連不上）：退回自己輸入知識庫名稱與文件編號
    const form = h("form", { class: "bind-form", autocomplete: "off" }, collections.length ? [select, picker.el] : [typed, typedRef], submit);
    select.addEventListener("change", () => picker.refresh());
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const chosen = collections.length ? collections[Number(select.value)] : { system: "", collection_key: typed.value };
      const ref = collections.length ? picker.ref() : typedRef.value;
      submit.disabled = true;
      try {
        const result = await request("POST", `/api/admin/buttons/${encodeURIComponent(button.id)}/bindings`, {
          system: chosen.system || "", collection_key: chosen.collection_key, external_ref: ref,
        });
        show(els.message, result.created ? "已綁定。" : "這個綁定本來就有了。", result.created ? "ok" : "");
        await load();
      } catch (error) {
        show(els.message, error.message, "bad");
      } finally {
        submit.disabled = false;
      }
    });
    return form;
  }

  async function removeBinding(binding) {
    try {
      await request("DELETE", `/api/admin/bindings/${binding.id}`);
      show(els.message, "已移除綁定。", "ok");
      await load();
    } catch (error) {
      show(els.message, error.message, "bad");
    }
  }

  function card(button, collections) {
    const toggle = h("button", { class: "btn small", type: "button", onclick: () => save(button.id, {
      name: button.name, url: button.url, required_role: button.required_role, enabled: !button.enabled }) }, button.enabled ? "停用" : "啟用");
    const remove = h("button", { class: "btn small danger", type: "button", onclick: async () => {
      if (!confirm(`刪除按鈕「${button.name}」？它的綁定會留著（回答不會顯示），用同一個代號重建就會恢復。`)) return;
      try {
        await request("DELETE", `/api/admin/buttons/${encodeURIComponent(button.id)}`);
        show(els.message, "已刪除。", "ok");
        await load();
      } catch (error) {
        show(els.message, error.message, "bad");
      }
    } }, "刪除");
    const roleLabel = (state.data.roles || []).find((item) => item.role === button.required_role);
    return h("article", { class: "btn-card", "data-enabled": String(button.enabled) },
      h("header", { class: "btn-card-head" },
        h("div", { class: "btn-card-title" },
          h("strong", {}, button.name),
          h("span", { class: `chip ${button.enabled ? "ok" : "manual"}` }, button.enabled ? "啟用中" : "已停用"),
          h("span", { class: "chip manual", title: "誰看得到" }, roleText(button.required_role, roleLabel))),
        h("div", { class: "btn-card-tools" }, h("button", { class: "btn small", type: "button", onclick: () => openForm(button) }, "修改"), toggle, remove)),
      h("p", { class: "btn-url" }, h("code", {}, button.url)),
      h("p", { class: "btn-meta" }, `代號 ${button.id}　·　最近 ${state.data.days} 天被點 ${button.clicks} 次`),
      h("p", { class: "btn-sub" }, "綁定的知識庫或文件"),
      h("ul", { class: "bindings" }, button.bindings.length
        ? button.bindings.map((binding) => h("li", {}, h("span", {}, bindingText(binding, collections)),
          h("button", { class: "x", type: "button", "aria-label": `移除綁定：${bindingText(binding, collections)}`, title: "移除綁定", onclick: () => removeBinding(binding) }, "×")))
        : h("li", { class: "none" }, "還沒有綁定到任何知識庫，所以不會出現在任何回答下面。")),
      h("div", { class: "bind-add" }, h("p", { class: "btn-sub" }, "再綁一個"), bindingForm(button, collections)));
  }

  // ---- 試試看：選知識庫（可再選文件）與員工的角色，馬上看會出現哪些按鈕；規則跟回答時完全一樣（伺服器算）
  const tryState = { built: false, run: 0, timer: null };
  const tryEls = {};

  function buildTry() {
    tryEls.collection = h("select", { "aria-label": "知識庫" });
    tryEls.picker = docPicker({ request, getCollection: () => (state.data.collections || [])[Number(tryEls.collection.value)], onChange: () => scheduleTry() });
    tryEls.roleBox = h("div", { class: "try-roles-body" });
    tryEls.roleSummary = h("summary", {}, "員工的角色（沒選＝沒有任何角色）");
    tryEls.roles = h("details", { class: "try-roles" }, tryEls.roleSummary, tryEls.roleBox);
    tryEls.typedRoles = h("input", { type: "text", maxlength: 600, spellcheck: "false", placeholder: "員工的角色，用空白分隔（選填，例如 request:user）", "aria-label": "員工的角色", hidden: true });
    tryEls.result = h("div", { class: "try-result", "aria-live": "polite" });
    tryEls.collection.addEventListener("change", () => { tryEls.picker.refresh(); scheduleTry(); });
    tryEls.typedRoles.addEventListener("input", scheduleTry);
    els.tryCard.append(
      h("div", { class: "card-head" }, h("h3", {}, "試試看"), h("span", { class: "chip manual" }, "只是預覽，不會改設定")),
      h("p", { class: "hint" }, "員工問到下面這個知識庫（或文件）時，會在答案下面看到哪些按鈕？沒出現的會說明原因。"),
      h("div", { class: "try-controls" }, tryEls.collection, tryEls.picker.el),
      tryEls.roles, tryEls.typedRoles, tryEls.result);
    tryState.built = true;
  }

  function selectedRoles() {
    if (!tryEls.typedRoles.hidden) return tryEls.typedRoles.value.split(/\s+/).filter(Boolean).slice(0, 60);
    return [...tryEls.roleBox.querySelectorAll("input[type=checkbox]:checked")].map((box) => box.value);
  }

  function scheduleTry() {
    clearTimeout(tryState.timer);
    tryState.timer = setTimeout(runTry, 150);
  }

  async function runTry() {
    const collection = (state.data.collections || [])[Number(tryEls.collection.value)];
    const roles = selectedRoles();
    tryEls.roleSummary.textContent = roles.length ? `員工的角色（已選 ${roles.length} 個）` : "員工的角色（沒選＝沒有任何角色）";
    if (!collection) {
      clear(tryEls.result);
      tryEls.result.append(h("p", { class: "none" }, "先在上面選一個知識庫。"));
      return;
    }
    const mine = ++tryState.run;
    try {
      const data = await request("POST", "/api/admin/buttons/preview", {
        system: collection.system || "", collection_key: collection.collection_key, external_ref: tryEls.picker.ref(), roles,
      });
      if (mine !== tryState.run) return;
      clear(tryEls.result);
      const view = previewView(data.results, data.limit);
      tryEls.result.append(h("p", { class: "try-summary", "data-tone": view.tone }, view.summary),
        h("ul", { class: "try-list" }, view.rows.map((row) => h("li", { class: "try-row", "data-tone": row.tone },
          h("span", { class: `chip ${row.tone}` }, row.chip), h("strong", {}, row.name), row.detail ? h("span", { class: "try-detail" }, row.detail) : null))));
    } catch (error) {
      if (mine === tryState.run) {
        clear(tryEls.result);
        tryEls.result.append(h("p", { class: "none" }, error.message));
      }
    }
  }

  function paintTry() {
    const data = state.data;
    const collections = data.collections || [];
    els.tryCard.hidden = data.buttons.length === 0;
    if (els.tryCard.hidden) return;
    if (!tryState.built) buildTry();
    const keep = tryEls.collection.value;
    clear(tryEls.collection);
    if (collections.length) {
      collections.forEach((item, index) => tryEls.collection.append(h("option", { value: String(index) }, collectionOption(item))));
      tryEls.collection.value = keep !== "" && Number(keep) < collections.length ? keep : "0"; // 一開始還沒有選過（空字串）就選第一個
      tryEls.collection.hidden = false;
    } else {
      tryEls.collection.hidden = true;
    }
    const chosen = new Set(selectedRoles());
    clear(tryEls.roleBox);
    const groups = roleGroups(data.roles || []);
    tryEls.roles.hidden = groups.length === 0;
    tryEls.typedRoles.hidden = groups.length > 0;
    for (const group of groups) {
      tryEls.roleBox.append(h("fieldset", { class: "try-role-group" }, h("legend", {}, group.system),
        group.items.map((item) => h("label", { class: "inline" },
          h("input", { type: "checkbox", value: item.value, checked: chosen.has(item.value), onchange: scheduleTry }), ` ${item.text}`))));
    }
    runTry();
  }

  function paint() {
    const { buttons, orphan_bindings: orphans, collections } = state.data;
    clear(els.list);
    els.empty.hidden = buttons.length > 0;
    for (const button of buttons) els.list.append(card(button, collections || []));
    els.orphans.hidden = orphans.length === 0;
    els.orphanCount.textContent = `${orphans.length} 筆`;
    clear(els.orphanList);
    for (const binding of orphans) {
      const where = bindingText(binding, collections || []);
      els.orphanList.append(h("li", { class: "orphan-item" },
        h("div", { class: "orphan-item-head" },
          h("span", { class: "orphan-status" }, h("span", { class: "orphan-dot", "aria-hidden": "true" }), "暫時不顯示"),
          h("button", { class: "btn small danger orphan-remove", type: "button", onclick: () => {
            if (!confirm(`刪除「${where}」這筆綁定？刪除後，即使用代號「${binding.button_id}」重建按鈕也不會自動恢復。`)) return;
            removeBinding(binding);
          } }, "刪除綁定")),
        h("dl", { class: "orphan-fields" },
          h("div", {}, h("dt", {}, "缺少的按鈕代號"), h("dd", {}, h("code", {}, binding.button_id), h("span", { class: "orphan-missing" }, "目錄中找不到"))),
          h("div", {}, h("dt", {}, "原本綁定位置"), h("dd", { class: "orphan-binding" }, where))),
        h("p", { class: "orphan-recovery" }, `重新建立代號「${binding.button_id}」的按鈕後，這筆綁定會自動恢復。`)));
    }
    paintTry();
  }

  async function load() {
    try {
      state.data = await request("GET", `/api/admin/buttons?days=${state.days}`);
      show(els.error, "");
      paint();
    } catch (error) {
      show(els.error, error.message, "bad");
    }
  }

  return { load };
}

// ───────────── 送出紀錄 ─────────────

export function initSent({ request, show }) {
  const table = $("sent-table");
  const headings = Array.from(table.tHead.rows[0].cells, (cell) => cell.textContent);
  const els = {
    status: $("sent-status"), range: $("sent-range"), error: $("sent-error"), tiles: $("sent-tiles"), body: table.tBodies[0],
    empty: $("sent-empty"), more: $("sent-more"), hint: $("sent-hint"),
  };
  const state = { status: "", days: 30, items: [], data: null };

  function row(item) {
    const view = submissionView(item, { hostname: location.hostname, port: state.data.todo_public_port, protocol: location.protocol });
    const values = [
      view.time,
      view.who,
      view.department,
      [h("div", { class: "sent-q" }, view.question), view.note ? h("div", { class: "sent-note" }, h("strong", {}, "補充："), view.note) : null],
      [h("span", { class: `chip ${view.tone}` }, view.status), view.error ? h("div", { class: "sent-err" }, view.error) : null],
      view.href ? h("a", { class: "link", href: view.href, target: "_blank", rel: "noopener" }, view.card) : view.card || "—",
    ];
    return h("tr", { role: "row" }, values.map((value, index) =>
      h("td", { role: "cell" }, h("span", { class: "sent-field-label", "aria-hidden": "true" }, headings[index]), h("div", {}, value))));
  }

  function paint() {
    clear(els.tiles);
    for (const tile of sentTiles(state.data)) {
      els.tiles.append(h("article", { class: "tile" }, h("div", { class: "tile-label" }, tile.label), h("div", { class: "tile-value" }, tile.value), h("div", { class: "tile-hint" }, tile.hint)));
    }
    clear(els.body);
    for (const item of state.items) els.body.append(row(item));
    els.empty.hidden = state.items.length > 0;
    els.more.hidden = state.items.length >= state.data.total;
    els.hint.textContent = sentHint(state.data, state.items.length);
  }

  async function load(append = false) {
    const offset = append ? state.items.length : 0;
    const query = new URLSearchParams({ days: String(state.days), limit: String(PAGE), offset: String(offset) });
    if (state.status) query.set("status", state.status);
    try {
      const data = await request("GET", `/api/admin/submissions?${query}`);
      state.data = data;
      state.items = append ? [...state.items, ...data.items] : data.items;
      show(els.error, "");
      paint();
    } catch (error) {
      show(els.error, error.message, "bad");
    }
  }

  els.status.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-status]");
    if (!button) return;
    state.status = button.dataset.status;
    setPressed(els.status, button);
    load();
  });
  els.range.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-days]");
    if (!button) return;
    state.days = Number(button.dataset.days);
    setPressed(els.range, button);
    load();
  });
  els.more.addEventListener("click", () => load(true));

  return { load };
}

