/* Desktop voice-assistant status and the explicit voiceprint-consent flow. */

const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const $ = (id) => document.getElementById(id);

const assistantState = {
  formInitialized: false,
  busy: false,
  consentToken: "",
  consentDeadline: 0,
  consentTimer: null,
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

function stateName(data) {
  const state = String(data.state || "");
  if (!data.enabled && state === "disabled") return "未启用";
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

function renderAssistantStatus(data, resetForm = false) {
  const enabled = Boolean(data.enabled);
  const enrolled = Boolean(data.voiceprint_enrolled);
  const state = String(data.state || "");
  const pill = $("assistant-state-pill");
  if (pill) {
    pill.textContent = stateName(data);
    pill.className = "pill" + (state === "error" ? " error" : "");
  }
  if (resetForm || !assistantState.formInitialized) {
    $("assistant-enabled").checked = enabled;
    $("assistant-memory").checked = Boolean(data.memory_enabled);
    $("assistant-tools").checked = Boolean(data.tools_enabled);
    $("assistant-wake-word").value = String(data.wake_word || "");
    $("assistant-input-device").value = String(data.input_device || "");
    $("assistant-output-device").value = String(data.output_device || "");
    assistantState.formInitialized = true;
  }
  const hint = $("assistant-wake-hint");
  if (hint) hint.textContent = String(data.wake_word_warning || "");
  const lines = [
    "本地声纹：" + (enrolled ? "已登记" : "未登记"),
    "声纹模型：" + (data.voiceprint_model_ready ? "已就绪" : "未找到"),
    "追问窗口：" + Number(data.follow_up_seconds || 0).toFixed(0) + " 秒",
  ];
  if (data.follow_up_seconds) {
    lines.push(
      "唤醒词验证通过后才进入待命；回答后 " +
        Number(data.follow_up_seconds || 0).toFixed(0) +
        " 秒内每句仍重新验证声纹。"
    );
  }
  if (enabled && !enrolled) lines.push("请先授权并录入声纹。");
  if (data.memory_enabled && !data.memory_available) {
    lines.push("长期记忆写入需要主人私聊会话上下文，暂时不可用。");
  }
  if (data.tools_enabled) {
    if (data.tools_active) {
      const names = Array.isArray(data.tool_names)
        ? data.tool_names.map((name) => String(name))
        : [];
      const shown = names.slice(0, 12).join("、");
      lines.push(
        `工具调用：已开启（${Number(data.tool_count) || names.length} 个工具）` +
          (shown ? "：" + shown + (names.length > 12 ? "…" : "") : "")
      );
    } else {
      lines.push(
        "工具调用：" +
          (data.tool_error || "已开启，但没有可用的 AstrBot 工具。")
      );
    }
  } else {
    lines.push("工具调用：关闭");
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
    "会先弹出授权提示，等待 " + wait + " 秒后确认，再录制 " + enroll + " 秒。";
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
  assistantState.busy = true;
  assistantMessage("正在保存…");
  try {
    const wakeWord = $("assistant-wake-word").value.trim();
    if (wakeWord.length < 2 || wakeWord.length > 10) {
      assistantMessage("唤醒词长度必须为 2～10 个字。", "error");
      return;
    }
    const data = await apiPost("page/assistant/save", {
      enabled: $("assistant-enabled").checked,
      wake_word: wakeWord,
      memory_enabled: $("assistant-memory").checked,
      enable_tools: $("assistant-tools").checked,
      input_device: $("assistant-input-device").value.trim(),
      output_device: $("assistant-output-device").value.trim(),
    });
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
  $("assistant-consent-backdrop").classList.add("hidden");
}

function updateConsentCountdown() {
  const confirm = $("assistant-consent-confirm");
  const left = Math.max(
    0,
    Math.ceil((assistantState.consentDeadline - Date.now()) / 1000)
  );
  const ready = assistantState.consentDeadline > 0 && Date.now() >= assistantState.consentDeadline;
  confirm.disabled = !ready || assistantState.busy;
  confirm.textContent = ready
    ? "已阅读并同意，授权录入声纹"
    : `请阅读并等待（${left} 秒后可确认）`;
  $("assistant-consent-countdown").textContent = ready
    ? "倒计时结束，确认后才开始录制。"
    : "倒计时结束前无法确认。您可以随时取消，取消不会开始录音。";
  if (ready && assistantState.consentTimer) {
    stopConsentTimer();
  }
}

async function openConsentDialog() {
  if (assistantState.busy) return;
  assistantState.busy = true;
  try {
    const data = await apiPost("page/assistant/voiceprint/consent", {});
    assistantState.consentToken = String(data.token || "");
    const seconds = Number(data.wait_seconds || 10);
    // A small extra buffer avoids a one-millisecond deadline race with the
    // server-side monotonic-clock check after the POST returns.
    assistantState.consentDeadline = Date.now() + seconds * 1000 + 300;
    $("assistant-consent-backdrop").classList.remove("hidden");
    updateConsentCountdown();
    stopConsentTimer();
    assistantState.consentTimer = setInterval(updateConsentCountdown, 150);
  } catch (error) {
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
  assistantState.busy = true;
  const confirm = $("assistant-consent-confirm");
  confirm.disabled = true;
  confirm.textContent = "正在授权并录制声纹…";
  $("assistant-consent-countdown").textContent =
    "请现在说话，录制约 5 秒；原始录音会在提取声纹后立即丢弃。";
  stopConsentTimer();
  try {
    await apiPost("page/assistant/voiceprint/enroll", { token });
    closeConsentDialog();
    assistantMessage("声纹特征已保存在本机。", "ok");
    assistantState.formInitialized = false;
    await loadAssistantStatus(true);
  } catch (error) {
    closeConsentDialog();
    assistantMessage("声纹录入失败：" + friendlyError(error), "error");
  } finally {
    assistantState.busy = false;
  }
}

async function deleteVoiceprint() {
  if (assistantState.busy) return;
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
    $("assistant-enroll").addEventListener("click", openConsentDialog);
    $("assistant-delete").addEventListener("click", deleteVoiceprint);
    $("assistant-report").addEventListener("click", exportErrorReport);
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
      if (
        event.key === "Escape" &&
        !$("assistant-consent-backdrop").classList.contains("hidden")
      ) {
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
