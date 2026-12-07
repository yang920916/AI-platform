import { api } from "./api.js";
import { copyText } from "./clipboard.js";
import { clear, h, toast } from "./dom.js";
import { closeDialog, showDialog } from "./dialogs.js";
import { PROVIDER_NAMES } from "./format.js";

const SAFE_PATH = /^[A-Za-z0-9_.\/~-]+$/;

function shellQuote(value) {
  return SAFE_PATH.test(value) ? value : `'${value.replace(/'/g, `'\\''`)}'`;
}

// 依連結碼、供應商與（選填的）登入資料夾，組出要貼到終端機的指令。
export function buildCommands({ provider, token, folder, origin }) {
  const dir = folder.trim();
  const unix = [
    `curl -fsSO ${origin}/agent/token_tracker_agent.py`,
    `TOKEN_TRACKER_TOKEN='${token}' python3 token_tracker_agent.py --server ${origin} --provider ${provider}${dir ? ` --dir ${shellQuote(dir)}` : ""}`,
  ];
  const windows = [
    `curl.exe -fsSO ${origin}/agent/token_tracker_agent.py`,
    `$env:TOKEN_TRACKER_TOKEN='${token}'; python token_tracker_agent.py --server ${origin} --provider ${provider}${dir ? ` --dir "${dir.replace(/"/g, "")}"` : ""}`,
  ];
  return { unix: unix.join("\n"), windows: windows.join("\n") };
}

function copyBlock(text) {
  const pre = h("pre", { class: "code" }, text);
  const button = h("button", {
    class: "btn small", type: "button",
    onclick: async () => {
      const result = await copyText(text, pre);
      toast(result === "copied" ? "已複製" : "無法自動複製，已幫你選取指令，請按 ⌘C（Windows 按 Ctrl+C）複製");
    },
  }, "複製");
  return h("div", { class: "cmd" }, pre, button);
}

// 補充說明一律收進「了解更多」：預設只看到必要的東西。
function details(summary, ...children) {
  return h("details", { class: "more-info" }, h("summary", {}, summary), h("div", { class: "more-body" }, ...children));
}

// 第二步：三個動作——（必要時）選資料夾、複製指令、等第一次回報。
//
// 已經連結過同一種帳號時，回報程式預設會讀「預設資料夾」，那通常就是已經連結過的帳號，會被擋下來
// （使用者實際踩過很多次）。所以這種情況一定要先確認登入資料夾，沒填之前不產生指令，
// 讓「忘了帶 --dir」變成不可能。
export function showInstructions(ctx, account, token) {
  const provider = account.provider;
  const origin = location.origin;
  const others = (ctx.lastAccounts || []).filter((item) => item.provider === provider && item.id !== account.id);
  const needsFolder = account.status === "pending" && others.length > 0;
  const defaultDir = provider === "codex" ? "~/.codex" : "~/.claude";
  let platform = navigator.platform && /win/i.test(navigator.platform) ? "windows" : "unix";
  let useDefault = false;
  const folderInput = h("input", {
    type: "text", maxlength: 200, "aria-label": "登入資料夾",
    placeholder: provider === "codex" ? "例如 ~/.codex-work" : "例如 ~/.claude-work",
  });
  const defaultBox = h("input", { type: "checkbox", id: "use-default-dir" });
  const commandBox = h("div");
  const status = h("div", { class: "waiting" }, h("span", { class: "dot", "aria-hidden": "true" }), "等待第一次回報…");
  const platforms = h("div", { class: "seg small", role: "group", "aria-label": "作業系統" });
  let timer = null;

  const ready = () => !needsFolder || folderInput.value.trim() !== "" || useDefault;

  const render = () => {
    clear(commandBox);
    if (ready()) {
      commandBox.append(copyBlock(buildCommands({ provider, token, folder: folderInput.value, origin })[platform]));
    } else {
      commandBox.append(h("p", { class: "hint", role: "status" }, "先填上面的資料夾，指令才會出現。"));
    }
    clear(platforms);
    for (const [key, label] of [["unix", "macOS／Linux"], ["windows", "Windows"]]) {
      platforms.append(h("button", { type: "button", "aria-pressed": String(platform === key), onclick: () => { platform = key; render(); } }, label));
    }
  };
  folderInput.addEventListener("input", render);
  defaultBox.addEventListener("change", () => { useDefault = defaultBox.checked; if (useDefault) folderInput.value = ""; render(); });
  render();

  const stop = () => { clearInterval(timer); };
  const finish = () => { stop(); closeDialog(); ctx.reload(); };
  const poll = async () => {
    try {
      const body = await api("GET", "/api/accounts");
      const card = body.accounts.find((item) => item.id === account.id);
      if (card && card.status !== "pending") {
        stop();
        clear(status);
        if (card.status === "live") {
          status.className = "waiting done";
          status.append("✓ 已收到第一次回報，連結完成");
        } else {
          status.append(`已收到回報，但目前無法取得額度：${card.message}`);
        }
        ctx.reload();
      }
    } catch (_error) { /* 下一輪再試 */ }
  };
  timer = setInterval(poll, 4000);
  document.getElementById("dialog").addEventListener("close", stop, { once: true });

  const stepFolder = needsFolder
    ? h("li", {},
        h("div", { class: "step-title" }, "選這個帳號的登入資料夾"),
        h("p", { class: "hint" }, `你已經連結過 ${others.map((item) => item.display_name).join("、")}，這個要用另一個帳號的資料夾。`),
        h("div", { class: "field" }, folderInput),
        h("label", { class: "switch", for: "use-default-dir" }, defaultBox, `就是預設資料夾（${defaultDir}）`),
        details("不知道有哪些資料夾？",
          h("p", {}, "在終端機執行這行，它只在本機列出每個資料夾的帳號識別碼（識別碼相同＝同一個帳號），不連網："),
          copyBlock(`curl -fsSO ${origin}/agent/token_tracker_agent.py && python3 token_tracker_agent.py --list`)))
    : null;
  const stepCommand = h("li", {},
    h("div", { class: "step-title" }, "複製指令，貼到終端機執行"),
    h("div", { class: "step-tools" }, platforms),
    commandBox,
    h("p", { class: "hint" }, `要在「已經登入 ${PROVIDER_NAMES[provider]}」的那台電腦上執行。連結碼只會顯示這一次，之後可在卡片「更多」重新取得。`));
  const stepWait = h("li", {}, h("div", { class: "step-title" }, "等第一次回報"), status);

  const learnMore = details("了解更多",
    h("ul", {},
      h("li", {}, "回報程式只讀你電腦上已有的登入狀態來查額度，只把兩個額度的百分比、重設時間、方案與遮罩後的信箱送出；不會送出你的登入資料，也不讀對話內容。"),
      h("li", {}, "終端機要保持開著，它會定時回報，並在你按「立即更新」時馬上回報。需要 Python 3.9 以上（macOS 內建就有）。"),
      h("li", {}, "想先看它會送出什麼：在指令最後加上 --print-payload（只印出、不送出）。")),
    needsFolder ? null : h("div", { class: "field" },
      h("label", {}, "這個帳號不是用預設資料夾登入嗎？"),
      h("p", { class: "hint" }, `如果你用 ${provider === "codex" ? "CODEX_HOME" : "CLAUDE_CONFIG_DIR"} 分開多個帳號，填那個資料夾，指令會自動更新（預設 ${defaultDir}）。`),
      folderInput));

  showDialog(
    h("h2", {}, `連結 ${PROVIDER_NAMES[provider]}：${account.display_name}`),
    h("ol", { class: "steps" }, needsFolder ? [stepFolder, stepCommand, stepWait] : [stepCommand, stepWait]),
    learnMore,
    h("div", { class: "dialog-actions" }, h("button", { class: "btn primary", type: "button", onclick: finish }, "完成")),
  );
}

// 第一步：選擇供應商與顯示名稱，建立連結。
export function openLinkDialog(ctx) {
  let provider = "codex";
  let nameTouched = false;
  const nameInput = h("input", { type: "text", maxlength: 40, value: "Codex 個人", "aria-label": "顯示名稱" });
  nameInput.addEventListener("input", () => { nameTouched = true; });
  const seg = h("div", { class: "seg", role: "group", "aria-label": "供應商" });
  const error = h("p", { class: "sev crit", role: "alert" });
  const renderSeg = () => {
    clear(seg);
    for (const key of ["codex", "claude"]) {
      seg.append(h("button", {
        type: "button", "aria-pressed": String(provider === key),
        onclick: () => {
          provider = key;
          if (!nameTouched) nameInput.value = `${PROVIDER_NAMES[key]} 個人`;
          renderSeg();
        },
      }, PROVIDER_NAMES[key]));
    }
  };
  renderSeg();
  const submit = async (event) => {
    event.preventDefault();
    error.textContent = "";
    try {
      const body = await api("POST", "/api/accounts", { provider, display_name: nameInput.value });
      showInstructions(ctx, body.account, body.link_token);
      ctx.reload();
    } catch (err) {
      error.textContent = err.message;
    }
  };
  showDialog(
    h("h2", {}, "連結一個帳號"),
    h("form", { class: "dialog-body-form", onsubmit: submit },
      h("div", { class: "field" }, h("span", { class: "label" }, "供應商"), seg),
      h("div", { class: "field" }, h("label", {}, "顯示名稱"), nameInput, h("span", { class: "hint" }, "自己看得懂就好，例如「Codex 公司席位」。")),
      details("本系統會看到什麼？", h("p", {}, "只讀取兩個額度（5 小時、每週）。管理者看得到你的額度數字；看不到你與 AI 的對話，也拿不到你的登入資料。")),
      error,
      h("div", { class: "dialog-actions" },
        h("button", { class: "btn", type: "button", onclick: closeDialog }, "取消"),
        h("button", { class: "btn primary", type: "submit" }, "建立連結"))),
  );
  nameInput.focus();
  nameInput.select();
}
