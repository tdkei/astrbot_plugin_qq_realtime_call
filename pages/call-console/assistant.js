/* Desktop voice-assistant status and the explicit voiceprint-consent flow. */

const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const $ = (id) => document.getElementById(id);

const assistantState = {
  formInitialized: false,
  busy: false,
  consentToken: "",
  consentDeadline: 0,
  consentTimer: null,
  verifyConsentToken: "",
  verifyConsentDeadline: 0,
  verifyConsentTimer: null,
  instanceChoices: [],
  voiceprintRetryToken: "",
  consentPurpose: "microphone",
  voiceprintFiles: [],
  voiceprintAudioUrl: "",
  micBatchToken: "",
  micBatchCount: 0,
  micBatchMaxClips: 8,
  windowChoices: [],
  windowPickerTarget: "",
};

const microphoneUseModeLabels = {
  allow_all: "其它应用占用时允许唤醒",
  block_all: "其它应用占用时不允许唤醒",
  blacklist: "部分应用占用时不允许唤醒",
  whitelist: "部分应用占用时允许唤醒",
};

function friendlyError(error) {
  if (!error) return "未知错误";
  if (typeof error === "string") return error;
  if (error.message) return String(error.message);
  try {
    return JSON.stringify(error);
  } catch (_) {
    return "请求失败";
  }
}

async function apiGet(path, params) {
  return bridge.apiGet(path, params);
}

async function apiPost(path, body) {
  return bridge.apiPost(path, body);
}

function assistantMessage(text, kind = "") {
  const el = $("assistant-message");
  if (!el) return;
  el.textContent = text || "";
  el.className = "save-status" + (kind ? " " + kind : "");
}

function readAssistantMicrophoneAppList(elementId) {
  return $(elementId)
    .value.split(/[\r\n,，;；]+/)
    .map((name) => name.trim())
    .filter(Boolean);
}

function stateName(data) {
  const state = String(data.state || "");
  if (!data.enabled && state === "disabled") return "未启用";
  if (data.microphone_capture_paused && state !== "error") {
    return "其他应用占用，已暂停采集";
  }
  return (
    {
      disabled: "未启用",
      standby: "待机",
      awake: "已唤醒，等待指令",
      processing: "处理中",
      suspended_for_call: "QQ 通话中，已暂停",
      error: "启动失败",
    }[state] || state || "未知状态"
  );
}

function updateWakeRouteEmptyHint() {
  const container = $("assistant-wake-routes");
  if (!container) return;
  const rows = container.querySelectorAll(".assistant-wake-route");
  const existing = container.querySelector(".assistant-wake-route-empty");
  if (rows.length && existing) {
    existing.remove();
  } else if (!rows.length && !existing) {
    const empty = document.createElement("p");
    empty.className = "hint assistant-wake-route-empty";
    empty.textContent =
      "尚未添加唤醒词映射。每个唤醒词都必须选择机器人实例；启用助手前至少添加一行。";
    container.appendChild(empty);
  }
}

function makeWakeRouteRow(route = {}, choices = []) {
  const row = document.createElement("div");
  row.className = "assistant-wake-route";
  row.dataset.role = "wake-route";

  const wakeLabel = document.createElement("label");
  wakeLabel.className = "field";
  const wakeCaption = document.createElement("span");
  wakeCaption.textContent = "唤醒词";
  const wakeInput = document.createElement("input");
  wakeInput.type = "text";
  wakeInput.maxLength = 10;
  wakeInput.autocomplete = "off";
  wakeInput.className = "assistant-route-word";
  wakeInput.placeholder = "2～10 个字";
  wakeInput.value = String(route.wake_word || "");
  wakeLabel.append(wakeCaption, wakeInput);

  const instanceLabel = document.createElement("label");
  instanceLabel.className = "field";
  const instanceCaption = document.createElement("span");
  instanceCaption.textContent = "机器人实例";
  const select = document.createElement("select");
  select.className = "assistant-route-instance";
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = "请选择机器人实例";
  select.appendChild(placeholder);
  const known = new Set();
  for (const choice of choices) {
    const key = String(choice.key || "");
    if (!key || known.has(key)) continue;
    known.add(key);
    const option = document.createElement("option");
    option.value = key;
    option.textContent =
      String(choice.label || key) +
      (choice.label && choice.label !== key ? `（${key}）` : "");
    select.appendChild(option);
  }
  const selected = String(route.instance || "");
  if (selected && !known.has(selected)) {
    const unavailable = document.createElement("option");
    unavailable.value = selected;
    unavailable.textContent = `${selected}（当前未发现）`;
    select.appendChild(unavailable);
  }
  select.value = selected;
  instanceLabel.append(instanceCaption, select);

  const remove = document.createElement("button");
  remove.type = "button";
  remove.className = "assistant-route-remove";
  remove.textContent = "移除";
  remove.addEventListener("click", () => {
    row.remove();
    updateWakeRouteEmptyHint();
  });
  row.append(wakeLabel, instanceLabel, remove);
  return row;
}

function renderWakeRouteRows(routes, choices) {
  const container = $("assistant-wake-routes");
  if (!container) return;
  container.replaceChildren();
  const list = Array.isArray(routes) ? routes : [];
  for (const route of list) {
    container.appendChild(makeWakeRouteRow(route, choices));
  }
  updateWakeRouteEmptyHint();
}

function collectWakeRoutes() {
  const routes = [];
  const container = $("assistant-wake-routes");
  if (!container) return routes;
  for (const row of container.querySelectorAll(".assistant-wake-route")) {
    const wake = row.querySelector(".assistant-route-word");
    const select = row.querySelector(".assistant-route-instance");
    const wake_word = wake ? wake.value.trim() : "";
    const instance = select ? select.value.trim() : "";
    if (!wake_word && !instance) continue;
    routes.push({ wake_word, instance });
  }
  return routes;
}

function renderVoiceprintRetry(data) {
  const available = Boolean(
    data?.voiceprint_retry_available && data?.voiceprint_retry_token
  );
  assistantState.voiceprintRetryToken = available
    ? String(data.voiceprint_retry_token)
    : "";
  const button = $("assistant-retry-enroll");
  if (button) button.classList.toggle("hidden", !available);
  const hint = $("assistant-retry-hint");
  if (!hint) return;
  hint.classList.toggle("hidden", !available);
  if (!available) {
    hint.textContent = "";
    return;
  }
  const seconds = Math.max(
    0,
    Number(data.voiceprint_retry_expires_seconds || 0)
  );
  const minutes = Math.floor(seconds / 60);
  const remainder = Math.floor(seconds % 60);
  const remainingText =
    minutes > 0 ? minutes + " 分 " + remainder + " 秒" : remainder + " 秒";
  hint.textContent =
    "上次录入未成功。点击「重新录入」无需再次同意授权，会直接录第 1 段约 5 秒；之后可继续录入或确认不再录入后提取。" +
    "本次授权剩余约 " +
    remainingText +
    "，过期后需要重新授权。";
}

function voiceprintFileName(path) {
  const text = String(path || "");
  const parts = text.split(/[\\/]/).filter(Boolean);
  return parts.length ? parts[parts.length - 1] : text || "未命名音频";
}

function formatFileSize(bytes) {
  const value = Number(bytes || 0);
  if (!Number.isFinite(value) || value <= 0) return "";
  if (value >= 1024 * 1024) return (value / (1024 * 1024)).toFixed(2) + " MB";
  if (value >= 1024) return (value / 1024).toFixed(1) + " KB";
  return Math.round(value) + " B";
}

function formatFileDuration(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return "时长未知";
  return value.toFixed(2) + " 秒";
}

function renderVoiceprintFiles() {
  const container = $("assistant-voiceprint-files");
  if (!container) return;
  const files = Array.isArray(assistantState.voiceprintFiles)
    ? assistantState.voiceprintFiles
    : [];
  const count = $("assistant-voiceprint-files-count");
  if (count) {
    count.textContent = files.length
      ? "已选 " + files.length + " / 8 条"
      : "尚未选择文件";
  }
  const pick = $("assistant-voiceprint-files-pick");
  const clear = $("assistant-voiceprint-files-clear");
  const enroll = $("assistant-voiceprint-files-enroll");
  if (pick) pick.disabled = assistantState.busy;
  if (clear) clear.disabled = assistantState.busy || files.length === 0;
  if (enroll) enroll.disabled = assistantState.busy || files.length === 0;
  container.replaceChildren();
  if (!files.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent =
      "尚未选择音频文件。点击「选择音频文件」可一次选择多条，也可分多次添加。";
    container.appendChild(empty);
    return;
  }
  for (const file of files) {
    const row = document.createElement("div");
    row.className = "assistant-file-row";
    row.dataset.path = String(file.path || "");
    const name = document.createElement("span");
    name.className = "assistant-file-name";
    name.textContent = String(file.name || voiceprintFileName(file.path));
    const meta = document.createElement("span");
    meta.className = "assistant-file-meta";
    meta.textContent =
      formatFileDuration(file.duration_seconds) +
      (formatFileSize(file.size_bytes)
        ? " · " + formatFileSize(file.size_bytes)
        : "");
    row.append(name, meta);
    if (file.error) {
      const error = document.createElement("span");
      error.className = "assistant-file-error";
      error.textContent = String(file.error);
      row.appendChild(error);
    }
    const preview = document.createElement("button");
    preview.type = "button";
    preview.textContent = "试听";
    preview.disabled = assistantState.busy;
    preview.addEventListener("click", () => {
      void previewVoiceprintFile(String(file.path || ""));
    });
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "移除";
    remove.disabled = assistantState.busy;
    remove.addEventListener("click", () => {
      assistantState.voiceprintFiles = files.filter(
        (item) => String(item.path || "") !== String(file.path || "")
      );
      renderVoiceprintFiles();
    });
    row.append(preview, remove);
    container.appendChild(row);
  }
}

function renderMicBatchPanel() {
  const block = $("assistant-mic-batch-block");
  if (!block) return;
  const active = Boolean(assistantState.micBatchToken);
  const count = Number(assistantState.micBatchCount || 0);
  block.classList.toggle("hidden", !active);
  const enrollButton = $("assistant-enroll");
  if (enrollButton) enrollButton.disabled = active;
  if (!active) return;
  const maxClips = Number(assistantState.micBatchMaxClips) || 8;
  $("assistant-mic-batch-count").textContent =
    "已录 " + count + " / " + maxClips + " 段";
  $("assistant-mic-batch-status").textContent =
    count >= maxClips
      ? "已录满 " + maxClips + " 段。原始音频暂存在内存中；点击「不再录入，提取声纹」后才会提取并保存声纹。"
      : "原始音频暂存在内存中，只有点击「不再录入，提取声纹」才会合并提取。可点击「继续录入」再录约 5 秒，最多 " +
        maxClips +
        " 段；取消会立即丢弃本次录音。";
  $("assistant-mic-batch-continue").disabled =
    assistantState.busy || count >= maxClips;
  $("assistant-mic-batch-finish").disabled =
    assistantState.busy || count < 1;
  $("assistant-mic-batch-cancel").disabled = assistantState.busy;
}

function updateMicrophoneUseModeVisibility() {
  const mode = $("assistant-microphone-use-mode").value;
  $("assistant-microphone-use-blacklist-wrap").classList.toggle(
    "hidden",
    mode !== "blacklist"
  );
  $("assistant-microphone-use-whitelist-wrap").classList.toggle(
    "hidden",
    mode !== "whitelist"
  );
}

function microphoneAppKey(name) {
  const text = String(name || "")
    .trim()
    .replace(/^["']+|["']+$/g, "")
    .replace(/\//g, "\\")
    .split("\\")
    .pop()
    .toLowerCase();
  return text.endsWith(".exe") ? text.slice(0, -4) : text;
}

function selectedWindowAppNames() {
  const list = $("assistant-window-picker-list");
  const names = [];
  const seen = new Set();
  for (const box of list.querySelectorAll('input[type="checkbox"]:checked')) {
    const choice = assistantState.windowChoices[Number(box.value)];
    const name = String(choice?.app_name || "").trim();
    const key = microphoneAppKey(name);
    if (!name || !key || seen.has(key)) continue;
    seen.add(key);
    names.push(name);
  }
  return names;
}

function updateWindowPickerAddButton() {
  const add = $("assistant-window-picker-add");
  if (!add) return;
  add.disabled =
    assistantState.busy || selectedWindowAppNames().length === 0;
}

function renderWindowPickerChoices() {
  const list = $("assistant-window-picker-list");
  if (!list) return;
  const targetLabel =
    assistantState.windowPickerTarget === "whitelist" ? "白名单" : "黑名单";
  $("assistant-window-picker-add").textContent = "添加到" + targetLabel;
  list.replaceChildren();
  const choices = Array.isArray(assistantState.windowChoices)
    ? assistantState.windowChoices
    : [];
  if (!choices.length) {
    const empty = document.createElement("p");
    empty.className = "hint";
    empty.textContent = "没有找到可选择的可见窗口。";
    list.appendChild(empty);
    updateWindowPickerAddButton();
    return;
  }
  for (let index = 0; index < choices.length; index += 1) {
    const choice = choices[index];
    const label = document.createElement("label");
    label.className = "assistant-window-choice";
    const checkbox = document.createElement("input");
    checkbox.type = "checkbox";
    checkbox.value = String(index);
    checkbox.addEventListener("change", updateWindowPickerAddButton);
    const text = document.createElement("span");
    const title = document.createElement("span");
    title.className = "assistant-window-title";
    title.textContent = String(choice?.title || "（无标题窗口）");
    const app = document.createElement("span");
    app.className = "assistant-window-app";
    app.textContent = "应用进程：" + String(choice?.app_name || "未知");
    text.append(title, app);
    label.append(checkbox, text);
    list.appendChild(label);
  }
  updateWindowPickerAddButton();
}

async function refreshWindowPicker() {
  if (assistantState.busy) return;
  const target = assistantState.windowPickerTarget;
  if (!target) return;
  assistantState.busy = true;
  $("assistant-window-picker-refresh").disabled = true;
  updateWindowPickerAddButton();
  $("assistant-window-picker-status").textContent =
    "正在读取当前可见窗口…（只读取窗口标题和进程名，不上传、不保存）";
  try {
    const data = await apiGet("page/assistant/microphone_windows");
    if (assistantState.windowPickerTarget !== target) return;
    assistantState.windowChoices = Array.isArray(data?.windows)
      ? data.windows
      : [];
    renderWindowPickerChoices();
    const count = assistantState.windowChoices.length;
    $("assistant-window-picker-status").textContent = count
      ? `找到 ${count} 个可见窗口。勾选后点击「添加到${
          target === "whitelist" ? "白名单" : "黑名单"
        }」；添加后仍需点击保存设置。`
      : "没有找到可见窗口。请先打开目标应用的窗口，再点击「刷新窗口」。";
  } catch (error) {
    if (assistantState.windowPickerTarget !== target) return;
    assistantState.windowChoices = [];
    renderWindowPickerChoices();
    $("assistant-window-picker-status").textContent =
      "读取窗口列表失败：" + friendlyError(error);
  } finally {
    assistantState.busy = false;
    if (assistantState.windowPickerTarget === target) {
      $("assistant-window-picker-refresh").disabled = false;
      updateWindowPickerAddButton();
    }
  }
}

async function openWindowPicker(target) {
  if (assistantState.busy) return;
  const pickerTarget = target === "whitelist" ? "whitelist" : "blacklist";
  const targetLabel = pickerTarget === "whitelist" ? "白名单" : "黑名单";
  assistantState.windowPickerTarget = pickerTarget;
  assistantState.windowChoices = [];
  $("assistant-window-picker-description").textContent =
    "选择一个当前打开的窗口，将其对应的应用进程名添加到" +
    targetLabel +
    "。只读取本机窗口标题和进程名，不会上传或保存窗口标题；添加后仍需点击保存设置。";
  $("assistant-window-picker-status").textContent = "";
  renderWindowPickerChoices();
  $("assistant-window-picker-backdrop").classList.remove("hidden");
  await refreshWindowPicker();
}

function closeWindowPicker() {
  $("assistant-window-picker-backdrop").classList.add("hidden");
  assistantState.windowPickerTarget = "";
  assistantState.windowChoices = [];
  $("assistant-window-picker-list").replaceChildren();
  $("assistant-window-picker-status").textContent = "";
  updateWindowPickerAddButton();
}

function addWindowPickerSelections() {
  const target = assistantState.windowPickerTarget;
  const names = selectedWindowAppNames();
  if (!target || !names.length) return;
  const targetLabel = target === "whitelist" ? "白名单" : "黑名单";
  const textarea = $(
    target === "whitelist"
      ? "assistant-microphone-use-whitelist"
      : "assistant-microphone-use-blacklist"
  );
  const lines = textarea.value
    .split(/[\r\n,，;；]+/)
    .map((item) => item.trim())
    .filter(Boolean);
  const known = new Set(lines.map(microphoneAppKey));
  let added = 0;
  for (const name of names) {
    const key = microphoneAppKey(name);
    if (!key || known.has(key)) continue;
    known.add(key);
    lines.push(name);
    added += 1;
  }
  textarea.value = lines.join("\n");
  closeWindowPicker();
  assistantMessage(
    `已从窗口向${targetLabel}添加 ${added} 个应用` +
      (added ? "；请点击「保存语音助手设置」使其生效。" : "；所选应用已在名单中。"),
    "ok"
  );
}

function renderAssistantStatus(data, resetForm = false) {
  const enabled = Boolean(data.enabled);
  const enrolled = Boolean(data.voiceprint_enrolled);
  const verifyAfterWake = data.verify_after_wake !== false;
  const microphoneUseMode = String(
    data.microphone_use_mode || "block_all"
  );
  const otherMicApps = Array.isArray(data.other_microphone_apps)
    ? data.other_microphone_apps.map((name) => String(name)).filter(Boolean)
    : [];
  const otherMicAllowed =
    typeof data.other_microphone_allowed === "boolean"
      ? data.other_microphone_allowed
      : microphoneUseMode === "allow_all";
  const choices = Array.isArray(data.instance_choices)
    ? data.instance_choices
    : assistantState.instanceChoices || [];
  assistantState.instanceChoices = choices;
  renderVoiceprintRetry(data);
  renderVoiceprintFiles();
  renderMicBatchPanel();
  const state = String(data.state || "");
  const pill = $("assistant-state-pill");
  if (pill) {
    pill.textContent = stateName(data);
    pill.className = "pill" + (state === "error" ? " error" : "");
  }
  if (resetForm || !assistantState.formInitialized) {
    $("assistant-enabled").checked = enabled;
    $("assistant-memory").checked = Boolean(data.memory_enabled);
    $("assistant-verify-after-wake").checked = verifyAfterWake;
    $("assistant-microphone-use-mode").value = microphoneUseMode;
    $("assistant-microphone-use-whitelist").value = Array.isArray(
      data.microphone_use_whitelist
    )
      ? data.microphone_use_whitelist.join("\n")
      : "";
    $("assistant-microphone-use-blacklist").value = Array.isArray(
      data.microphone_use_blacklist
    )
      ? data.microphone_use_blacklist.join("\n")
      : "";
    $("assistant-voiceprint-threshold").value = Number(
      data.voiceprint_threshold ?? 0.45
    ).toFixed(2);
    $("assistant-tools").checked = Boolean(data.tools_enabled);
    $("assistant-input-device").value = String(data.input_device || "");
    $("assistant-output-device").value = String(data.output_device || "");
    updateMicrophoneUseModeVisibility();
    renderWakeRouteRows(data.wake_word_instances || [], choices);
    assistantState.formInitialized = true;
  }
  const hint = $("assistant-wake-hint");
  if (hint) {
    hint.textContent = [
      String(data.wake_word_instances_warning || ""),
    ]
      .filter(Boolean)
      .join(" ");
  }
  const lines = [
    "本地声纹：" + (enrolled ? "已登记" : "未登记"),
    "声纹模型：" + (data.voiceprint_model_ready ? "已就绪" : "未找到"),
    "追问窗口：" + Number(data.follow_up_seconds || 0).toFixed(0) + " 秒",
  ];
  if (data.follow_up_seconds) {
    lines.push(
      "唤醒词验证通过后才进入待命；回答后 " +
        Number(data.follow_up_seconds || 0).toFixed(0) +
        " 秒内" +
        (verifyAfterWake
          ? "每句仍重新验证声纹。"
          : "后续指令不再重新验证声纹（已关闭复核，有风险）。")
    );
  }
  lines.push(
    "唤醒后声纹复核：" + (verifyAfterWake ? "已开启" : "⚠ 已关闭（有风险）")
  );
  lines.push(
    "其他应用占用麦克风时：" +
      (microphoneUseModeLabels[microphoneUseMode] || microphoneUseMode)
  );
  if (data.microphone_capture_paused) {
    lines.push("麦克风采集：已暂停（当前占用规则不允许采集，不读取麦克风）");
  }
  if (otherMicApps.length) {
    const shown = otherMicApps.slice(0, 5).join("、");
    const extra = otherMicApps.length > 5 ? " 等" + otherMicApps.length + " 个应用" : "";
    let outcome = "";
    if (microphoneUseMode === "allow_all") {
      outcome = "（允许唤醒）";
    } else if (microphoneUseMode === "block_all") {
      outcome = "（不允许唤醒）";
    } else if (microphoneUseMode === "blacklist") {
      outcome = otherMicAllowed
        ? "（未命中黑名单，允许唤醒）"
        : "（命中黑名单，不允许唤醒）";
    } else if (microphoneUseMode === "whitelist") {
      outcome = otherMicAllowed
        ? "（命中白名单，允许唤醒）"
        : "（未命中白名单，不允许唤醒）";
    } else {
      outcome = otherMicAllowed ? "（允许唤醒）" : "（不允许唤醒）";
    }
    lines.push(
      "检测到其他应用正在使用麦克风：" +
        shown +
        extra +
        outcome
    );
  }
  if (data.active_target_key) {
    const active = choices.find(
      (choice) => String(choice.key) === String(data.active_target_key)
    );
    lines.push(
      "当前机器人实例：" +
        (active ? String(active.label || active.key) : String(data.active_target_key))
    );
  }
  if (enabled && !enrolled) lines.push("请先授权并录入声纹。");
  if (data.memory_enabled && !data.memory_available) {
    lines.push("长期记忆写入需要主人私聊会话上下文，暂时不可用。");
  }
  if (data.tools_enabled) {
    if (state === "disabled" || state === "suspended_for_call") {
      lines.push("完整 AstrBot 能力：已配置开启（语音助手当前未运行）");
    } else if (data.capability_mode === "full_agent") {
      lines.push(
        "完整 AstrBot 能力：已开启（沿用当前主人会话的 Agent 配置与历史）"
      );
    } else if (data.tools_active) {
      const names = Array.isArray(data.tool_names)
        ? data.tool_names.map((name) => String(name))
        : [];
      const shown = names.slice(0, 12).join("、");
      lines.push(
        `已降级为仅插件 / MCP 工具（${Number(data.tool_count) || names.length} 个）` +
          (shown ? "：" + shown + (names.length > 12 ? "…" : "") : "")
      );
      if (data.tool_error) lines.push(String(data.tool_error));
    } else {
      lines.push(
        "完整能力：" +
          (data.tool_error || "已开启，但没有可用的 AstrBot Agent 或工具。")
      );
    }
  } else {
    lines.push("完整能力：关闭");
  }
  if (data.last_error) lines.push("错误：" + data.last_error);
  $("assistant-status").textContent = lines.join(" ");
  $("assistant-delete").disabled = !enrolled;
  $("assistant-enroll").textContent = enrolled
    ? "重新授权并录入声纹"
    : "授权并录入声纹";
  const wait = Number(data.consent_wait_seconds || 10);
  const enroll = Number(data.enroll_seconds || 5);
  $("assistant-enroll").title =
    "会先弹出授权提示，等待 " +
    wait +
    " 秒后确认；每次录制约 " +
    enroll +
    " 秒，可继续录入多段，确认不再录入后再合并提取声纹。";
}

async function loadAssistantStatus(resetForm = false) {
  const data = await apiGet("page/assistant/status");
  renderAssistantStatus(data, resetForm);
  return data;
}

async function loadSttPrivacyBanner() {
  const banner = $("stt-risk-banner");
  if (!banner) return;
  try {
    const status = await apiGet("page/status");
    const warning = String(status?.stt_privacy?.warning || "");
    banner.textContent = warning ? "隐私提示：" + warning : "";
    banner.classList.toggle("hidden", !warning);
  } catch (_) {
    /* The main console already reports connection errors. */
  }
}

async function saveAssistantSettings() {
  if (assistantState.busy) return;
  if (assistantState.micBatchToken) {
    assistantMessage(
      "当前有尚未确认的多段麦克风录音。请先点击「不再录入，提取声纹」或「取消本次录入」，再保存设置。",
      "error"
    );
    return;
  }
  assistantState.busy = true;
  assistantMessage("正在保存…");
  try {
    const enabled = $("assistant-enabled").checked;
    const wakeRoutes = collectWakeRoutes();
    if (enabled && wakeRoutes.length === 0) {
      assistantMessage(
        "启用语音助手前至少添加一个唤醒词并选择对应的机器人实例。",
        "error"
      );
      return;
    }
    const thresholdText = $("assistant-voiceprint-threshold").value.trim();
    const voiceprintThreshold = Number(thresholdText);
    if (
      thresholdText === "" ||
      !Number.isFinite(voiceprintThreshold) ||
      voiceprintThreshold < 0 ||
      voiceprintThreshold > 1
    ) {
      assistantMessage("声纹相似度阈值必须在 0 到 1 之间。", "error");
      return;
    }
    const data = await apiPost("page/assistant/save", {
      enabled,
      memory_enabled: $("assistant-memory").checked,
      verify_after_wake: $("assistant-verify-after-wake").checked,
      verify_after_wake_disable_token: assistantState.verifyConsentToken,
      enable_tools: $("assistant-tools").checked,
      microphone_use_mode: $("assistant-microphone-use-mode").value,
      microphone_use_whitelist: readAssistantMicrophoneAppList(
        "assistant-microphone-use-whitelist"
      ),
      microphone_use_blacklist: readAssistantMicrophoneAppList(
        "assistant-microphone-use-blacklist"
      ),
      voiceprint_threshold: voiceprintThreshold,
      wake_word_instances: wakeRoutes,
      input_device: $("assistant-input-device").value.trim(),
      output_device: $("assistant-output-device").value.trim(),
    });
    assistantState.verifyConsentToken = "";
    if (data?.reload?.scheduled) {
      assistantMessage(
        data.reload.message || "已保存；当前通话结束后自动热重载。",
        "ok"
      );
    } else if (data?.reload?.ok === false) {
      assistantMessage("已保存，但热重载失败：" + friendlyError(data.reload.error), "error");
    } else {
      assistantMessage("已保存并热重载。", "ok");
      assistantState.formInitialized = false;
      await new Promise((resolve) => setTimeout(resolve, 1200));
      await loadAssistantStatus(true);
    }
  } catch (error) {
    assistantMessage("保存失败：" + friendlyError(error), "error");
  } finally {
    assistantState.busy = false;
  }
}

function stopConsentTimer() {
  if (assistantState.consentTimer) {
    clearInterval(assistantState.consentTimer);
    assistantState.consentTimer = null;
  }
}

function closeConsentDialog() {
  stopConsentTimer();
  assistantState.consentToken = "";
  assistantState.consentDeadline = 0;
  assistantState.consentPurpose = "microphone";
  $("assistant-consent-backdrop").classList.add("hidden");
}

function updateConsentCountdown() {
  const confirm = $("assistant-consent-confirm");
  const left = Math.max(
    0,
    Math.ceil((assistantState.consentDeadline - Date.now()) / 1000)
  );
  const ready = assistantState.consentDeadline > 0 && Date.now() >= assistantState.consentDeadline;
  const fileMode = assistantState.consentPurpose === "files";
  confirm.disabled = !ready || assistantState.busy;
  confirm.textContent = ready
    ? fileMode
      ? "已阅读并同意，授权提取声纹"
      : "已阅读并同意，授权录入声纹"
    : `请阅读并等待（${left} 秒后可确认）`;
  $("assistant-consent-countdown").textContent = ready
    ? fileMode
      ? "倒计时结束，确认后才读取所选音频并提取声纹。"
      : "倒计时结束，确认后才开始录制。"
    : fileMode
      ? "倒计时结束前无法确认。您可以随时取消，取消不会读取任何音频文件。"
      : "倒计时结束前无法确认。您可以随时取消，取消不会开始录音。";
  if (ready && assistantState.consentTimer) {
    stopConsentTimer();
  }
}

async function openConsentDialog(purpose = "microphone") {
  const fileMode = purpose === "files";
  if (assistantState.micBatchToken) {
    assistantMessage(
      "当前有尚未确认的麦克风多段录入，请先点击「不再录入，提取声纹」或「取消本次录入」。",
      "error"
    );
    return;
  }
  if (fileMode && !assistantState.voiceprintFiles.length) {
    assistantMessage("请先选择至少 1 条音频文件。", "error");
    return;
  }
  if (assistantState.busy) return;
  assistantState.consentPurpose = fileMode ? "files" : "microphone";
  assistantState.busy = true;
  try {
    const data = await apiPost("page/assistant/voiceprint/consent", {});
    assistantState.consentToken = String(data.token || "");
    // Starting a fresh consent request invalidates any outstanding retry.
    renderVoiceprintRetry({ voiceprint_retry_available: false });
    const seconds = Number(data.wait_seconds || 10);
    // A small extra buffer avoids a one-millisecond deadline race with the
    // server-side monotonic-clock check after the POST returns.
    assistantState.consentDeadline = Date.now() + seconds * 1000 + 300;
    $("assistant-consent-title").textContent = fileMode
      ? "授权读取音频文件提取声纹"
      : "授权采集声纹";
    $("assistant-consent-backdrop").classList.remove("hidden");
    updateConsentCountdown();
    stopConsentTimer();
    assistantState.consentTimer = setInterval(updateConsentCountdown, 150);
  } catch (error) {
    assistantState.consentPurpose = "microphone";
    assistantMessage("无法打开授权提示：" + friendlyError(error), "error");
  } finally {
    assistantState.busy = false;
  }
}

async function confirmConsentAndRecord() {
  if (assistantState.busy) return;
  if (Date.now() < assistantState.consentDeadline) return;
  const token = assistantState.consentToken;
  if (!token) return;
  const fileMode = assistantState.consentPurpose === "files";
  const filePaths = assistantState.voiceprintFiles
    .map((item) => String(item.path || ""))
    .filter(Boolean);
  if (fileMode && !filePaths.length) {
    assistantMessage("请先选择至少 1 条音频文件。", "error");
    return;
  }
  assistantState.busy = true;
  const confirm = $("assistant-consent-confirm");
  confirm.disabled = true;
  confirm.textContent = fileMode
    ? "正在读取音频并提取声纹…"
    : "正在授权并录制声纹…";
  $("assistant-consent-countdown").textContent = fileMode
    ? "正在内存中读取所选音频并提取声纹；不会修改、复制或保存原文件。"
    : "请现在说话，录制约 5 秒作为第 1 段；确认不再录入后才会提取声纹。";
  stopConsentTimer();
  try {
    let result;
    if (fileMode) {
      result = await apiPost("page/assistant/voiceprint/files/enroll", {
        token,
        files: filePaths,
      });
    } else {
      result = await apiPost("page/assistant/voiceprint/mic/record", {
        token,
      });
    }
    closeConsentDialog();
    if (fileMode) {
      const count = Number(result?.file_count) || filePaths.length;
      assistantMessage(
        `已从 ${count} 条音频提取并合并声纹特征保存在本机。` +
          "原文件未修改或删除，插件没有保存音频副本。",
        "ok"
      );
      clearVoiceprintFileSelection(true);
      $("assistant-voiceprint-file-status").textContent =
        "声纹已提取；原文件未被修改或删除，插件没有保存音频副本。";
    } else {
      const count = Number(result?.count) || 1;
      assistantState.micBatchToken = String(result?.token || token);
      assistantState.micBatchCount = count;
      assistantState.micBatchMaxClips =
        Number(result?.max_clips) || assistantState.micBatchMaxClips || 8;
      assistantMessage(
        `已录入第 ${count} 段麦克风录音（已暂存在内存中，尚未提取声纹）。` +
          "可点击「继续录入」再录一段，或点击「不再录入，提取声纹」。",
        "ok"
      );
      renderMicBatchPanel();
    }
    assistantState.formInitialized = false;
    await loadAssistantStatus(true);
  } catch (error) {
    closeConsentDialog();
    assistantMessage(
      (fileMode ? "音频文件声纹提取失败：" : "声纹录入失败：") +
        friendlyError(error),
      "error"
    );
    if (fileMode) {
      $("assistant-voiceprint-file-status").textContent =
        "提取失败；所选文件仍在列表中，可调整后重新授权。";
    }
    try {
      await loadAssistantStatus(false);
    } catch (_) {
      /* Keep the failure message if status refresh is temporarily unavailable. */
    }
  } finally {
    assistantState.busy = false;
    renderVoiceprintFiles();
    renderMicBatchPanel();
  }
}

async function retryVoiceprintEnrollment() {
  if (assistantState.busy) return;
  if (assistantState.micBatchToken) {
    assistantMessage(
      "当前正在多段麦克风录入，请点击「继续录入」或「不再录入，提取声纹」。",
      "error"
    );
    return;
  }
  const token = assistantState.voiceprintRetryToken;
  if (!token) {
    assistantMessage("重新录入授权已失效，请重新授权并录入声纹。", "error");
    return;
  }
  assistantState.busy = true;
  const button = $("assistant-retry-enroll");
  if (button) button.disabled = true;
  assistantMessage(
    "正在重新录入第 1 段，请现在说话，录制约 5 秒（无需再次同意授权）；确认不再录入后才会提取声纹…",
    "ok"
  );
  try {
    const result = await apiPost(
      "page/assistant/voiceprint/mic/record",
      { token }
    );
    assistantState.voiceprintRetryToken = "";
    const count = Number(result?.count) || 1;
    assistantState.micBatchToken = String(result?.token || token);
    assistantState.micBatchCount = count;
    assistantState.micBatchMaxClips =
      Number(result?.max_clips) || assistantState.micBatchMaxClips || 8;
    assistantMessage(
      `已录入第 ${count} 段麦克风录音（已暂存在内存中，尚未提取声纹）。` +
        "可点击「继续录入」再录一段，或点击「不再录入，提取声纹」。",
      "ok"
    );
    renderVoiceprintRetry({ voiceprint_retry_available: false });
    renderMicBatchPanel();
    assistantState.formInitialized = false;
    await loadAssistantStatus(true);
  } catch (error) {
    assistantMessage("声纹重新录入失败：" + friendlyError(error), "error");
    try {
      await loadAssistantStatus(false);
    } catch (_) {
      /* Keep the failure message if status refresh is temporarily unavailable. */
    }
  } finally {
    assistantState.busy = false;
    if (button) button.disabled = false;
    renderMicBatchPanel();
  }
}

function resetMicBatchLocalState() {
  assistantState.micBatchToken = "";
  assistantState.micBatchCount = 0;
  renderMicBatchPanel();
}

async function continueMicBatch() {
  if (assistantState.busy) return;
  const token = assistantState.micBatchToken;
  if (!token) {
    assistantMessage("当前没有进行中的麦克风多段录入，请重新授权录入。", "error");
    return;
  }
  if (
    Number(assistantState.micBatchCount || 0) >=
    Number(assistantState.micBatchMaxClips || 8)
  ) {
    assistantMessage("已达到最多录入段数，请点击「不再录入，提取声纹」。", "error");
    return;
  }
  assistantState.busy = true;
  renderMicBatchPanel();
  assistantMessage(
    `正在录入第 ${Number(assistantState.micBatchCount || 0) + 1} 段，请现在说话（约 5 秒）…`,
    "ok"
  );
  try {
    const result = await apiPost(
      "page/assistant/voiceprint/mic/record",
      { token }
    );
    assistantState.micBatchCount = Number(result?.count) || 1;
    assistantState.micBatchMaxClips =
      Number(result?.max_clips) || assistantState.micBatchMaxClips || 8;
    assistantMessage(
      `已录入第 ${assistantState.micBatchCount} 段麦克风录音（已暂存在内存中，尚未提取声纹）。` +
        "可继续录入，或点击「不再录入，提取声纹」。",
      "ok"
    );
  } catch (error) {
    const detail = friendlyError(error);
    assistantMessage("继续录入失败：" + detail, "error");
    if (detail.includes("过期") || detail.includes("失效")) {
      resetMicBatchLocalState();
    }
  } finally {
    assistantState.busy = false;
    renderMicBatchPanel();
  }
}

async function finishMicBatch() {
  if (assistantState.busy) return;
  const token = assistantState.micBatchToken;
  if (!token) {
    assistantMessage("当前没有可提取的麦克风录音。", "error");
    return;
  }
  assistantState.busy = true;
  renderMicBatchPanel();
  assistantMessage(
    `正在用已录入的 ${assistantState.micBatchCount} 段录音提取声纹，请稍候…`,
    "ok"
  );
  try {
    const result = await apiPost(
      "page/assistant/voiceprint/mic/finish",
      { token }
    );
    const count = Number(result?.clip_count) || assistantState.micBatchCount;
    resetMicBatchLocalState();
    assistantMessage(
      `已将 ${count} 段麦克风录音合并为声纹特征并保存在本机。` +
        "原始录音已从内存中丢弃。",
      "ok"
    );
    assistantState.formInitialized = false;
    await loadAssistantStatus(true);
  } catch (error) {
    const detail = friendlyError(error);
    assistantMessage("提取声纹失败：" + detail, "error");
    if (detail.includes("过期") || detail.includes("失效")) {
      resetMicBatchLocalState();
    } else {
      try {
        await loadAssistantStatus(false);
      } catch (_) {
        /* Keep the failure message if status refresh is temporarily unavailable. */
      }
    }
  } finally {
    assistantState.busy = false;
    renderMicBatchPanel();
  }
}

async function cancelMicBatch() {
  if (assistantState.busy) return;
  if (!assistantState.micBatchToken) return;
  if (
    !window.confirm(
      "确定放弃本次麦克风多段录入吗？内存中暂存的录音会立即丢弃，未保存的样本不会用于声纹。"
    )
  ) {
    return;
  }
  assistantState.busy = true;
  renderMicBatchPanel();
  try {
    await apiPost("page/assistant/voiceprint/mic/cancel", {
      token: assistantState.micBatchToken,
    });
    resetMicBatchLocalState();
    assistantMessage("已放弃本次麦克风录入，内存中的录音样本已丢弃。", "ok");
    try {
      await loadAssistantStatus(false);
    } catch (_) {
      /* The local discard message is still useful if status refresh fails. */
    }
  } catch (error) {
    assistantMessage("取消麦克风录入失败：" + friendlyError(error), "error");
  } finally {
    assistantState.busy = false;
    renderMicBatchPanel();
  }
}

function clearVoiceprintFileSelection(silent = false) {
  assistantState.voiceprintFiles = [];
  if (assistantState.voiceprintAudioUrl) {
    URL.revokeObjectURL(assistantState.voiceprintAudioUrl);
    assistantState.voiceprintAudioUrl = "";
  }
  const audio = $("assistant-voiceprint-preview-audio");
  if (audio) {
    audio.pause();
    audio.removeAttribute("src");
    audio.load();
  }
  if (!silent) {
    $("assistant-voiceprint-file-status").textContent =
      "已清空音频文件列表；没有保存任何音频文件。";
  }
  renderVoiceprintFiles();
}

async function pickVoiceprintFiles() {
  if (assistantState.busy) return;
  const status = $("assistant-voiceprint-file-status");
  assistantState.busy = true;
  renderVoiceprintFiles();
  status.textContent = "正在打开 Windows 多选文件窗口…请选择音频文件。";
  try {
    const initial = assistantState.voiceprintFiles.length
      ? String(assistantState.voiceprintFiles[0].path || "")
      : "";
    const started = await apiPost("page/assistant/voiceprint/files/pick", {
      initial_path: initial,
    });
    const requestId = started?.request_id;
    if (!requestId) throw new Error("未获取到文件选择请求");
    let result = null;
    for (let tick = 0; tick < 1200; tick += 1) {
      await new Promise((resolve) => setTimeout(resolve, 500));
      result = await apiPost("page/assistant/voiceprint/files/pick_status", {
        request_id: requestId,
      });
      if (result?.done) break;
    }
    if (!result?.done) throw new Error("等待文件选择结果超时");
    if (result.error) throw new Error(friendlyError(result.error));
    if (result.cancelled) {
      status.textContent = "已取消选择音频文件。";
      return;
    }
    const merged = assistantState.voiceprintFiles.slice();
    const known = new Set(
      merged.map((item) => String(item.path || "").toLowerCase())
    );
    for (const item of Array.isArray(result.files) ? result.files : []) {
      const key = String(item.path || "").toLowerCase();
      if (!key) continue;
      if (known.has(key)) {
        const index = merged.findIndex(
          (entry) => String(entry.path || "").toLowerCase() === key
        );
        if (index >= 0) merged[index] = item;
      } else {
        merged.push(item);
        known.add(key);
      }
    }
    if (merged.length > 8) {
      assistantMessage(
        "最多选择 8 条音频文件，请先移除一些再选择。",
        "error"
      );
      return;
    }
    assistantState.voiceprintFiles = merged;
    status.textContent =
      "已选择 " +
      merged.length +
      " 条音频文件。可点击「试听」确认；提取前不会保存音频。";
  } catch (error) {
    status.textContent = "选择音频文件失败：" + friendlyError(error);
  } finally {
    assistantState.busy = false;
    renderVoiceprintFiles();
  }
}

async function previewVoiceprintFile(path) {
  if (assistantState.busy || !path) return;
  const status = $("assistant-voiceprint-file-status");
  assistantState.busy = true;
  renderVoiceprintFiles();
  status.textContent = "正在准备试听（内存转码，不保存）…";
  try {
    const data = await apiPost("page/assistant/voiceprint/files/preview", {
      path,
    });
    const raw = atob(String(data.audio_base64 || ""));
    const bytes = new Uint8Array(raw.length);
    for (let index = 0; index < raw.length; index += 1) {
      bytes[index] = raw.charCodeAt(index);
    }
    const blob = new Blob([bytes], {
      type: String(data.mime || "audio/wav"),
    });
    if (assistantState.voiceprintAudioUrl) {
      URL.revokeObjectURL(assistantState.voiceprintAudioUrl);
    }
    assistantState.voiceprintAudioUrl = URL.createObjectURL(blob);
    const audio = $("assistant-voiceprint-preview-audio");
    audio.src = assistantState.voiceprintAudioUrl;
    audio.load();
    status.textContent = "正在试听（仅在内存中解码，不保存副本）。";
    try {
      await audio.play();
    } catch (_) {
      status.textContent =
        "音频已在播放器中准备好，请点击播放（不会保存副本）。";
    }
  } catch (error) {
    status.textContent = "试听音频失败：" + friendlyError(error);
  } finally {
    assistantState.busy = false;
    renderVoiceprintFiles();
  }
}

async function deleteVoiceprint() {
  if (assistantState.busy) return;
  if (assistantState.micBatchToken) {
    assistantMessage(
      "当前有尚未确认的多段麦克风录音。请先完成提取或取消本次录入，再删除声纹。",
      "error"
    );
    return;
  }
  if (!window.confirm("确定要删除本机保存的声纹吗？删除后将无法验证身份，需要重新授权录入。")) {
    return;
  }
  assistantState.busy = true;
  try {
    const data = await apiPost("page/assistant/voiceprint/delete", {});
    assistantMessage(data?.deleted ? "本地声纹已删除。" : "本机没有已保存的声纹。", "ok");
    assistantState.formInitialized = false;
    await loadAssistantStatus(true);
  } catch (error) {
    assistantMessage("删除声纹失败：" + friendlyError(error), "error");
  } finally {
    assistantState.busy = false;
  }
}

function stopVerifyWarningTimer() {
  if (assistantState.verifyConsentTimer) {
    clearInterval(assistantState.verifyConsentTimer);
    assistantState.verifyConsentTimer = null;
  }
}

function cancelVerifyWarning() {
  stopVerifyWarningTimer();
  assistantState.verifyConsentToken = "";
  assistantState.verifyConsentDeadline = 0;
  $("assistant-verify-after-wake").checked = true;
  $("assistant-verify-disable-backdrop").classList.add("hidden");
  assistantMessage("已取消关闭，唤醒后声纹复核保持开启。");
}

function updateVerifyWarningCountdown() {
  const confirm = $("assistant-verify-disable-confirm");
  const left = Math.max(
    0,
    Math.ceil((assistantState.verifyConsentDeadline - Date.now()) / 1000)
  );
  const ready =
    assistantState.verifyConsentDeadline > 0 &&
    Date.now() >= assistantState.verifyConsentDeadline;
  confirm.disabled = !ready;
  confirm.textContent = ready
    ? "我已了解风险，确认关闭"
    : `请阅读并等待（${left} 秒后才可确认）`;
  $("assistant-verify-disable-countdown").textContent = ready
    ? "倒计时结束。确认后还需点击「保存语音助手设置」才会生效。"
    : "倒计时结束前无法确认。您可以随时取消，保持开启。";
  if (ready && assistantState.verifyConsentTimer) {
    stopVerifyWarningTimer();
  }
}

async function openVerifyWarning() {
  if (assistantState.busy) {
    $("assistant-verify-after-wake").checked = true;
    return;
  }
  assistantState.busy = true;
  try {
    const data = await apiPost(
      "page/assistant/verify_after_wake/consent",
      {}
    );
    assistantState.verifyConsentToken = String(data.token || "");
    const seconds = Number(data.wait_seconds || 5);
    assistantState.verifyConsentDeadline = Date.now() + seconds * 1000 + 300;
    $("assistant-verify-disable-backdrop").classList.remove("hidden");
    updateVerifyWarningCountdown();
    stopVerifyWarningTimer();
    assistantState.verifyConsentTimer = setInterval(
      updateVerifyWarningCountdown,
      150
    );
  } catch (error) {
    $("assistant-verify-after-wake").checked = true;
    assistantMessage("无法打开风险警示：" + friendlyError(error), "error");
  } finally {
    assistantState.busy = false;
  }
}

function confirmVerifyWarning() {
  if (
    !assistantState.verifyConsentToken ||
    Date.now() < assistantState.verifyConsentDeadline
  ) {
    return;
  }
  stopVerifyWarningTimer();
  assistantState.verifyConsentDeadline = 0;
  $("assistant-verify-after-wake").checked = false;
  $("assistant-verify-disable-backdrop").classList.add("hidden");
  assistantMessage(
    "已确认关闭。请点击「保存语音助手设置」使设置生效。",
    "ok"
  );
}

async function exportErrorReport() {
  if (assistantState.busy) return;
  assistantState.busy = true;
  try {
    const report = await apiGet("page/assistant/report");
    const content = JSON.stringify(report, null, 2);
    const stamp = new Date().toISOString().replace(/[:.]/g, "-");
    const blob = new Blob([content], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = `voice-assistant-error-report-${stamp}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
    assistantMessage(
      "错误报告已导出；报告不包含音频、转写文本、声纹数据或相似度分数。",
      "ok"
    );
  } catch (error) {
    assistantMessage("导出错误报告失败：" + friendlyError(error), "error");
  } finally {
    assistantState.busy = false;
  }
}

async function initAssistantConsole() {
  if (!bridge || typeof bridge.ready !== "function") return;
  try {
    await bridge.ready();
    $("assistant-save").addEventListener("click", saveAssistantSettings);
    $("assistant-route-add").addEventListener("click", () => {
      const container = $("assistant-wake-routes");
      const empty = container.querySelector(".assistant-wake-route-empty");
      if (empty) empty.remove();
      const row = makeWakeRouteRow(
        {},
        assistantState.instanceChoices || []
      );
      container.appendChild(row);
      const input = row.querySelector(".assistant-route-word");
      if (input) input.focus();
    });
    $("assistant-enroll").addEventListener("click", () => {
      void openConsentDialog("microphone");
    });
    $("assistant-mic-batch-continue").addEventListener("click", () => {
      void continueMicBatch();
    });
    $("assistant-mic-batch-finish").addEventListener("click", () => {
      void finishMicBatch();
    });
    $("assistant-mic-batch-cancel").addEventListener("click", () => {
      void cancelMicBatch();
    });
    $("assistant-voiceprint-files-pick").addEventListener("click", () => {
      void pickVoiceprintFiles();
    });
    $("assistant-voiceprint-files-clear").addEventListener("click", () => {
      clearVoiceprintFileSelection(false);
    });
    $("assistant-voiceprint-files-enroll").addEventListener("click", () => {
      void openConsentDialog("files");
    });
    $("assistant-retry-enroll").addEventListener(
      "click",
      retryVoiceprintEnrollment
    );
    $("assistant-delete").addEventListener("click", deleteVoiceprint);
    $("assistant-report").addEventListener("click", exportErrorReport);
    $("assistant-microphone-use-mode").addEventListener(
      "change",
      updateMicrophoneUseModeVisibility
    );
    $("assistant-window-pick-blacklist").addEventListener("click", () => {
      void openWindowPicker("blacklist");
    });
    $("assistant-window-pick-whitelist").addEventListener("click", () => {
      void openWindowPicker("whitelist");
    });
    $("assistant-window-picker-refresh").addEventListener("click", () => {
      void refreshWindowPicker();
    });
    $("assistant-window-picker-cancel").addEventListener(
      "click",
      closeWindowPicker
    );
    $("assistant-window-picker-add").addEventListener(
      "click",
      addWindowPickerSelections
    );
    $("assistant-window-picker-backdrop").addEventListener(
      "click",
      (event) => {
        if (event.target === $("assistant-window-picker-backdrop")) {
          closeWindowPicker();
        }
      }
    );
    $("assistant-verify-after-wake").addEventListener("change", () => {
      const checkbox = $("assistant-verify-after-wake");
      if (checkbox.checked) {
        assistantState.verifyConsentToken = "";
        return;
      }
      // Keep the checkbox on until the warning countdown is confirmed.
      checkbox.checked = true;
      void openVerifyWarning();
    });
    $("assistant-verify-disable-cancel").addEventListener(
      "click",
      cancelVerifyWarning
    );
    $("assistant-verify-disable-confirm").addEventListener(
      "click",
      confirmVerifyWarning
    );
    $("assistant-verify-disable-backdrop").addEventListener(
      "click",
      (event) => {
        if (event.target === $("assistant-verify-disable-backdrop")) {
          cancelVerifyWarning();
        }
      }
    );
    $("assistant-consent-cancel").addEventListener("click", closeConsentDialog);
    $("assistant-consent-confirm").addEventListener(
      "click",
      confirmConsentAndRecord
    );
    $("assistant-consent-backdrop").addEventListener("click", (event) => {
      if (event.target === $("assistant-consent-backdrop")) {
        closeConsentDialog();
      }
    });
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      if (
        !$("assistant-window-picker-backdrop").classList.contains("hidden")
      ) {
        closeWindowPicker();
        return;
      }
      if (
        !$("assistant-verify-disable-backdrop").classList.contains("hidden")
      ) {
        cancelVerifyWarning();
        return;
      }
      if (!$("assistant-consent-backdrop").classList.contains("hidden")) {
        closeConsentDialog();
      }
    });
    await loadAssistantStatus(true);
    await loadSttPrivacyBanner();
    setInterval(async () => {
      try {
        if (!assistantState.busy) await loadAssistantStatus(false);
      } catch (_) {
        /* Keep the page usable if a reload is in progress. */
      }
    }, 1800);
    setInterval(loadSttPrivacyBanner, 3000);
  } catch (error) {
    assistantMessage("加载语音助手状态失败：" + friendlyError(error), "error");
  }
}

initAssistantConsole();
