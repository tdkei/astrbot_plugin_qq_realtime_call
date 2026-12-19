/* QQ real-time call console. Uses the AstrBot plugin-view bridge (never fetch). */

const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const $ = (id) => document.getElementById(id);
const state = {
  profiles: [],
  emotions: [],
  defaultProfiles: "",
  weights: { gpt: [], sovits: [] },
  status: null,
  previewUrl: null,
  referenceUrl: null,
  edit: null,
  editSourceUrl: null,
  savedSnapshot: "",
  dirty: false,
  importCandidates: [],
  importData: null,
  importPaths: { audio_dir: "", all_txt_path: "", search: "" },
  importTargets: [],
  pollBusy: false,
  logsBusy: false,
  lastLogSignature: "",
  logSearchTimer: null,
};

const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
const clone = (value) => JSON.parse(JSON.stringify(value));
const basename = (value) => String(value || "").split(/[\\/]/).pop() || "";
const splitList = (value) =>
  String(value || "").split(/[,\n，、;；]+/).map((v) => v.trim()).filter(Boolean);
const key = (value) => String(value ?? "").trim().replace(/\s+/g, "").toLowerCase();

function showBanner(message) {
  const el = $("banner");
  el.textContent = String(message || "");
  el.classList.toggle("hidden", !message);
}

function setConnection(text, kind = "") {
  const el = $("connection");
  el.textContent = text;
  el.className = "pill" + (kind ? " " + kind : "");
}

function setSaveStatus(message, kind = "") {
  for (const id of ["save-status", "emotion-save-status"]) {
    const el = $(id);
    if (!el) continue;
    el.textContent = message || "";
    el.className = "save-status" + (kind ? " " + kind : "");
  }
}

function saveStateSnapshot() {
  const defaultField = $("default-profiles");
  return JSON.stringify({
    profiles: state.profiles,
    emotions: state.emotions,
    default_profiles: defaultField ? defaultField.value.trim() : state.defaultProfiles,
  });
}

function isDirty() {
  return Boolean(state.savedSnapshot) && saveStateSnapshot() !== state.savedSnapshot;
}

function updateDirtyIndicator() {
  const dirty = isDirty();
  state.dirty = dirty;
  const button = $("floating-save");
  if (button) button.classList.toggle("dirty", dirty);
  const hint = $("unsaved-hint");
  if (hint) hint.classList.toggle("hidden", !dirty);
}

function friendlyError(error) {
  if (!error) return "未知错误";
  if (typeof error === "string") return error;
  if (error.message) return String(error.message);
  try { return JSON.stringify(error); } catch { return "请求失败"; }
}

async function apiGet(path, params) {
  return bridge.apiGet(path, params);
}

async function apiPost(path, body) {
  return bridge.apiPost(path, body);
}

function normalizeRef(raw) {
  return {
    __template_key: "emotion",
    name: String(raw?.name ?? ""),
    match_instances: Array.isArray(raw?.match_instances)
      ? raw.match_instances.map((v) => String(v).trim()).filter(Boolean)
      : splitList(raw?.match_instances),
    keywords: Array.isArray(raw?.keywords) ? raw.keywords.map(String) : splitList(raw?.keywords),
    ref_audio_path: String(raw?.ref_audio_path ?? ""),
    prompt_text: String(raw?.prompt_text ?? ""),
    prompt_lang: String(raw?.prompt_lang ?? "ja") || "ja",
    speed_factor: Number.isFinite(Number(raw?.speed_factor)) ? Number(raw?.speed_factor) : 1.0,
  };
}

function normalizeProfile(raw) {
  return {
    __template_key: "profile",
    id: String(raw?.id ?? ""),
    name: String(raw?.name ?? ""),
    match_self_id: Array.isArray(raw?.match_self_id) ? raw.match_self_id.map(String) : splitList(raw?.match_self_id),
    match_persona: Array.isArray(raw?.match_persona) ? raw.match_persona.map(String) : splitList(raw?.match_persona),
    gpt_weights_path: String(raw?.gpt_weights_path ?? ""),
    sovits_weights_path: String(raw?.sovits_weights_path ?? ""),
  };
}

function blankProfile() {
  let number = state.profiles.length + 1;
  let id = `profile-${number}`;
  while (state.profiles.some((p) => String(p.id).toLowerCase() === id.toLowerCase())) {
    number += 1;
    id = `profile-${number}`;
  }
  return normalizeProfile({ id, name: `新实例 ${number}` });
}

function profileLabel(profile) {
  const id = String(profile?.id ?? "");
  const name = String(profile?.name ?? "");
  if (id && name) return `${id} · ${name}`;
  return id || name || "未命名实例";
}

function instanceLabel(instanceId) {
  const found = state.profiles.find((profile) => key(profile.id) === key(instanceId));
  return found ? profileLabel(found) : String(instanceId);
}

function emotionSummary(ref) {
  const ids = Array.isArray(ref?.match_instances) ? ref.match_instances : [];
  const label = ids.length ? ids.map(instanceLabel).join("、") : "所有实例";
  return `${ref?.name || "未命名情绪"} · 匹配实例：${label}`;
}

function emotionShortMatches(ref) {
  const ids = Array.isArray(ref?.match_instances) ? ref.match_instances : [];
  return ids.length ? ids.join("、") : "所有实例";
}

function emotionAppliesTo(ref, profile) {
  const ids = Array.isArray(ref?.match_instances) ? ref.match_instances : [];
  if (!ids.length) return true;
  if (!profile) return false;
  const profileKeys = new Set(
    [profile.id, profile.name, ...(Array.isArray(profile.match_self_id) ? profile.match_self_id : [])]
      .filter(Boolean)
      .map(key)
  );
  return ids.some((value) => profileKeys.has(key(value)));
}

function applicableEmotions(profile) {
  return state.emotions.filter((ref) => emotionAppliesTo(ref, profile));
}

function optionMarkup(values, selected) {
  const list = [...values];
  if (selected && !list.includes(selected)) list.push(selected);
  return list.map((value) =>
    `<option value="${esc(value)}"${String(value) === String(selected) ? " selected" : ""}>${esc(value)}</option>`
  ).join("");
}

function emotionInstanceCheckboxes(ref, ei) {
  if (!state.profiles.length) {
    return `<span class="hint">还没有 profile；不选匹配实例时对所有实例通用。</span>`;
  }
  const selected = new Set((ref.match_instances || []).map(key));
  const known = new Set(state.profiles.map((profile) => key(profile.id)));
  const orphaned = (ref.match_instances || []).filter((id) => !known.has(key(id)));
  const boxes = state.profiles.map((profile) => {
    const isChecked = selected.has(key(profile.id));
    return `<label class="instance-check"><input type="checkbox" data-ei="${ei}" data-emotion-instance value="${esc(profile.id)}"${isChecked ? " checked" : ""}> ${esc(profileLabel(profile))}</label>`;
  }).join("");
  const orphanNote = orphaned.length
    ? `<span class="hint" style="color:var(--danger)">未匹配到已有实例：${esc(orphaned.join("、"))}</span>`
    : "";
  return boxes + orphanNote;
}

function emotionCard(ref, ei) {
  const langs = optionMarkup(["ja", "zh", "en", "ko"], ref.prompt_lang || "ja");
  return `
    <article class="emotion-card" data-emotion-index="${ei}">
      <div class="emotion-card-head">
        <div class="emotion-title">#${ei + 1} ${esc(emotionSummary(ref))}</div>
        <div class="profile-toolbar">
          <button type="button" class="small" data-action="play-reference" data-ei="${ei}">试听参考音</button>
          <button type="button" class="small" data-action="edit-reference" data-ei="${ei}">编辑音频</button>
          <button type="button" class="small danger" data-action="delete-emotion" data-ei="${ei}">删除</button>
        </div>
      </div>
      <div class="emotion-fields">
        <label class="field"><span>情绪名</span><input data-ei="${ei}" data-efield="name" value="${esc(ref.name)}" placeholder="开心 / default" aria-label="情绪名"></label>
        <label class="field"><span>情绪关键词（逗号分隔）</span><input data-ei="${ei}" data-efield="keywords" value="${esc((ref.keywords || []).join(", "))}" placeholder="哈哈, 太棒了" aria-label="情绪关键词"></label>
        <label class="field"><span>语速倍数</span><input data-ei="${ei}" data-efield="speed_factor" type="number" min="0.1" max="5" step="0.05" value="${esc(ref.speed_factor)}" aria-label="语速倍数"></label>
        <label class="field"><span>参考文本语言</span><select data-ei="${ei}" data-efield="prompt_lang" aria-label="参考文本语言">${langs}</select></label>
        <div class="field field-wide"><span>参考音频路径（通过 Windows 文件选择窗口选择，时长必须 3~10 秒）</span><span class="field-row">
          <input data-ei="${ei}" data-efield="ref_audio_path" value="${esc(ref.ref_audio_path)}" placeholder="点击右侧“选择文件…”按钮选择" readonly aria-label="参考音频路径">
          <button type="button" class="small" data-action="choose-reference-file" data-ei="${ei}">选择文件…</button></span></div>
        <label class="field field-wide"><span>参考文本 prompt_text</span><textarea data-ei="${ei}" data-efield="prompt_text" placeholder="参考音频原文本" aria-label="参考文本">${esc(ref.prompt_text)}</textarea></label>
      </div>
      <fieldset class="instance-picker">
        <legend>匹配实例（可多选；不选 = 所有实例通用）</legend>
        <div class="instance-options" data-instance-options="${ei}">${emotionInstanceCheckboxes(ref, ei)}</div>
      </fieldset>
    </article>`;
}

function renderEmotions() {
  const host = $("emotion-list");
  if (!state.emotions.length) {
    host.innerHTML = `<div class="empty">还没有情绪参考音频。点击右上角“添加情绪参考音频”，或用“从目录导入”。</div>`;
  } else {
    host.innerHTML = state.emotions.map((ref, ei) => emotionCard(ref, ei)).join("");
  }
}

function updateEmotionTitle(ei) {
  const card = document.querySelector(`.emotion-card[data-emotion-index="${ei}"]`);
  const ref = state.emotions[ei];
  if (card && ref) {
    const title = card.querySelector(".emotion-title");
    if (title) title.textContent = `#${ei + 1} ${emotionSummary(ref)}`;
  }
}

function refreshEmotionPickers() {
  for (let ei = 0; ei < state.emotions.length; ei += 1) {
    const card = document.querySelector(`.emotion-card[data-emotion-index="${ei}"]`);
    if (!card) continue;
    const options = card.querySelector(`[data-instance-options="${ei}"]`);
    if (options) options.innerHTML = emotionInstanceCheckboxes(state.emotions[ei], ei);
    updateEmotionTitle(ei);
  }
}

function updateProfileTitle(pi) {
  const card = document.querySelector(`.profile-card[data-profile-index="${pi}"]`);
  const profile = state.profiles[pi];
  if (card && profile) {
    const title = card.querySelector(".profile-title");
    if (title) title.textContent = `#${pi + 1} ${profile.name || profile.id || "未命名 profile"}`;
  }
}

function retargetProfileId(previousId, nextId) {
  if (!previousId || !nextId || key(previousId) === key(nextId)) return;
  const previousKey = key(previousId);
  for (const ref of state.emotions) {
    const oldList = Array.isArray(ref.match_instances) ? ref.match_instances : [];
    let changed = false;
    const mapped = [];
    const seen = new Set();
    for (const instanceId of oldList) {
      let value = instanceId;
      if (key(instanceId) === previousKey) {
        value = nextId;
        changed = true;
      }
      if (!seen.has(key(value))) {
        seen.add(key(value));
        mapped.push(value);
      }
    }
    if (changed) ref.match_instances = mapped;
  }
}

function profileCard(profile, pi) {
  return `
    <article class="profile-card" data-profile-index="${pi}">
      <div class="profile-card-head">
        <div class="profile-title">#${pi + 1} ${esc(profile.name || profile.id || "未命名 profile")}</div>
        <div class="profile-toolbar">
          <button type="button" class="small" data-action="duplicate-profile" data-pi="${pi}">复制</button>
          <button type="button" class="small danger" data-action="delete-profile" data-pi="${pi}">删除</button>
        </div>
      </div>
      <div class="profile-fields">
        <label class="field"><span>Profile ID（必填，唯一）</span><input data-pi="${pi}" data-field="id" data-prev-id="${esc(profile.id)}" value="${esc(profile.id)}" placeholder="assistant_a"></label>
        <label class="field"><span>显示名（WebUI）</span><input data-pi="${pi}" data-field="name" value="${esc(profile.name)}" placeholder="示例助手A"></label>
        <label class="field"><span>match_self_id（逗号分隔）</span><input data-pi="${pi}" data-field="match_self_id" value="${esc((profile.match_self_id || []).join(", "))}" placeholder="100000001"></label>
        <label class="field"><span>match_persona（逗号分隔）</span><input data-pi="${pi}" data-field="match_persona" value="${esc((profile.match_persona || []).join(", "))}" placeholder="示例助手A"></label>
        <label class="field"><span>GPT 权重路径</span><span class="field-row">
          <input data-pi="${pi}" data-field="gpt_weights_path" value="${esc(profile.gpt_weights_path)}" placeholder="path/to/gpt_weights/*.ckpt">
          <button type="button" class="small" data-action="browse-weight" data-kind="gpt" data-pi="${pi}">浏览</button></span></label>
        <label class="field"><span>SoVITS 权重路径</span><span class="field-row">
          <input data-pi="${pi}" data-field="sovits_weights_path" value="${esc(profile.sovits_weights_path)}" placeholder="path/to/sovits_weights/*.pth">
          <button type="button" class="small" data-action="browse-weight" data-kind="sovits" data-pi="${pi}">浏览</button></span></label>
      </div>
    </article>`;
}

function renderProfiles() {
  const host = $("profile-list");
  if (!state.profiles.length) {
    host.innerHTML = `<div class="empty">还没有 profile。点击右上角“新增 profile”开始配置。</div>`;
  } else {
    host.innerHTML = state.profiles.map((profile, pi) => profileCard(profile, pi)).join("");
  }
  renderPreviewOptions();
}

function renderPreviewOptions() {
  const profileSelect = $("preview-profile");
  const previousProfile = profileSelect.value;
  if (!state.profiles.length) {
    profileSelect.innerHTML = `<option value="">暂无 profile</option>`;
    $("preview-emotion").innerHTML = `<option value="">无</option>`;
    $("preview-button").disabled = true;
    return;
  }
  $("preview-button").disabled = false;
  profileSelect.innerHTML = state.profiles.map((profile, pi) =>
    `<option value="${pi}">${esc(profile.name || profile.id || `profile ${pi + 1}`)}</option>`
  ).join("");
  if (previousProfile !== "" && Number(previousProfile) < state.profiles.length) {
    profileSelect.value = previousProfile;
  }
  populateEmotionOptions();
}

function populateEmotionOptions() {
  const pi = Number($("preview-profile").value);
  const emotionSelect = $("preview-emotion");
  const previous = emotionSelect.value;
  const profile = state.profiles[pi];
  const refs = applicableEmotions(profile);
  if (!refs.length) {
    emotionSelect.innerHTML = `<option value="">默认（Provider）</option>`;
    return;
  }
  emotionSelect.innerHTML = refs.map((ref, ri) =>
    `<option value="${esc(ref.name)}">${esc(ref.name || `情绪 ${ri + 1}`)}</option>`
  ).join("");
  if ([...emotionSelect.options].some((option) => option.value === previous)) {
    emotionSelect.value = previous;
  } else if ([...emotionSelect.options].some((option) => option.value.toLowerCase() === "default" || option.value === "默认")) {
    emotionSelect.value = [...emotionSelect.options].find((option) =>
      option.value.toLowerCase() === "default" || option.value === "默认"
    ).value;
  }
}

function findProfile(pi) {
  return Number.isInteger(pi) ? state.profiles[pi] : null;
}

function findEmotion(ei) {
  return Number.isInteger(ei) ? state.emotions[ei] : null;
}

function onProfileInput(event) {
  const target = event.target;
  const pi = Number(target.dataset.pi);
  const profile = findProfile(pi);
  if (!profile || !target.dataset.field) return;
  const field = target.dataset.field;
  if (field === "match_self_id" || field === "match_persona") {
    profile[field] = splitList(target.value);
  } else if (field === "id") {
    const previous = String(target.dataset.prevId ?? "");
    const next = target.value;
    if (next && previous && key(previous) !== key(next)) {
      retargetProfileId(previous, next);
      target.dataset.prevId = next;
    } else if (next && !previous) {
      target.dataset.prevId = next;
    }
    profile.id = next;
  } else {
    profile[field] = target.value;
  }
  if (field === "name" || field === "id") {
    updateProfileTitle(pi);
    refreshEmotionPickers();
    renderPreviewOptions();
  }
}

function duplicateProfile(pi) {
  const source = state.profiles[pi];
  if (!source) return;
  const copy = clone(source);
  let base = `${source.id || "profile"}-copy`;
  let id = base;
  let n = 2;
  while (state.profiles.some((p) => String(p.id).toLowerCase() === id.toLowerCase())) {
    id = `${base}-${n++}`;
  }
  copy.id = id;
  copy.name = `${source.name || source.id || "profile"} 副本`;
  state.profiles.splice(pi + 1, 0, normalizeProfile(copy));
  renderProfiles();
  refreshEmotionPickers();
}

function deleteProfile(pi) {
  const source = findProfile(pi);
  if (!source) return;
  const removedId = source.id;
  state.profiles.splice(pi, 1);
  if (removedId) {
    for (const ref of state.emotions) {
      ref.match_instances = (ref.match_instances || []).filter((id) => key(id) !== key(removedId));
    }
    setSaveStatus(`已删除 profile「${removedId}」，相关情绪参考音频的匹配实例已同步更新。`);
  }
  renderProfiles();
  renderEmotions();
}

function addEmotion() {
  state.emotions.push(normalizeRef({
    name: "新情绪",
    keywords: [],
    prompt_lang: "ja",
    speed_factor: 1.0,
    match_instances: [],
  }));
  renderEmotions();
  renderPreviewOptions();
}

function deleteEmotion(ei) {
  if (!findEmotion(ei)) return;
  state.emotions.splice(ei, 1);
  renderEmotions();
  renderPreviewOptions();
  setSaveStatus("已删除一条情绪参考音频。确认后点击右下角“保存”生效。");
}

async function playReferenceAudio(ei) {
  const ref = findEmotion(ei);
  if (!ref) return;
  const status = $("reference-status");
  const audio = $("reference-audio");
  status.textContent = "读取参考音频…";
  try {
    const data = await apiPost("page/reference_audio", { index: ei, path: ref.ref_audio_path });
    const raw = atob(data.audio_base64 || "");
    const bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
    const blob = new Blob([bytes], { type: data.mime || "audio/wav" });
    if (state.referenceUrl) URL.revokeObjectURL(state.referenceUrl);
    state.referenceUrl = URL.createObjectURL(blob);
    audio.src = state.referenceUrl;
    audio.load();
    try { await audio.play(); } catch (_) { /* controls remain available */ }
    const duration = Number(data.duration_seconds);
    const durationText = Number.isFinite(duration) && duration > 0
      ? `时长 ${duration.toFixed(2)} 秒`
      : "时长未知";
    const limitText = data.duration_ok === false ? " · 不符合 3~10 秒限制" : "";
    const errorText = data.duration_ok === false && data.duration_error
      ? `（${data.duration_error}）`
      : "";
    status.textContent = `参考音频：${data.emotion || ref.name || "未命名"} · ${durationText}${limitText}${errorText}，共 ${data.bytes || bytes.length} 字节。`;
  } catch (error) {
    status.textContent = `参考音频试听失败：${friendlyError(error)}（若条目刚修改，请先点击右下角“保存”）`;
  }
}

async function chooseReferenceFile(ei) {
  const ref = findEmotion(ei);
  if (!ref) return;
  const status = $("reference-status");
  status.textContent = "正在打开 Windows 文件选择窗口…请在弹出的窗口中选择音频文件。";
  try {
    const started = await apiPost("page/reference_pick_file", {
      initial_path: ref.ref_audio_path || "",
    });
    const requestId = started?.request_id;
    if (!requestId) throw new Error("未获取到文件选择请求");
    for (let tick = 0; tick < 1200; tick += 1) {
      await new Promise((resolve) => setTimeout(resolve, 500));
      const result = await apiPost("page/reference_pick_status", {
        request_id: requestId,
      });
      if (!result.done) continue;
      if (result.error) throw new Error(result.error);
      if (result.cancelled) {
        status.textContent = "已取消选择参考音频。";
        return;
      }
      const target = findEmotion(ei);
      if (!target) return;
      target.ref_audio_path = String(result.path || "");
      const input = document.querySelector(`.emotion-card[data-emotion-index="${ei}"] input[data-efield="ref_audio_path"]`);
      if (input) input.value = target.ref_audio_path;
      const duration = Number(result.duration_seconds);
      const durationText = Number.isFinite(duration) && duration > 0
        ? `时长 ${duration.toFixed(2)} 秒`
        : "无法读取音频时长";
      const limitText = result.duration_ok === false ? " · 不符合 3~10 秒限制" : "";
      const errorText = result.duration_ok === false && result.duration_error
        ? `（${result.duration_error}）`
        : "";
      status.textContent = `已选择 ${result.filename || basename(target.ref_audio_path)} · ${durationText}${limitText}${errorText}。${result.duration_ok === false ? "可点击“编辑音频”裁剪到 3~10 秒。" : "确认后请点击右下角“保存”。"}`;
      setSaveStatus("参考音频路径已通过 Windows 文件窗口选择。确认后点击右下角“保存”生效。");
      return;
    }
    throw new Error("等待文件选择结果超时");
  } catch (error) {
    status.textContent = `选择参考音频失败：${friendlyError(error)}`;
  }
}

function formatDb(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(1) : "-100.0";
}

function waveformMarkup(nodes) {
  return (nodes || []).map((node) => {
    const db = Number(node.rms_dbfs);
    const safeDb = Number.isFinite(db) ? db : -100;
    const percent = Math.max(4, Math.min(100, ((safeDb + 60) / 60) * 100));
    const color = safeDb > -12 ? "#dc2626" : safeDb > -30 ? "#2563eb" : "#94a3b8";
    const start = Number(node.start || 0);
    const startText = start.toFixed(2);
    const endText = Number(node.end || 0).toFixed(2);
    return `<button type="button" class="wave-bar" data-node-start="${start}" title="节点 ${Number(node.index) + 1} · ${startText}–${endText} 秒 · RMS ${formatDb(node.rms_dbfs)} dBFS · 峰值 ${formatDb(node.peak_dbfs)} dBFS" aria-label="跳到 ${startText} 秒" style="height:${percent.toFixed(1)}%;background:${color}"></button>`;
  }).join("");
}

function waveformTableMarkup(nodes) {
  const rows = (nodes || []).map((node) =>
    `<tr><td>${Number(node.index) + 1}</td><td>${Number(node.start || 0).toFixed(2)}–${Number(node.end || 0).toFixed(2)} 秒</td><td>${formatDb(node.rms_dbfs)}</td><td>${formatDb(node.peak_dbfs)}</td></tr>`
  ).join("");
  return `<details class="wave-details"><summary>查看各节点音量数值（RMS/峰值 dBFS）</summary><div class="wave-table-wrap"><table class="wave-value-table"><thead><tr><th>节点</th><th>起止时间</th><th>RMS dBFS</th><th>峰值 dBFS</th></tr></thead><tbody>${rows}</tbody></table></div></details>`;
}

function setAudioFromBase64(audio, base64, mime, urlKey) {
  const raw = atob(base64 || "");
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
  const blob = new Blob([bytes], { type: mime || "audio/wav" });
  if (state[urlKey]) URL.revokeObjectURL(state[urlKey]);
  state[urlKey] = URL.createObjectURL(blob);
  audio.src = state[urlKey];
  audio.load();
  return blob;
}

function setEditAudioSource(edit) {
  const audio = $("edit-audio");
  if (!audio) return;
  setAudioFromBase64(audio, edit.audio_base64 || "", edit.mime, "editSourceUrl");
  audio.addEventListener("timeupdate", () => {
    const pos = $("edit-position");
    if (pos) pos.textContent = (audio.currentTime || 0).toFixed(2);
  });
}

function referenceEditorMarkup(edit) {
  const duration = Number(edit.duration_seconds) || 0;
  const defaultEnd = Math.min(duration, 10);
  const tooShort = duration < 3 ? '<div class="banner">原音频不足 3 秒，仅靠裁剪无法满足 3~10 秒限制。</div>' : "";
  return `
    <h3>编辑参考音频 · ${esc(edit.name || "参考音频")}</h3>
    <p class="hint">调用 FFmpeg 裁剪并调整音量，结果必须保持 3~10 秒。裁剪会改变音频内容，请在下面核对并修改 prompt_text，应用后再点击右下角“保存”。</p>
    ${tooShort}
    <audio id="edit-audio" controls preload="metadata"></audio>
    <div class="edit-summary">
      <span>原时长 <strong>${duration.toFixed(2)} 秒</strong></span>
      <span>节点间隔 <strong>${(Number(edit.node_seconds) || 0).toFixed(2)} 秒</strong></span>
      <span>峰值 <strong>${formatDb(edit.peak_dbfs)} dBFS</strong></span>
    </div>
    <div class="waveform-head">
      <strong>各节点音量（RMS dBFS）</strong>
      <span class="hint">柱越高越响；悬停看数值，点击柱子可跳到该节点。</span>
    </div>
    <div class="waveform-bars" id="edit-waveform">${waveformMarkup(edit.nodes || [])}</div>
    ${waveformTableMarkup(edit.nodes || [])}
    <div class="edit-grid">
      <label class="field"><span>开始（秒）</span><input id="edit-start" type="number" min="0" max="${duration.toFixed(2)}" step="0.01" value="0"></label>
      <label class="field"><span>结束（秒）</span><input id="edit-end" type="number" min="0" max="${duration.toFixed(2)}" step="0.01" value="${defaultEnd.toFixed(2)}"></label>
      <label class="field"><span>音量增益（dB）</span><input id="edit-volume" type="number" min="-30" max="30" step="0.5" value="0"></label>
      <div class="field"><span>输出方式</span><label class="instance-check"><input id="edit-overwrite" type="checkbox"> 覆盖原文件（自动备份）</label></div>
    </div>
    <label class="field field-wide"><span>参考文本 prompt_text（请与裁剪后的音频保持一致）</span><textarea id="edit-prompt-text">${esc(edit.prompt_text || "")}</textarea></label>
    <div class="edit-selection">选区时长：<strong id="edit-selection-duration">—</strong> · <span class="hint">播放位置：<span id="edit-position">0.00</span> 秒</span></div>
    <div class="import-actions">
      <button type="button" class="small" data-action="edit-set-start">用当前位置作起点</button>
      <button type="button" class="small" data-action="edit-set-end">用当前位置作终点</button>
      <button type="button" class="primary" data-action="edit-apply">应用修改</button>
      <button type="button" data-action="close-dialog">取消</button>
      <span id="edit-status" class="hint"></span>
    </div>`;
}

function updateEditSelectionSummary() {
  const label = $("edit-selection-duration");
  if (!label) return;
  const start = Number($("edit-start")?.value);
  const end = Number($("edit-end")?.value);
  if (!Number.isFinite(start) || !Number.isFinite(end)) {
    label.textContent = "—";
    label.className = "";
    return;
  }
  const selection = end - start;
  label.textContent = `${selection.toFixed(2)} 秒`;
  label.className = selection >= 3 && selection <= 10 ? "good" : "bad";
}

function onDialogInput(event) {
  if (event.target.id === "edit-start" || event.target.id === "edit-end") {
    updateEditSelectionSummary();
  }
}

function setEditBoundaryFromPosition(which) {
  const audio = $("edit-audio");
  const input = $(which === "start" ? "edit-start" : "edit-end");
  if (!audio || !input) return;
  const duration = Number(state.edit?.duration_seconds) || 0;
  const current = Math.min(Math.max(Number(audio.currentTime) || 0, 0), duration);
  input.value = current.toFixed(2);
  updateEditSelectionSummary();
}

function showFfmpegPrompt(ei) {
  openDialog(`
    <h3>编辑参考音频需要 FFmpeg</h3>
    <p class="hint">当前没有检测到可用的 ffmpeg。FFmpeg 用于读取各节点音量、裁剪音频和调整音量。</p>
    <p class="hint">点击“同意并自动安装”后，会用当前 AstrBot 的 Python 执行 pip install imageio-ffmpeg（需要联网，可能耗时几十秒；不修改系统全局软件）。</p>
    <div class="import-actions">
      <button type="button" class="primary" data-action="ffmpeg-install" data-ei="${ei}">同意并自动安装</button>
      <button type="button" data-action="close-dialog">取消</button>
      <span id="ffmpeg-status" class="hint"></span>
    </div>`);
}

async function startFfmpegInstall(ei) {
  const status = $("ffmpeg-status");
  const button = document.querySelector('#dialog-content button[data-action="ffmpeg-install"]');
  if (button) button.disabled = true;
  if (status) status.textContent = "正在启动安装…";
  try {
    const started = await apiPost("page/ffmpeg_install", {});
    if (started && started.installed) {
      await loadReferenceEditor(ei);
      return;
    }
    if (status) status.textContent = "正在安装 FFmpeg（pip imageio-ffmpeg），请稍候…";
    for (let second = 0; second < 600; second += 1) {
      await new Promise((resolve) => setTimeout(resolve, 1000));
      const current = await apiGet("page/ffmpeg_status");
      if (current.installed) {
        await loadReferenceEditor(ei);
        return;
      }
      if (current.install_error) throw new Error(current.install_error);
      if (!current.installing && second > 3) {
        throw new Error("安装任务已结束，但仍未检测到 FFmpeg");
      }
      if (status && document.body.contains(status)) {
        status.textContent = `正在安装 FFmpeg（imageio-ffmpeg）… ${second + 1} 秒`;
      }
    }
    throw new Error("等待 FFmpeg 安装超时");
  } catch (error) {
    const el = $("ffmpeg-status");
    if (el) el.textContent = `FFmpeg 安装失败：${friendlyError(error)}`;
    if (button && document.body.contains(button)) button.disabled = false;
  }
}

async function loadReferenceEditor(ei) {
  const ref = findEmotion(ei);
  if (!ref) return;
  openDialog(`<h3>编辑参考音频</h3><div class="empty">正在用 FFmpeg 分析各节点的音量…</div>`);
  const referencePlayer = $("reference-audio");
  if (referencePlayer) referencePlayer.pause();
  try {
    const data = await apiPost("page/reference_edit_analyze", {
      index: ei,
      path: ref.ref_audio_path,
    });
    state.edit = {
      ...data,
      ei,
      sourcePath: ref.ref_audio_path,
      prompt_text: ref.prompt_text || "",
    };
    openDialog(referenceEditorMarkup(state.edit));
    setEditAudioSource(state.edit);
    updateEditSelectionSummary();
  } catch (error) {
    openDialog(`<h3>无法编辑参考音频</h3><p class="hint">${esc(friendlyError(error))}</p><div class="import-actions"><button type="button" data-action="close-dialog">关闭</button></div>`);
  }
}

async function openReferenceEditor(ei) {
  const ref = findEmotion(ei);
  if (!ref) return;
  if (!String(ref.ref_audio_path || "").trim()) {
    setSaveStatus("请先填写参考音频路径，再编辑音频。");
    return;
  }
  try {
    const status = await apiGet("page/ffmpeg_status");
    if (!status.installed) {
      showFfmpegPrompt(ei);
      return;
    }
    await loadReferenceEditor(ei);
  } catch (error) {
    showBanner(`检查 FFmpeg 失败：${friendlyError(error)}`);
  }
}

async function applyReferenceEdit() {
  const edit = state.edit;
  if (!edit) return;
  const status = $("edit-status");
  const button = document.querySelector('#dialog-content button[data-action="edit-apply"]');
  const start = Number($("edit-start")?.value);
  const end = Number($("edit-end")?.value);
  const volume = Number($("edit-volume")?.value);
  if (!Number.isFinite(start) || !Number.isFinite(end)) {
    if (status) status.textContent = "请输入有效的开始和结束时间。";
    return;
  }
  const selection = end - start;
  if (selection < 3 || selection > 10) {
    if (status) status.textContent = "修改后的音频时长必须在 3~10 秒之间。";
    return;
  }
  if (!Number.isFinite(volume) || volume < -30 || volume > 30) {
    if (status) status.textContent = "音量增益必须在 -30~30 dB 之间。";
    return;
  }
  const overwrite = Boolean($("edit-overwrite")?.checked);
  const promptText = String($("edit-prompt-text")?.value || "");
  if (button) button.disabled = true;
  if (status) status.textContent = "正在调用 FFmpeg 修改音频…";
  try {
    const data = await apiPost("page/reference_edit_apply", {
      index: edit.ei,
      path: edit.sourcePath,
      start,
      end,
      volume_db: volume,
      overwrite,
    });
    const ref = findEmotion(edit.ei);
    if (ref) {
      ref.ref_audio_path = data.path;
      ref.prompt_text = promptText;
    }
    closeDialog();
    renderEmotions();
    renderPreviewOptions();
    const referencePlayer = $("reference-audio");
    if (referencePlayer && data.audio_base64) {
      setAudioFromBase64(referencePlayer, data.audio_base64, data.mime, "referenceUrl");
      try { await referencePlayer.play(); } catch (_) { /* controls remain available */ }
    }
    const backupText = data.backup_path ? `（原文件备份：${basename(data.backup_path)}）` : "";
    const actionText = data.overwritten
      ? `已覆盖原参考音频${backupText}。`
      : `已生成新文件 ${basename(data.path)} 并填入参考音频路径。`;
    const message = `${actionText} 时长 ${Number(data.duration_seconds).toFixed(2)} 秒；请核对 prompt_text，${data.overwritten ? "确认无误即可使用" : "并点击右下角“保存”"}。`;
    const referenceStatus = $("reference-status");
    if (referenceStatus) referenceStatus.textContent = message;
    setSaveStatus(message);
  } catch (error) {
    if (status) status.textContent = `应用修改失败：${friendlyError(error)}`;
    if (button) button.disabled = false;
  }
}

function onEmotionClick(event) {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  if (button.dataset.action === "delete-emotion") {
    deleteEmotion(Number(button.dataset.ei));
  } else if (button.dataset.action === "play-reference") {
    playReferenceAudio(Number(button.dataset.ei));
  } else if (button.dataset.action === "edit-reference") {
    openReferenceEditor(Number(button.dataset.ei));
  } else if (button.dataset.action === "choose-reference-file") {
    chooseReferenceFile(Number(button.dataset.ei));
  }
}

function onEmotionInput(event) {
  const target = event.target;
  const ei = Number(target.dataset.ei);
  const ref = findEmotion(ei);
  if (!ref) return;
  if (target.matches("input[data-emotion-instance]")) {
    const selected = new Set((ref.match_instances || []).map(key));
    if (target.checked) selected.add(key(target.value));
    else selected.delete(key(target.value));
    ref.match_instances = state.profiles
      .filter((profile) => selected.has(key(profile.id)))
      .map((profile) => profile.id);
    updateEmotionTitle(ei);
    renderPreviewOptions();
    return;
  }
  const field = target.dataset.efield;
  if (!field) return;
  if (field === "keywords") ref.keywords = splitList(target.value);
  else if (field === "speed_factor") ref.speed_factor = Number(target.value) || 1.0;
  else ref[field] = target.value;
  if (field === "name") {
    updateEmotionTitle(ei);
    renderPreviewOptions();
  }
}

function openDialog(html) {
  $("dialog-content").innerHTML = html;
  $("dialog-backdrop").classList.remove("hidden");
}

function closeDialog() {
  $("dialog-backdrop").classList.add("hidden");
  $("dialog-content").innerHTML = "";
  if (state.editSourceUrl) {
    URL.revokeObjectURL(state.editSourceUrl);
    state.editSourceUrl = null;
  }
  state.edit = null;
}

function openWeightPicker(pi, kind) {
  const items = state.weights[kind] || [];
  const label = kind === "gpt" ? "GPT 权重" : "SoVITS 权重";
  const itemHtml = items.length ? items.map((item, index) =>
    `<button type="button" class="picker-item" data-action="pick-weight" data-pi="${pi}" data-kind="${kind}" data-index="${index}" title="${esc(item.path)}">${esc(item.name)}</button>`
  ).join("") : `<div class="empty">没有找到可选文件。请确认 Provider / profile 已配置对应权重目录。</div>`;
  openDialog(`
    <h3>选择 ${label} 文件</h3>
    <div class="hint">来自 GPT / SoVITS 权重目录。</div>
    <div class="picker-list">${itemHtml}</div>
  `);
}

function openImportDialog() {
  const current = new Set(state.profiles.map((profile) => key(profile.id)));
  state.importTargets = state.importTargets.filter((id) => current.has(key(id)));
  state.importData = null;
  state.importCandidates = [];
  renderImportDialog();
}

function syncImportTargets() {
  state.importTargets = [...document.querySelectorAll("#import-instances input[data-import-instance]:checked")]
    .map((input) => input.value);
}

function importResultsMarkup() {
  const data = state.importData;
  if (!data) return `<div class="empty">填写两个路径后点击“扫描”，再从结果里勾选要加入公共列表的条目。</div>`;
  const candidates = state.importCandidates || [];
  if (!candidates.length) return `<div class="empty">没有扫描到候选条目（共 ${data.total_lines ?? 0} 行符合格式）。</div>`;
  const rows = candidates.map((item, index) => {
    const duration = Number(item.duration_seconds);
    const hasDuration = item.exists && Number.isFinite(duration) && duration > 0;
    const usable = item.exists && item.duration_ok !== false;
    const durationNote = hasDuration
      ? `<div class="hint">时长 ${duration.toFixed(2)} 秒 · ${item.duration_ok === false ? "不符合 3~10 秒限制" : "符合 3~10 秒限制"}</div>`
      : "";
    const problem = !item.exists
      ? '<div class="import-missing">文件不在参考目录中，不能导入</div>'
      : (item.duration_ok === false
        ? `<div class="import-missing">${esc(item.duration_error || "参考音频时长必须为 3~10 秒")}</div>`
        : "");
    return `
    <label class="import-row">
      <input type="checkbox" data-import-index="${index}" ${usable ? "" : "disabled"}>
      <span class="import-name">${esc(item.name || basename(item.filename))}<div class="hint">${esc(item.filename || "")} · ${esc(item.prompt_lang || "")}</div>${durationNote}${problem}</span>
      <span class="import-text">${esc(item.prompt_text || "")}</span>
      <span class="hint">${esc(item.group || "")}</span>
    </label>`;
  }).join("");
  return `<div class="hint">共 ${data.total_lines ?? 0} 行，显示 ${data.returned ?? candidates.length} 条${data.truncated ? "（已截断，请用搜索缩小范围）" : ""}。</div>
    <div class="hint">只有文件存在且时长在 3~10 秒之间的候选可以勾选导入。</div>
    <div class="import-list" id="import-candidates">${rows}</div>
    <div class="import-actions">
      <button type="button" class="primary" data-action="import-add">把勾选的条目加入情绪参考音频</button>
      <span id="import-add-status" class="hint"></span>
    </div>`;
}

function renderImportDialog() {
  const selected = new Set(state.importTargets.map(key));
  const instanceBoxes = state.profiles.length ? state.profiles.map((profile) => {
    const isChecked = selected.has(key(profile.id));
    return `<label class="instance-check"><input type="checkbox" data-import-instance value="${esc(profile.id)}"${isChecked ? " checked" : ""}> ${esc(profileLabel(profile))}</label>`;
  }).join("") : `<span class="hint">还没有 profile；不选匹配实例时对所有实例通用。</span>`;
  const p = state.importPaths;
  openDialog(`
    <h3>从参考音频目录导入</h3>
    <p class="hint">读取 <code>路径|分组|语言|文本</code>（UTF-8，语言如 JA）；文件按文件名在“参考音频目录”下查找。只接受 3~10 秒（含边界）的参考音频。</p>
    <label class="field"><span>参考音频目录</span><input id="import-audio-dir" type="text" value="${esc(p.audio_dir)}" placeholder="D:/.../wav/all"></label>
    <label class="field" style="margin-top:8px"><span>all.txt 路径</span><input id="import-all-txt" type="text" value="${esc(p.all_txt_path)}" placeholder="D:/.../wav/all.txt"></label>
    <label class="field" style="margin-top:8px"><span>搜索文件名或文本（可选）</span><input id="import-search" type="text" value="${esc(p.search)}" placeholder="sample_a_ / 开心"></label>
    <fieldset class="instance-picker">
      <legend>导入条目的匹配实例（可多选；不选 = 所有实例通用）</legend>
      <div class="instance-options" id="import-instances">${instanceBoxes}</div>
    </fieldset>
    <div class="import-actions">
      <button type="button" id="import-scan-btn" data-action="import-scan" class="primary">扫描</button>
      <span id="import-status" class="hint"></span>
    </div>
    <div id="import-result">${importResultsMarkup()}</div>
  `);
}

async function runImportScan() {
  const audioDir = $("import-audio-dir").value.trim();
  const allTxt = $("import-all-txt").value.trim();
  const search = $("import-search").value.trim();
  syncImportTargets();
  state.importPaths = { audio_dir: audioDir, all_txt_path: allTxt, search };
  const status = $("import-status");
  if (!audioDir || !allTxt) {
    if (status) status.textContent = "请填写参考音频目录和 all.txt 路径。";
    return;
  }
  if (status) status.textContent = "扫描中…";
  $("import-scan-btn").disabled = true;
  try {
    const data = await apiPost("page/import_scan", { audio_dir: audioDir, all_txt_path: allTxt, search });
    state.importData = data;
    state.importCandidates = Array.isArray(data.candidates) ? data.candidates : [];
    renderImportDialog();
  } catch (error) {
    state.importData = null;
    state.importCandidates = [];
    renderImportDialog();
    const status2 = $("import-status");
    if (status2) status2.textContent = friendlyError(error);
  }
}

function matchSetsOverlap(left, right) {
  const a = (Array.isArray(left) ? left : []).map(key);
  const b = (Array.isArray(right) ? right : []).map(key);
  if (!a.length || !b.length) return true;
  return a.some((value) => b.includes(value));
}

function emotionNameConflicts(name, targets) {
  const wanted = key(name);
  return state.emotions.some((ref) =>
    key(ref.name) === wanted && matchSetsOverlap(ref.match_instances, targets)
  );
}

function addImportedRefs() {
  syncImportTargets();
  const validIds = new Set(state.profiles.map((profile) => key(profile.id)));
  const targets = state.importTargets.filter((id) => validIds.has(key(id)));
  const checked = [...document.querySelectorAll('#import-result input[data-import-index]:checked')];
  if (!checked.length) {
    const status = $("import-add-status");
    if (status) status.textContent = "请至少勾选一个存在的候选条目。";
    return;
  }
  let added = 0;
  for (const checkbox of checked) {
    const candidate = state.importCandidates[Number(checkbox.dataset.importIndex)];
    if (!candidate || !candidate.exists || candidate.duration_ok === false) continue;
    const baseName = String(candidate.name || basename(candidate.filename)).trim() || "emotion";
    let name = baseName;
    let counter = 2;
    while (emotionNameConflicts(name, targets)) {
      name = `${baseName}_${counter++}`;
    }
    state.emotions.push(normalizeRef({
      name,
      keywords: [],
      match_instances: targets,
      ref_audio_path: candidate.ref_audio_path,
      prompt_text: candidate.prompt_text,
      prompt_lang: candidate.prompt_lang,
      speed_factor: 1,
    }));
    added += 1;
  }
  closeDialog();
  renderEmotions();
  renderPreviewOptions();
  setSaveStatus(`已加入 ${added} 条情绪参考音频到公共列表。确认后点击右下角“保存”生效。`);
}

async function onDialogClick(event) {
  const waveBar = event.target.closest("button.wave-bar");
  if (waveBar) {
    const audio = $("edit-audio");
    if (audio) {
      audio.currentTime = Number(waveBar.dataset.nodeStart) || 0;
      try { await audio.play(); } catch (_) { /* controls remain available */ }
    }
    return;
  }
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const action = button.dataset.action;
  if (action === "pick-weight") {
    const pi = Number(button.dataset.pi);
    const kind = button.dataset.kind;
    const item = state.weights[kind]?.[Number(button.dataset.index)];
    const profile = findProfile(pi);
    if (!item || !profile) return;
    const field = kind === "gpt" ? "gpt_weights_path" : "sovits_weights_path";
    profile[field] = item.path;
    const input = document.querySelector(`.profile-card[data-profile-index="${pi}"] input[data-field="${field}"]`);
    if (input) input.value = item.path;
    closeDialog();
  } else if (action === "import-scan") {
    await runImportScan();
  } else if (action === "import-add") {
    addImportedRefs();
  } else if (action === "discard-refresh") {
    closeDialog();
    await refreshAll(true);
  } else if (action === "close-dialog") {
    closeDialog();
  } else if (action === "ffmpeg-install") {
    await startFfmpegInstall(Number(button.dataset.ei));
  } else if (action === "edit-set-start") {
    setEditBoundaryFromPosition("start");
  } else if (action === "edit-set-end") {
    setEditBoundaryFromPosition("end");
  } else if (action === "edit-apply") {
    await applyReferenceEdit();
  }
}

function onProfileClick(event) {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const pi = Number(button.dataset.pi);
  switch (button.dataset.action) {
    case "duplicate-profile": duplicateProfile(pi); break;
    case "delete-profile": deleteProfile(pi); break;
    case "browse-weight": openWeightPicker(pi, button.dataset.kind); break;
  }
}

async function bootstrap() {
  const data = await apiGet("page/bootstrap");
  state.profiles = (Array.isArray(data.profiles) ? data.profiles : []).map(normalizeProfile);
  state.emotions = (Array.isArray(data.global_emotion_refs) ? data.global_emotion_refs : []).map(normalizeRef);
  state.defaultProfiles = String(data.default_profiles ?? "");
  state.weights = data.available_weights || { gpt: [], sovits: [] };
  $("default-profiles").value = state.defaultProfiles;
  state.savedSnapshot = saveStateSnapshot();
  updateDirtyIndicator();
  renderProfiles();
  renderEmotions();
  if (data.status) renderStatus(data.status);
  setConnection("已连接", "ok");
  showBanner("");
}

async function saveProfiles() {
  const button = $("floating-save");
  if (button) button.disabled = true;
  setSaveStatus("保存中…");
  state.defaultProfiles = $("default-profiles").value.trim();
  try {
    const data = await apiPost("page/save", {
      profiles: state.profiles,
      default_profiles: state.defaultProfiles,
      emotion_refs: state.emotions,
    });
    state.savedSnapshot = saveStateSnapshot();
    updateDirtyIndicator();
    let message = `已保存 ${data.profiles ?? state.profiles.length} 个 profile、${data.emotion_refs ?? state.emotions.length} 条情绪参考音频。`;
    if (data.reload?.supported === false) message += " 当前 AstrBot 不支持插件热重载，重启后生效。";
    else if (data.reload?.scheduled) message += " 当前通话结束后会自动热重载。";
    else if (data.reload?.ok) message += " 已热重载，下一次通话生效。";
    else if (data.reload && data.reload.ok === false) message += ` 热重载失败：${data.reload.error || "未知原因"}`;
    setSaveStatus(message, data.reload?.ok === false ? "error" : "ok");
    if (data.reload?.ok || (!data.reload?.scheduled && data.reload?.supported === false)) {
      setTimeout(async () => {
        try { await bootstrap(); } catch (error) { setSaveStatus(`保存成功，但刷新配置失败：${friendlyError(error)}`, "error"); }
      }, 500);
    } else if (data.reload?.scheduled) {
      // New sessions already read the saved config object; a full reload is
      // scheduled after the current call. Show the live status again.
      try { state.status = await apiGet("page/status"); renderStatus(state.status); } catch (_) { /* ignore */ }
    }
  } catch (error) {
    setSaveStatus(`保存失败：${friendlyError(error)}`, "error");
  } finally {
    if (button) button.disabled = false;
    updateDirtyIndicator();
  }
}

function summaryCard(label, value, hint = "") {
  return `<div class="summary-card"><div class="label">${esc(label)}</div><div class="value">${esc(value)}</div>${hint ? `<div class="hint">${esc(hint)}</div>` : ""}</div>`;
}

function peerText(peer) {
  if (!peer) return "未知";
  const name = peer.display_name || peer.qq || "未知";
  const relation = peer.relation || "unknown";
  return `${name}（${relation}${peer.qq ? `，QQ ${peer.qq}` : ""}）`;
}

function profileText(profile) {
  if (!profile || !profile.id) return "global（Provider 默认）";
  return `${profile.id}${profile.name ? ` · ${profile.name}` : ""}${profile.matched_by ? `（${profile.matched_by}）` : ""}`;
}

function subtitleEmotionDisplay(item) {
  if (!item.emotion) return "—";
  const candidates = state.emotions.filter((ref) => key(ref.name) === key(item.emotion));
  const profile = state.profiles.find((entry) => key(entry.id) === key(item.profileId));
  let ref = candidates.find((entry) => emotionAppliesTo(entry, profile));
  if (!ref && candidates.length) ref = candidates[0];
  if (!ref) return item.emotion;
  return `${item.emotion} · ${emotionShortMatches(ref)}`;
}

function renderStatus(status) {
  state.status = status;
  const instances = Array.isArray(status.instances) ? status.instances : [];
  const active = instances.find((item) => item.active);
  const activeSession = active?.session || null;
  const providers = activeSession?.providers || {};
  const weights = status.weight_manager || {};
  const activeProfile = active?.profile || null;
  const activePeer = active?.peer || status.peer || null;
  const cards = [
    summaryCard("通话状态", active ? `通话中 · ${active.label || active.key}` : "空闲", active ? `reason=${active.reason || "?"}` : "没有活跃会话"),
    summaryCard("当前实例", active ? `${active.label || active.key}` : "—", active ? `self_id=${active.self_id || active.key}` : "正在查询最近活跃实例"),
    summaryCard("当前 profile", activeProfile ? profileText(activeProfile) : (status.profile?.id ? profileText(status.profile) : "global"), activeProfile?.matched_value ? `matched=${activeProfile.matched_value}` : ""),
    summaryCard("正在与谁通话", activePeer ? peerText(activePeer) : "—", activePeer?.source ? `source=${activePeer.source}` : ""),
    summaryCard("已挂载 GPT 权重", weights.loaded_gpt_name || "—", weights.loaded_gpt || "尚未由本插件切换"),
    summaryCard("已挂载 SoVITS 权重", weights.loaded_sovits_name || "—", weights.loaded_sovits || "尚未由本插件切换"),
    summaryCard("活跃 Provider", activeSession ? `${providers.stt || "?"}` : "—", activeSession ? `TTS ${providers.tts || "?"} · LLM ${providers.llm || "?"}` : ""),
    summaryCard("音频设备", activeSession ? `${activeSession.capture_mode || "?"}` : "—", activeSession ? `输入 ${activeSession.capture || "?"} · 输出 ${activeSession.output_device || "?"}` : ""),
    summaryCard("窗口监视 / 白名单", status.watcher_running ? "运行中" : "未运行", `allowed=${(status.allowed_callers || []).length} · allow_unknown=${status.allow_unknown_callers}`),
    summaryCard("最近错误", status.last_error || "无", status.last_message || ""),
  ];
  $("summary-grid").innerHTML = cards.join("");

  const instanceHtml = instances.map((item) => {
    const peer = item.peer || {};
    const prof = item.profile || {};
    const session = item.session || null;
    const prov = session?.providers || {};
    const weightNames = session?.weights
      ? `${session.weights.loaded_gpt_name || "—"} / ${session.weights.loaded_sovits_name || "—"}`
      : "";
    return `<div class="instance-card${item.active ? " active" : ""}">
      <div class="instance-head"><strong>${esc(item.label || item.key || "未知实例")}</strong><span class="badge ${item.active ? "active" : "idle"}">${item.active ? "通话中" : "空闲"}</span></div>
      <div class="kv">
        <span class="k">实例</span><span class="v">${esc(item.key || "?")} · self_id ${esc(item.self_id || "未知")}</span>
        <span class="k">对端</span><span class="v">${esc(peerText(peer))}</span>
        <span class="k">profile</span><span class="v">${esc(profileText(prof))}</span>
        ${item.active ? `<span class="k">Provider</span><span class="v">${esc(`STT ${prov.stt || "?"} / TTS ${prov.tts || "?"} / LLM ${prov.llm || "?"}`)}</span>
        <span class="k">音频</span><span class="v">${esc(`${session?.capture_mode || "?"} / 输出 ${session?.output_device || "?"}`)}</span>
        <span class="k">权重</span><span class="v">${esc(weightNames || "—")}</span>` : ""}
        ${item.last_error ? `<span class="k">错误</span><span class="v">${esc(item.last_error)}</span>` : ""}
      </div>
    </div>`;
  }).join("");
  $("instances-list").innerHTML = instanceHtml || `<div class="empty">尚未观察到机器人实例。发送一条私聊或配置 match_self_id 后可在此显示。</div>`;

  const subtitles = [];
  for (const item of instances) {
    for (const subtitle of item.recent_subtitles || []) {
      subtitles.push({
        ...subtitle,
        instance: item.label || item.key || "",
        profileId: item.profile?.id || "",
      });
    }
  }
  subtitles.sort((a, b) => Number(a.timestamp || 0) - Number(b.timestamp || 0));
  const recent = subtitles.slice(-20);
  $("subtitles-body").innerHTML = recent.length ? recent.map((item) =>
    `<tr><td>${esc(item.time || "")}</td><td>${esc(item.speaker === "user" ? (item.peer_relation === "owner" ? "好友" : "对方") : "助手")}</td><td>${esc(item.peer_name || item.instance || "未知")}</td><td>${esc(item.text || "")}</td><td class="emotion-cell" title="${esc(item.ref_audio || "")}">${esc(subtitleEmotionDisplay(item))}</td></tr>`
  ).join("") : `<tr><td colspan="5" class="empty">暂无通话字幕</td></tr>`;
  $("status-time").textContent = `刷新于 ${new Date().toLocaleTimeString()}`;
}

function shortLoggerName(value) {
  return String(value || "")
    .replace(/^astrbot\.plugin\.astrbot_plugin_qq_realtime_call(?:\.|$)/, "")
    .replace(/^astrbot_plugin_qq_realtime_call(?:\.|$)/, "")
    .replace(/^core\./, "core.") || "plugin";
}

function renderLogs(data) {
  const entries = Array.isArray(data.entries) ? data.entries : [];
  const host = $("log-list");
  const signature = entries.map((entry) =>
    `${entry.timestamp}:${entry.level}:${entry.message}`
  ).join("\n");
  if (signature !== state.lastLogSignature) {
    state.lastLogSignature = signature;
    const oldScroll = host.scrollTop;
    const nearBottom = host.scrollHeight - host.scrollTop - host.clientHeight < 40;
    if (!entries.length) {
      host.innerHTML = `<div class="empty">暂无匹配的插件日志。发生通话、试听或窗口监听等操作后再查看。</div>`;
    } else {
      host.innerHTML = entries.map((entry) => {
        const level = String(entry.level || "INFO").toUpperCase();
        const trace = entry.exception
          ? `<pre class="log-trace">${esc(entry.exception)}</pre>`
          : "";
        return `<div class="log-row log-${esc(level)}"><span class="log-time">${esc(entry.time_text || "")}</span><span class="log-level">${esc(level)}</span><span class="log-source" title="${esc(entry.location || "")}">${esc(shortLoggerName(entry.logger))}</span><div class="log-message">${esc(entry.message || "")}${trace}</div></div>`;
      }).join("");
    }
    host.scrollTop = nearBottom ? host.scrollHeight : oldScroll;
  }
  $("log-status").textContent = `显示 ${data.count ?? entries.length} 条 / 缓冲区共 ${data.total ?? entries.length} 条（容量 ${data.capacity ?? "?"}）`;
}

async function loadLogs() {
  if (state.logsBusy) return;
  state.logsBusy = true;
  try {
    const data = await apiPost("page/logs", {
      limit: 500,
      level: $("log-level").value,
      query: $("log-search").value.trim(),
    });
    renderLogs(data);
  } catch (error) {
    $("log-status").textContent = `插件日志加载失败：${friendlyError(error)}`;
  } finally {
    state.logsBusy = false;
  }
}

async function pollStatus() {
  if (state.pollBusy) return;
  state.pollBusy = true;
  try {
    const status = await apiGet("page/status");
    renderStatus(status);
    setConnection("已连接", "ok");
  } catch (error) {
    setConnection("刷新失败", "error");
    showBanner(`状态刷新失败：${friendlyError(error)}`);
  } finally {
    state.pollBusy = false;
  }
}

async function refreshAll(force = false) {
  if (!force && isDirty()) {
    openDialog(`
      <h3>有未保存的更改</h3>
      <p class="hint">刷新会用当前已保存的配置重新加载页面，并丢弃尚未保存的更改。是否继续？</p>
      <div class="import-actions">
        <button type="button" class="primary" data-action="discard-refresh">放弃更改并刷新</button>
        <button type="button" data-action="close-dialog">取消</button>
      </div>`);
    return;
  }
  const button = $("refresh-all");
  button.disabled = true;
  try {
    await bootstrap();
    await pollStatus();
    await loadLogs();
  } catch (error) {
    showBanner(`刷新失败：${friendlyError(error)}`);
  } finally {
    button.disabled = false;
  }
}

async function previewAudio() {
  const button = $("preview-button");
  const pi = Number($("preview-profile").value);
  const profile = findProfile(pi);
  if (!profile) {
    $("preview-status").textContent = "请先创建并保存 profile。";
    return;
  }
  const text = $("preview-text").value.trim();
  if (!text) {
    $("preview-status").textContent = "请输入试听文本。";
    return;
  }
  button.disabled = true;
  $("preview-status").textContent = "合成中…（较慢时可能需要几十秒）";
  try {
    const data = await apiPost("page/preview", {
      profile_id: profile.id,
      emotion: $("preview-emotion").value,
      text,
    });
    const raw = atob(data.audio_base64 || "");
    const bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i += 1) bytes[i] = raw.charCodeAt(i);
    const blob = new Blob([bytes], { type: data.mime || "audio/wav" });
    if (state.previewUrl) URL.revokeObjectURL(state.previewUrl);
    state.previewUrl = URL.createObjectURL(blob);
    const audio = $("preview-audio");
    audio.src = state.previewUrl;
    audio.load();
    try { await audio.play(); } catch (_) { /* controls remain available */ }
    $("preview-status").textContent = `已生成 ${data.bytes || bytes.length} 字节 · profile ${data.profile_id} · 情绪 ${data.emotion || "默认"}。临时文件已删除。`;
  } catch (error) {
    $("preview-status").textContent = `试听失败：${friendlyError(error)}`;
  } finally {
    button.disabled = false;
  }
}

function releasePreview() {
  if (state.previewUrl) {
    URL.revokeObjectURL(state.previewUrl);
    state.previewUrl = null;
  }
}

function bindEvents() {
  $("refresh-all").addEventListener("click", () => refreshAll(false));
  $("new-profile").addEventListener("click", () => {
    state.profiles.push(blankProfile());
    renderProfiles();
    refreshEmotionPickers();
  });
  $("add-emotion").addEventListener("click", addEmotion);
  $("import-emotions").addEventListener("click", openImportDialog);
  $("floating-save").addEventListener("click", saveProfiles);
  $("profile-list").addEventListener("click", onProfileClick);
  $("profile-list").addEventListener("input", onProfileInput);
  $("profile-list").addEventListener("change", (event) => {
    onProfileInput(event);
    renderPreviewOptions();
  });
  $("emotion-list").addEventListener("click", onEmotionClick);
  $("emotion-list").addEventListener("input", onEmotionInput);
  $("emotion-list").addEventListener("change", onEmotionInput);
  $("preview-profile").addEventListener("change", populateEmotionOptions);
  $("preview-button").addEventListener("click", previewAudio);
  $("preview-audio").addEventListener("ended", releasePreview);
  $("refresh-logs").addEventListener("click", loadLogs);
  $("log-level").addEventListener("change", loadLogs);
  $("log-search").addEventListener("input", () => {
    clearTimeout(state.logSearchTimer);
    state.logSearchTimer = setTimeout(loadLogs, 300);
  });
  $("dialog-close").addEventListener("click", closeDialog);
  $("dialog-backdrop").addEventListener("click", (event) => {
    if (event.target === $("dialog-backdrop")) closeDialog();
  });
  $("dialog-content").addEventListener("click", onDialogClick);
  $("dialog-content").addEventListener("input", onDialogInput);
  document.addEventListener("input", () => setTimeout(updateDirtyIndicator, 0));
  document.addEventListener("change", () => setTimeout(updateDirtyIndicator, 0));
  document.addEventListener("click", () => setTimeout(updateDirtyIndicator, 0));
  window.addEventListener("beforeunload", (event) => {
    if (!isDirty()) return;
    event.preventDefault();
    event.returnValue = "";
    return "";
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeDialog();
  });
}

async function init() {
  if (!bridge || typeof bridge.ready !== "function") {
    showBanner("请从 AstrBot 的插件扩展页入口打开本页面。");
    setConnection("不可用", "error");
    return;
  }
  bindEvents();
  try {
    await bridge.ready();
    await bootstrap();
    await loadLogs();
    setInterval(pollStatus, 1500);
    setInterval(loadLogs, 2500);
    setInterval(updateDirtyIndicator, 500);
    updateDirtyIndicator();
  } catch (error) {
    setConnection("加载失败", "error");
    showBanner(`无法加载通话控制台：${friendlyError(error)}`);
  }
}

init();
