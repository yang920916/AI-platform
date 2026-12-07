(function () {
  "use strict";

  // ---- 已耗時計時器：讀 .run-elapsed[data-started-at][data-active] 屬性更新文字，
  // 從舊版 user_portal.py 的 Gradio JS 原封不動搬過來。----
  function updateElapsed() {
    document.querySelectorAll(".run-elapsed[data-started-at]").forEach(function (node) {
      var raw = node.dataset.startedAt;
      if (!raw) {
        node.textContent = "尚未開始";
        return;
      }
      if (node.dataset.active !== "1") return;
      var started = new Date(raw.replace(" ", "T"));
      if (Number.isNaN(started.getTime())) return;
      var seconds = Math.max(0, Math.floor((Date.now() - started.getTime()) / 1000));
      var hours = Math.floor(seconds / 3600);
      var minutes = Math.floor((seconds % 3600) / 60);
      var secs = seconds % 60;
      node.textContent = hours > 0
        ? hours + " 小時 " + minutes + " 分 " + String(secs).padStart(2, "0") + " 秒"
        : minutes + " 分 " + String(secs).padStart(2, "0") + " 秒";
    });
  }
  updateElapsed();
  setInterval(updateElapsed, 1000);

  function escapeHtml(value) {
    var div = document.createElement("div");
    div.textContent = value == null ? "" : String(value);
    return div.innerHTML;
  }

  function estimatedAnalysisTime(durationSeconds) {
    var durationMinutes = Math.max(0, Number(durationSeconds) || 0) / 60;
    if (!durationMinutes) return "約 10～20 分鐘";
    function roundUpFive(value) {
      return Math.max(5, Math.ceil(value / 5) * 5);
    }
    var lower = Math.max(10, roundUpFive(durationMinutes * 0.5));
    var upper = Math.max(20, roundUpFive(durationMinutes));
    return "約 " + lower + "～" + upper + " 分鐘";
  }

  // 瀏覽器讀取 audio metadata 有時會因檔案較大、編碼格式或裝置效能而延遲。
  // 選檔後先依檔案大小與常見位元率立即估算，metadata 到達後再換成精確長度。
  function estimatedDurationFromFileSize(file) {
    var name = String(file && file.name || "").toLowerCase();
    var type = String(file && file.type || "").toLowerCase();
    var bitsPerSecond = 128000;
    if (/\.wav$/.test(name) || type.indexOf("wav") >= 0) bitsPerSecond = 705600;
    else if (/\.flac$/.test(name) || type.indexOf("flac") >= 0) bitsPerSecond = 700000;
    else if (/\.(m4a|aac|mp4)$/.test(name) || /aac|mp4/.test(type)) bitsPerSecond = 96000;
    else if (/\.(ogg|opus|webm)$/.test(name) || /ogg|opus|webm/.test(type)) bitsPerSecond = 64000;
    return Math.max(60, (Number(file && file.size) || 0) * 8 / bitsPerSecond);
  }

  function analysisStepIndex(stage) {
    var value = String(stage || "");
    if (value.indexOf("0/8") === 0 || value === "排隊中") return 0;
    if (value.indexOf("1/8") === 0) return 0;
    if (value.indexOf("2/8") === 0 || value.indexOf("3/8") === 0 || value.indexOf("2-3/8") === 0) return 1;
    if (value.indexOf("4/8") === 0 || value.indexOf("5/8") === 0) return 2;
    if (value.indexOf("6/8") === 0 || value.indexOf("7/8") === 0) return 3;
    if (value.indexOf("8/8") === 0) return 4;
    return -1;
  }

  function analysisVisualIndex(stage) {
    var value = String(stage || "");
    if (!value || value.indexOf("0/8") === 0 || value === "排隊中") return 0;
    if (value.indexOf("1/8") === 0) return 1;
    if (value.indexOf("2/8") === 0 || value.indexOf("3/8") === 0 || value.indexOf("2-3/8") === 0) return 2;
    if (value.indexOf("4/8") === 0 || value.indexOf("5/8") === 0) return 3;
    if (value.indexOf("6/8") === 0 || value.indexOf("7/8") === 0 || value.indexOf("8/8") === 0) return 4;
    return 0;
  }

  var analysisVisualLabels = [
    "準備音檔與排隊",
    "語音轉成逐字稿",
    "整理逐字稿內容",
    "分析議題與行動重點",
    "產出會議紀錄與文件"
  ];

  var guideIcons = {
    check: '<svg class="ui-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>',
    headphones: '<svg class="ui-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 18v-6a9 9 0 0 1 18 0v6"/><path d="M21 19a2 2 0 0 1-2 2h-1a2 2 0 0 1-2-2v-3a2 2 0 0 1 2-2h3zM3 19a2 2 0 0 0 2 2h1a2 2 0 0 0 2-2v-3a2 2 0 0 0-2-2H3z"/></svg>',
    sparkles: '<svg class="ui-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/><path d="M19 4v4M21 6h-4"/></svg>',
    layers: '<svg class="ui-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 2 10 5-10 5-10-5z"/><path d="m2 17 10 5 10-5"/><path d="m2 12 10 5 10-5"/></svg>',
    "file-text": '<svg class="ui-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>'
  };

  function updateAnalysisGuide(active, stage, durationSeconds, estimateSource, statusMessage) {
    var guide = document.getElementById("analysis-guide");
    var layout = document.getElementById("meeting-upload-layout");
    if (!guide || !layout) return;
    guide.hidden = !active;
    layout.classList.toggle("is-active", !!active);
    if (!active) return;
    var estimate = document.getElementById("analysis-estimate-text");
    if (estimate) estimate.textContent = estimatedAnalysisTime(durationSeconds);
    var estimateSourceNode = document.getElementById("analysis-estimate-source");
    if (estimateSourceNode && estimateSource) estimateSourceNode.textContent = estimateSource;
    var guideStatus = document.getElementById("analysis-guide-status-message");
    if (guideStatus && statusMessage) guideStatus.textContent = statusMessage;
    var currentStep = analysisStepIndex(stage);
    var visualStep = analysisVisualIndex(stage);
    var visualLabel = document.getElementById("analysis-stage-visual-label");
    if (visualLabel) visualLabel.textContent = analysisVisualLabels[visualStep] || analysisVisualLabels[0];
    guide.querySelectorAll("[data-analysis-visual]").forEach(function (node) {
      node.classList.toggle("is-visible", Number(node.dataset.analysisVisual) === visualStep);
    });
    guide.querySelectorAll("[data-analysis-step]").forEach(function (node) {
      var index = Number(node.dataset.analysisStep);
      var isCurrent = index === currentStep;
      var isDone = currentStep > index;
      node.classList.toggle("is-current", isCurrent);
      node.classList.toggle("is-done", isDone);
      var icon = node.querySelector(".analysis-guide-icon");
      var stateNode = node.querySelector(".analysis-guide-state");
      if (icon) {
        if (isDone) {
          icon.innerHTML = guideIcons.check;
        } else if (isCurrent) {
          var key = icon.dataset.iconKey;
          icon.innerHTML = guideIcons[key] || String(index + 1);
        } else {
          icon.textContent = String(index + 1);
        }
      }
      if (stateNode) stateNode.textContent = isDone ? "已完成" : (isCurrent ? "進行中" : "等待中");
    });
  }

  // 選檔時除了列出名稱，也讀取媒體中繼資料。這時只更新表單內的小型估時，
  // 不展開右側流程卡，避免使用者尚未送出工作、版面就突然切成雙欄而閃動。
  // 伺服器收到檔案後仍會再用 ffprobe 校正正式長度。
  var uploadForm = document.getElementById("meeting-upload-form");
  var audioInput = document.getElementById("audio");
  var durationInput = document.getElementById("client-audio-duration-seconds");
  var uploadEstimatePreview = document.getElementById("audio-estimate-preview");
  var uploadEstimateText = document.getElementById("audio-estimate-preview-text");
  var uploadEstimateSource = document.getElementById("audio-estimate-preview-source");
  var selectedAudioDuration = 0;
  var audioSelectionVersion = 0;

  // 列出選好的檔案，方便確認沒有選錯；選錯的可以單獨取消，不用整批重選。
  function renderSelectedFiles(input, list) {
    list.innerHTML = "";
    Array.from(input.files || []).forEach(function (file, index) {
      var item = document.createElement("li");
      item.className = "selected-file";
      var name = document.createElement("span");
      name.textContent = (index + 1) + ". " + file.name;
      var removeButton = document.createElement("button");
      removeButton.type = "button";
      removeButton.className = "button secondary selected-file-remove";
      removeButton.textContent = "取消";
      removeButton.setAttribute("aria-label", "取消選擇 " + file.name);
      removeButton.addEventListener("click", function () {
        removeSelectedFile(input, list, index);
      });
      item.appendChild(name);
      item.appendChild(removeButton);
      list.appendChild(item);
    });
  }

  // 檔案欄位的 files 不能直接刪其中一個，要用 DataTransfer 組一份新的放回去。
  // 改 files 不一定會觸發 change，這裡自己送，清單和預估時間才會跟著更新。
  function removeSelectedFile(input, list, index) {
    var remaining = new DataTransfer();
    Array.from(input.files).forEach(function (file, fileIndex) {
      if (fileIndex !== index) remaining.items.add(file);
    });
    input.files = remaining.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
    // 按下的按鈕已經被移除，焦點留在下一個按鈕，鍵盤操作才能接著取消。
    var buttons = list.querySelectorAll(".selected-file-remove");
    (buttons[index] || buttons[buttons.length - 1] || input).focus();
  }

  if (uploadForm && audioInput) {
    audioInput.addEventListener("change", function () {
      var files = Array.from(audioInput.files || []);
      var list = document.getElementById("audio-file-list");
      var selectionVersion = ++audioSelectionVersion;
      var durationByFile = files.map(estimatedDurationFromFileSize);
      var metadataLoaded = files.map(function () { return false; });
      function syncDurationEstimate() {
        if (selectionVersion !== audioSelectionVersion) return;
        selectedAudioDuration = durationByFile.reduce(function (sum, value) { return sum + value; }, 0);
        if (durationInput) durationInput.value = String(selectedAudioDuration);
        var allMetadataLoaded = metadataLoaded.length > 0 && metadataLoaded.every(Boolean);
        if (uploadEstimatePreview) uploadEstimatePreview.hidden = files.length === 0;
        if (uploadEstimateText) uploadEstimateText.textContent = estimatedAnalysisTime(selectedAudioDuration);
        if (uploadEstimateSource) {
          uploadEstimateSource.textContent = allMetadataLoaded
            ? "已讀取音檔長度"
            : "依檔案大小立即初估，讀取完成後會自動校正";
        }
      }
      syncDurationEstimate();
      if (list) renderSelectedFiles(audioInput, list);
      files.forEach(function (file, index) {
        var media = document.createElement("audio");
        var objectUrl = URL.createObjectURL(file);
        media.preload = "metadata";
        media.onloadedmetadata = function () {
          if (selectionVersion === audioSelectionVersion && Number.isFinite(media.duration)) {
            durationByFile[index] = media.duration;
            metadataLoaded[index] = true;
            syncDurationEstimate();
          }
          URL.revokeObjectURL(objectUrl);
        };
        media.onerror = function () {
          if (selectionVersion === audioSelectionVersion) syncDurationEstimate();
          URL.revokeObjectURL(objectUrl);
        };
        media.src = objectUrl;
      });
    });
    // 現場筆記／會議簡報：選好檔案後跟音檔一樣列出檔名。
    Array.from(uploadForm.querySelectorAll("input[type=file][data-file-list]")).forEach(function (input) {
      input.addEventListener("change", function () {
        var list = document.getElementById(input.getAttribute("data-file-list"));
        if (list) renderSelectedFiles(input, list);
      });
    });
    uploadForm.addEventListener("submit", function () {
      var submitButton = document.getElementById("meeting-upload-submit");
      if (submitButton) {
        submitButton.disabled = true;
        submitButton.textContent = "正在上傳音檔…";
      }
      uploadForm.querySelectorAll(".selected-file-remove").forEach(function (button) {
        button.disabled = true;
      });
    });
  }

  // 對應 app.py 的 display_timestamp()：/meeting/api/jobs 回傳的是 now_text()
  // 存的原始帶時區位移字串（例如 "2026-08-13 15:22:38+08:00"），這裡輪詢
  // 重繪表格是純前端組字串、不會經過那支 Python 函式，所以要在這裡另外
  // 去掉尾端的時區位移，不然畫面每 5 秒又會被蓋回帶時區的版本。
  function formatQueuedAt(value) {
    var text = value == null ? "" : String(value);
    return text.replace(/[+-]\d{2}:\d{2}$/, "");
  }

  // 取消請求送出後、工作真的停下來前，這裡記著「目前正在等哪個 run_id
  // 停止」——輪詢每 3～5 秒就會整塊重繪畫面，如果不記住這件事，下一次
  // 輪詢會直接拿舊資料蓋掉「正在取消中」的提示，看起來又像沒反應一樣。
  var pendingCancelRunId = "";
  var pendingCancelRowIds = {};

  // ---- 取消分析工作：使用者取消自己的、或管理者取消任何人的都走這支——
  // 後端會依角色與擁有者判斷是否允許。取消是「合作式」的，工作不會馬上
  // 停下來，要等目前正在跑的那一小段運算做完、下一個階段檢查點才會生效，
  // 這裡先把畫面即時改成「取消中」讓使用者知道有反應，真正停止後再靠
  // 輪詢把畫面換成最終結果。
  window.cancelMeetingJob = function (runId, buttonEl) {
    var confirmText = "確定要取消這次分析工作嗎？取消後無法復原，且不會馬上停止，要等目前階段跑完才會生效。";
    if (buttonEl && buttonEl.closest(".pipeline-progress-card") && document.querySelector("#user-queue tbody tr")) {
      confirmText += "\n\n只會取消這一場，排在後面的會議會繼續處理。";
    }
    if (!window.confirm(confirmText)) {
      return;
    }
    var originalText = buttonEl ? buttonEl.textContent : "";
    if (buttonEl) {
      buttonEl.disabled = true;
      buttonEl.textContent = "取消中…";
    }
    fetch("/meeting/api/jobs/" + encodeURIComponent(runId) + "/cancel", { method: "POST" })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (data) {
          return { ok: res.ok, data: data };
        });
      })
      .then(function (result) {
        if (!result.ok) {
          window.alert("取消失敗：" + (result.data.detail || "未知錯誤"));
          if (buttonEl) {
            buttonEl.disabled = false;
            buttonEl.textContent = originalText || "取消";
          }
          return;
        }
        var card = buttonEl && buttonEl.closest(".pipeline-progress-card");
        if (card) {
          pendingCancelRunId = runId;
          var msg = card.querySelector(".pipeline-status-message");
          if (msg) msg.textContent = "已送出取消請求，正在等待目前階段結束……";
          var guideMsg = document.getElementById("analysis-guide-status-message");
          if (guideMsg) guideMsg.textContent = "已送出取消請求，正在等待目前階段結束……";
        }
        var row = buttonEl && buttonEl.closest("tr");
        if (row) {
          pendingCancelRowIds[runId] = true;
          var stateCell = row.children[0];
          if (stateCell) stateCell.innerHTML = '<span class="status-pill is-pending">取消中</span>';
        }
      })
      .catch(function () {
        window.alert("取消失敗，請稍後再試。");
        if (buttonEl) {
          buttonEl.disabled = false;
          buttonEl.textContent = originalText || "取消";
        }
      });
  };

  // ---- 瀏覽器系統通知：工作剛結束（完成、失敗或取消）時跳 Windows／
  // macOS 的系統通知，讓使用者不用一直開著這個分頁盯著看。只在「權限
  // 已經是 granted」時才真的跳通知——requestPermission() 另外只在偵測到
  // 工作正在跑的當下問一次（見下面 pollProgress），不會每次輪詢都問。----
  function notificationsSupported() {
    return typeof Notification !== "undefined";
  }

  function notifyJobFinished(stage, meetingTitle) {
    if (!notificationsSupported() || Notification.permission !== "granted") return;
    var subject = meetingTitle ? "「" + meetingTitle + "」" : "這筆會議記錄";
    var title, body;
    if (stage === "8/8 完成") {
      title = "會議分析完成";
      body = subject + "已完成分析，可以查看結果了。";
    } else if (stage === "錯誤") {
      title = "會議分析失敗";
      body = subject + "處理時發生錯誤，請回到頁面查看詳情。";
    } else if (stage === "已取消") {
      title = "會議分析已取消";
      body = subject + "已被取消。";
    } else {
      return; // 不認得的狀態就不特別推播，避免誤導。
    }
    try {
      var notification = new Notification(title, {
        body: body,
        tag: "platform-meeting-status",
        // Chrome／Edge 支援時讓原生電腦通知保留到使用者處理；不支援的
        // 瀏覽器會忽略這個選項，而同一筆結果仍會永久留在中央通知中心。
        requireInteraction: true
      });
      notification.onclick = function () {
        window.focus();
        notification.close();
      };
    } catch (e) {
      // 少數瀏覽器（例如部分行動版）不支援 Notification 建構子，安靜失敗即可。
    }
  }

  // ---- 使用者上傳頁：輪詢自己最新一次工作的進度，從 active 轉為非 active
  // 時代表工作剛結束（完成、失敗或取消），跳系統通知、重新整理一次頁面
  // 顯示結果。分析中也能填下一場的表單，已經開始填（或正在上傳）時不能重新
  // 整理，不然選好的檔案和填的內容會不見，上傳也會被中斷。----
  var uploadFormTouched = false;
  if (uploadForm) {
    uploadForm.addEventListener("input", function () { uploadFormTouched = true; });
    uploadForm.addEventListener("change", function () { uploadFormTouched = true; });
  }

  function syncUploadFormMode(active) {
    var hint = document.getElementById("meeting-queue-hint");
    if (hint) hint.hidden = !active;
    var label = document.getElementById("meeting-upload-submit-label");
    if (label) label.textContent = active ? "加入排隊" : "開始分析會議";
  }

  var progressCard = document.getElementById("run-progress");
  if (progressCard) {
    var wasActive = false;
    var permissionRequested = false;
    // 輪詢失敗（登入逾時被導去登入頁、網路斷線、服務重啟中）以前是直接
    // 忽略，進度卡片就停在最後一次的內容，「已耗時」卻是前端自己算的、
    // 照樣每秒跳動，看起來像還在更新。連續失敗 STALE_AFTER_FAILED_POLLS
    // 次（約 6 秒，避開單次網路抖動）就明確告訴使用者狀態已中斷，並停掉
    // 已耗時計時；之後只要有一次輪詢成功，就恢復正常顯示。
    var STALE_AFTER_FAILED_POLLS = 2;
    var failedPolls = 0;
    var lastKnownActive = progressCard.dataset.active === "1";
    var lastActiveRunId = "";
    var queueBox = document.getElementById("user-queue");
    var progressTimer = setInterval(pollProgress, 3000);
    pollProgress();

    function showStaleNotice() {
      if (progressCard.querySelector(".pipeline-stale-notice")) return;
      progressCard.insertAdjacentHTML(
        "afterbegin",
        '<div class="pipeline-stale-notice" role="alert">' +
          "<span>狀態已中斷，請重新整理</span>" +
          '<button type="button" class="button secondary" onclick="location.reload()">重新整理</button>' +
        "</div>"
      );
      progressCard.querySelectorAll(".run-elapsed[data-active='1']").forEach(function (node) {
        node.dataset.active = "0";
        node.dataset.staleFrozen = "1";
      });
      var guide = document.getElementById("analysis-guide");
      if (guide) guide.classList.add("is-stale");
      var guideStatus = document.getElementById("analysis-guide-status-message");
      if (guideStatus) guideStatus.textContent = "狀態已中斷，請重新整理頁面查看最新進度。";
    }

    function clearStaleNotice() {
      var notice = progressCard.querySelector(".pipeline-stale-notice");
      if (notice) notice.remove();
      progressCard.querySelectorAll(".run-elapsed[data-stale-frozen='1']").forEach(function (node) {
        node.dataset.active = "1";
        delete node.dataset.staleFrozen;
      });
      var guide = document.getElementById("analysis-guide");
      if (guide) guide.classList.remove("is-stale");
    }

    function pollProgress() {
      // redirect: "manual"：登入逾時時這支 API 會 303 導去 /login，跟著
      // 轉址等於每 3 秒在背景跑一次登入流程，直接當成失敗處理就好。
      var pollUrl = "/meeting/api/runs/resumable?previous_run_id=" + encodeURIComponent(lastActiveRunId);
      fetch(pollUrl, { redirect: "manual", cache: "no-store" })
        .then(function (res) {
          if (!res.ok) throw new Error("progress poll failed: " + res.status);
          return res.json();
        })
        .then(function (data) {
          failedPolls = 0;
          clearStaleNotice();
          lastKnownActive = !!data.active;
          if (queueBox && queueBox.dataset.html !== data.queue_html) {
            queueBox.dataset.html = data.queue_html;
            queueBox.innerHTML = data.queue_html;
          }
          // 前一場剛結束、下一場還沒接手時 active 是 false，但還有會議在等。
          syncUploadFormMode(data.active || !!data.queue_html);
          // 前一場結束、下一場已經接手：這次輪詢看不到「非 active」的空檔，
          // 前一場的完成通知要從 previous_stage 補跳。
          if (data.previous_stage) {
            notifyJobFinished(data.previous_stage, data.previous_meeting_title);
          }
          lastActiveRunId = data.active ? data.run_id : "";
          // 工作還沒真的停下來之前，不要用還顯示「處理中」的舊 HTML
          // 蓋掉剛剛顯示的「正在取消中」訊息。
          if (pendingCancelRunId && data.run_id === pendingCancelRunId && data.active) {
            return;
          }
          pendingCancelRunId = "";
          progressCard.innerHTML = data.progress_html;
          updateAnalysisGuide(
            data.active,
            data.stage,
            data.audio_duration_seconds,
            "依音檔長度估算",
            data.status
          );
          // 工作正在跑才問通知權限——使用者一進頁面（可能根本沒有工作
          // 在跑）就跳權限請求視窗會顯得莫名其妙，等真的有工作在背景跑、
          // 通知才有意義時再問一次就好。
          if (data.active && !permissionRequested && notificationsSupported() && Notification.permission === "default") {
            permissionRequested = true;
            Notification.requestPermission();
          }
          if (wasActive && !data.active) {
            notifyJobFinished(data.stage, data.meeting_title);
            // 還有會議在等就留在原地，下一場接手時進度卡片會直接更新；這時重新
            // 整理會變回閒置時的版面，看起來像排隊的會議也跟著不見了。
            if (!uploadFormTouched && !data.queue_html) {
              clearInterval(progressTimer);
              setTimeout(function () { location.reload(); }, 800);
            }
          }
          wasActive = data.active;
        })
        .catch(function () {
          failedPolls += 1;
          // 沒有工作在跑時，畫面本來就不會變，不需要提醒。
          if (failedPolls >= STALE_AFTER_FAILED_POLLS && lastKnownActive) showStaleNotice();
        });
    }
  }

  // ---- 管理者工作佇列頁／總覽頁：輪詢 /meeting/api/jobs，重建表格內容。----
  var jobsPanel = document.getElementById("jobs-panel");
  if (jobsPanel && jobsPanel.dataset.pollUrl) {
    function jobStatePill(state, isPending) {
      if (isPending) return '<span class="status-pill is-pending">取消中</span>';
      if (state === "active") return '<span class="status-pill is-ready">處理中</span>';
      if (state === "queued") return '<span class="status-pill is-pending">排隊中</span>';
      return escapeHtml(state || "");
    }
    setInterval(pollJobs, 5000);

    function pollJobs() {
      fetch(jobsPanel.dataset.pollUrl)
        .then(function (res) { return res.json(); })
        .then(function (data) {
          var tbody = document.getElementById("jobs-table-body");
          if (!tbody) return;
          var stillPending = {};
          var jobs = Array.isArray(data.jobs) ? data.jobs : [];
          tbody.innerHTML = jobs.length ? jobs.map(function (job) {
            var runId = escapeHtml(job.run_id).replace(/'/g, "\\'");
            var isPending = !!job.cancelling || !!pendingCancelRowIds[job.run_id];
            if (isPending) stillPending[job.run_id] = true;
            var actionCell = isPending
              ? "<button type=\"button\" class=\"button secondary\" disabled>取消中…</button>"
              : "<button type=\"button\" class=\"button secondary\" onclick=\"cancelMeetingJob('" + runId + "', this)\">取消</button>";
            return (
              "<tr><td>" + jobStatePill(job.state, isPending) + "</td>" +
              "<td class=\"queue-title\"><strong>" + escapeHtml(job.meeting_title) + "</strong>" +
              "<small>" + escapeHtml(job.stage || "正在處理") + " · " + escapeHtml(String(job.progress_percent || 0)) + "%</small>" +
              "<div class=\"queue-progress\"><span style=\"width:" + escapeHtml(String(job.progress_percent || 0)) + "%\"></span></div></td>" +
              "<td>" + escapeHtml(job.owner_display_name || job.owner_username) + "</td>" +
              "<td>" + escapeHtml(formatQueuedAt(job.queued_at)) + "</td>" +
              "<td>" + actionCell + "</td></tr>"
            );
          }).join("") : '<tr><td colspan="5"><div class="admin-empty">目前沒有工作在排隊或處理中。</div></td></tr>';
          // 工作一旦真的停下來就不會再出現在清單裡，這裡順便清掉沒用的記錄。
          pendingCancelRowIds = stillPending;
        })
        .catch(function () {});
    }
  }

  // ---- 整理結果／歷史結果詳細頁：捲動時，右側「本頁內容」亮起目前所在的章節，
  // 讓使用者知道自己正讀到哪一段（目前位置指示 / scroll-spy）。----
  function initResultScrollSpy() {
    var links = Array.prototype.slice.call(document.querySelectorAll(".result-nav a[href^='#']"));
    var items = links.map(function (link) {
      return { link: link, section: document.getElementById(link.getAttribute("href").slice(1)) };
    }).filter(function (item) { return item.section; });
    if (!items.length) return;

    var scroller = document.querySelector(".content");
    var panel = document.querySelector(".float-panel");
    var current = null;
    var queued = false;
    var lockedUntil = 0;

    // 毛玻璃版型的主視窗（.content）自己捲動；窄螢幕退回一般版面時則是整頁在捲，兩種都要能判斷。
    function scrollsInternally() {
      return !!scroller && scroller.scrollHeight > scroller.clientHeight + 1 && getComputedStyle(scroller).overflowY !== "visible";
    }

    function showInPanel(link) {
      if (!panel || panel.scrollHeight <= panel.clientHeight) return;
      var linkBox = link.getBoundingClientRect();
      var panelBox = panel.getBoundingClientRect();
      if (linkBox.top < panelBox.top) panel.scrollTop -= panelBox.top - linkBox.top + 8;
      else if (linkBox.bottom > panelBox.bottom) panel.scrollTop += linkBox.bottom - panelBox.bottom + 8;
    }

    function setCurrent(item) {
      if (item === current) return;
      current = item;
      items.forEach(function (other) {
        var isCurrent = other === item;
        other.link.classList.toggle("is-current", isCurrent);
        if (isCurrent) other.link.setAttribute("aria-current", "location");
        else other.link.removeAttribute("aria-current");
      });
      showInPanel(item.link);
    }

    function update() {
      queued = false;
      if (Date.now() < lockedUntil) return;
      var internal = scrollsInternally();
      var box = internal ? scroller.getBoundingClientRect() : { top: 0, height: window.innerHeight };
      // 基準線放在閱讀區頂端往下一小段（約 72px）：最後一個頂端已經越過基準線的章節就是「目前位置」。
      // 基準線不能放太下面——內容很短的章節（例如沒有待辦事項時）整段都在基準線之內，會變成永遠亮下一個、
      // 點了導覽連結反而亮到別的項目。
      var line = box.top + Math.min(72, box.height * 0.2);
      var active = items[0];
      items.forEach(function (item) {
        if (item.section.getBoundingClientRect().top <= line) active = item;
      });
      // 捲到最底時，就算最後一段很短、頂端到不了基準線，也要亮最後一個。
      var atBottom = internal
        ? scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2
        : window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
      if (atBottom) active = items[items.length - 1];
      setCurrent(active);
    }

    // 用短暫的計時器節流，不用 requestAnimationFrame——背景分頁的 rAF 會被暫停，節流旗標就卡住了。
    function schedule() {
      if (queued) return;
      queued = true;
      window.setTimeout(update, 40);
    }

    // 點導覽連結時先直接亮起目標，並暫停追蹤一下，避免平滑捲動途中經過的章節一個個閃過去。
    links.forEach(function (link) {
      link.addEventListener("click", function () {
        var target = items.filter(function (item) { return item.link === link; })[0];
        if (!target) return;
        setCurrent(target);
        lockedUntil = Date.now() + 900;
        setTimeout(schedule, 950);
      });
    });

    if (scroller) scroller.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    update();
  }
  // 右側的導覽面板在 HTML 裡排在主內容後面，這支腳本執行時它還沒被解析出來，要等 DOM 完成才初始化。
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initResultScrollSpy);
  else initResultScrollSpy();
})();
