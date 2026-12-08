"use strict";

const $ = (id) => document.getElementById(id);
const form = $("run-form");
const player = $("player");
const link = $("link");
const count = $("count");
const start = $("start");
const stopRun = $("stop-run");
const resumeRun = $("resume-run");
const dollars = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 6,
});
const fillFixture = $("fill-fixture");
const sourcePage = $("source-page");
const labels = {
  source: "下载原录播", probe: "读取媒体信息", audio: "抽取音频", transcribe: "日语转写",
  coarse: "粗筛", select: "Agent 选片", translate: "翻译", subtitles: "生成字幕",
  render: "FFmpeg 渲染", check: "成片自检",
};
const stageStatus = {
  pending: "待处理", running: "处理中", done: "已完成", failed: "失败", interrupted: "已中断",
};
const runStatus = {
  queued: "已提交", running: "处理中", completed: "已完成", incomplete: "未完成",
};
const stageItems = new Map(Object.entries(labels).map(([id, label]) => {
  const row = document.createElement("li");
  const name = document.createElement("span");
  const status = document.createElement("span");
  name.textContent = label;
  row.append(name, status);
  $("stages").append(row);
  return [id, {row, name, status}];
}));
const pageLinks = new Map();
let fixtureLink = null;
let connectionReady = false;
let submitting = false;
let current;
let displayedRun;
let clipId = null;
const clipRows = new Map();
const trimEditor = new TrimEditor({submitRecording, aiPlayer: player, aiResults: $("result")});
const runHistory = createRunHistory((run) => {
  trimEditor.monitor("ai");
  renderResults(run ?? current, Boolean(run));
}, runStatus);

function previewClip(clip) {
  if (clip && clip.id !== clipId) {
    player.src = clip.preview_url;
  } else if (!clip && clipId) {
    player.removeAttribute("src");
    player.load();
  }
  clipId = clip?.id ?? null;
  player.hidden = !clip;
  $("placeholder").hidden = Boolean(clip);
  for (const [id, {button}] of clipRows) {
    button.setAttribute("aria-pressed", String(id === clipId));
  }
}

function renderClips(clips, sourceId) {
  const list = $("result");
  const ids = new Set(clips.map((clip) => clip.id));
  for (const [id, {row}] of clipRows) {
    if (ids.has(id)) continue;
    row.remove();
    clipRows.delete(id);
  }
  for (const clip of clips) {
    if (clipRows.has(clip.id)) continue;
    const row = document.createElement("li");
    row.className = "result-item";
    const info = document.createElement("div");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "clip-title clip-preview";
    button.textContent = clip.title;
    button.setAttribute("aria-label", `预览：${clip.title}`);
    button.addEventListener("click", () => {
      trimEditor.monitor("ai");
      previewClip(clip);
    });
    const detail = document.createElement("small");
    const {start, end} = clip.source_range;
    detail.textContent = `自检通过 · ${Number(clip.duration_seconds).toFixed(1)} 秒 · 原片 ${start}–${end} 秒`;
    info.append(button, detail);
    const actions = document.createElement("div");
    actions.className = "clip-actions";
    const edit = document.createElement("button");
    edit.type = "button";
    edit.className = "link-button";
    edit.dataset.trimAi = clip.id;
    edit.textContent = "从 AI 区间开剪";
    edit.setAttribute("aria-label", `从 AI 区间开剪：${clip.title}`);
    edit.addEventListener("click", () => trimEditor.openAiRange(clip, clip.source_id ?? sourceId));
    const download = document.createElement("a");
    download.className = "download";
    download.textContent = "保存 MP4";
    download.href = clip.download_url;
    download.setAttribute("aria-label", `保存 MP4：${clip.title}`);
    actions.append(edit, download);
    row.append(info, actions);
    list.append(row);
    clipRows.set(clip.id, {row, button});
  }
  list.hidden = clips.length === 0;
  previewClip(clips.find((clip) => clip.id === clipId) ?? clips[0]);
  trimEditor.updateControls();
}

function isActive(run) {
  return run?.status === "queued" || run?.status === "running";
}

function isStopping(run) {
  return isActive(run) && run.reason_code === "manual_stop";
}

function spendLabel(run) {
  const value = Number.isFinite(run?.spent_usd) ? dollars.format(run.spent_usd) : run ? "未记录" : "—";
  return `已计花费：${value}${run?.usage_incomplete ? "（选片用量未完整返回）" : ""}`;
}

function syncForm() {
  const active = isActive(current);
  const locked = submitting || active;
  stopRun.hidden = !active;
  stopRun.disabled = !active || !connectionReady || submitting || isStopping(current);
  link.disabled = count.disabled = locked;
  fillFixture.disabled = locked || !fixtureLink;
  sourcePage.disabled = locked || !pageLinks.size;
  const pageChosen = !pageLinks.size || pageLinks.has(sourcePage.value);
  start.disabled = locked || !connectionReady || !pageChosen;
  start.textContent = active ? "正在处理" : "一键剪";
  trimEditor.sync(current, connectionReady && !submitting, pageChosen);
  syncResume();
}

function syncResume() {
  resumeRun.hidden = displayedRun?.can_resume !== true;
  resumeRun.disabled = resumeRun.hidden || !connectionReady || submitting || isActive(current);
}

function showResumeError(message) {
  $("resume-error").hidden = !message;
  $("resume-error").textContent = message || "";
}

function showError(message) {
  $("request-error").hidden = !message;
  $("request-error").textContent = message || "";
}

function showPages(pages = []) {
  pageLinks.clear();
  sourcePage.replaceChildren(new Option("请选择一 P", ""));
  for (const {page, title, link} of pages) {
    const number = String(page);
    pageLinks.set(number, link);
    sourcePage.add(new Option(`P${number} · ${title}`, number));
  }
  $("page-picker").hidden = !pageLinks.size;
}

function render(run) {
  if (JSON.stringify(run) === JSON.stringify(current)) {
    syncForm();
    return;
  }
  if (run && run.id !== current?.id) {
    showPages();
    link.value = run.link;
    count.value = run.count;
  }
  current = run;
  const stage = run?.stages.find((item) => item.status === "running");
  $("run-status").textContent = isStopping(run) || !stage ? (statusLabel(run) || "就绪") : labels[stage.id];
  $("run-status").dataset.status = run?.status || "idle";
  $("run-spend").textContent = spendLabel(run);
  const byId = new Map(run?.stages.map(({id, status}) => [id, status]));
  for (const [id, {row, status}] of stageItems) {
    row.dataset.status = byId.get(id) || "pending";
    status.textContent = stageStatus[row.dataset.status];
  }
  if (!runHistory.viewing) renderResults(run);
  syncForm();
}

function statusLabel(run) {
  if (isStopping(run)) return `正在停止 · ${run.delivered}/${run.count}`;
  return run?.status === "incomplete"
    ? `未完成 · ${run.delivered}/${run.count}`
    : runStatus[run?.status];
}

function renderResults(run, historical = false) {
  if (run?.id !== displayedRun?.id || run?.status !== displayedRun?.status) showResumeError(null);
  displayedRun = run;
  syncResume();
  const clips = run?.clips ?? [];
  const stage = run?.stages.find((item) => item.status === "running");
  $("results-heading").textContent = historical ? "历史成片" : "成片";
  $("result-context").hidden = !historical;
  $("result-context").textContent = historical ? `任务 ${run.id.slice(0, 8)} · ${statusLabel(run)} · ${spendLabel(run)}` : "";
  $("delivery-count").textContent = `${run?.delivered ?? 0} / ${run?.count ?? count.defaultValue}`;
  $("preview-hint").textContent = stage ? labels[stage.id] : (statusLabel(run) || "等待成片");
  $("result-message").hidden = !run?.message && clips.length > 0;
  $("result-message").textContent = run?.message || (run ? "通过自检后显示成片。" : "暂无成片。");
  $("result-message").classList.toggle("error", run?.status === "incomplete");
  renderClips(clips, run?.source_id);
}

let requestVersion = 0;
async function refresh() {
  const version = requestVersion;
  try {
    if (submitting) return;
    const response = await fetch("/api/run");
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (version !== requestVersion || submitting) return;
    if (!connectionReady) showError(null);
    if (!connectionReady || fixtureLink !== data.fixture_link) {
      fixtureLink = data.fixture_link;
      fillFixture.hidden = !fixtureLink;
      if (fixtureLink) {
        $("source-mode").textContent = "本机 · 测试模式";
        $("source-note").textContent = "测试链接不会联网。使用合成音画和固定双语台词。";
        labels.source = "准备测试录播";
        stageItems.get("source").name.textContent = labels.source;
      }
    }
    connectionReady = true;
    runHistory.update(data.recent_runs, data.run?.id ?? null);
    render(data.run);
  } catch {
    if (version !== requestVersion || submitting) return;
    connectionReady = false;
    syncForm();
    showError("连接不到本机剪辑台，正在重新连接。");
  } finally {
    setTimeout(refresh, 350);
  }
}

link.addEventListener("input", () => {
  showPages();
  showError(null);
  syncForm();
});
fillFixture.addEventListener("click", () => {
  link.value = fixtureLink;
  link.dispatchEvent(new Event("input"));
  link.focus();
});
sourcePage.addEventListener("change", () => {
  showError(null);
  syncForm();
});

async function submitRecording(action) {
  if (submitting || !connectionReady || !link.reportValidity()) return;
  const selectedLink = pageLinks.size ? pageLinks.get(sourcePage.value) : link.value.trim();
  if (!selectedLink) return;
  requestVersion += 1;
  submitting = true;
  showError(null);
  syncForm();
  let needsPage = false;
  try {
    return await action(selectedLink);
  } catch (error) {
    needsPage = error.status === 422 && Array.isArray(error.pages);
    if (needsPage) showPages(error.pages);
    showError(error.message);
  } finally {
    submitting = false;
    syncForm();
    if (needsPage) sourcePage.focus();
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (start.disabled) return;
  const data = await submitRecording((selectedLink) => workbenchRequest("/api/run", {
    link: selectedLink, count: count.valueAsNumber,
  }));
  if (data) {
    render(data.run);
    runHistory.followLatest();
  }
});
stopRun.addEventListener("click", async () => {
  if (stopRun.disabled) return;
  const id = current.id;
  requestVersion += 1;
  submitting = true;
  showError(null);
  syncForm();
  try {
    const response = await fetch(`/api/runs/${id}/stop`, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: "{}",
    });
    const data = await response.json();
    if (response.ok) {
      render(data.run);
      runHistory.followLatest();
    } else {
      showError(data.error);
    }
  } catch {
    showError("未收到停止结果，正在刷新本机任务状态。");
  } finally {
    submitting = false;
    syncForm();
  }
});
resumeRun.addEventListener("click", async () => {
  if (resumeRun.disabled) return;
  const id = displayedRun.id;
  requestVersion += 1;
  submitting = true;
  showResumeError(null);
  syncForm();
  try {
    const {run} = await workbenchRequest(`/api/runs/${id}/resume`, {});
    render(run);
    runHistory.followLatest();
  } catch (error) {
    showResumeError(error.message);
  } finally {
    submitting = false;
    syncForm();
  }
});
render(null);
refresh();
