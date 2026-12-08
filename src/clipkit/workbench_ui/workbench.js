"use strict";

const $ = (id) => document.getElementById(id);
const form = $("run-form");
const player = $("player");
const link = $("link");
const count = $("count");
const start = $("start");
const fillFixture = $("fill-fixture");
const labels = {
  source: "准备录播", probe: "读取媒体信息", audio: "抽取音频", transcribe: "日语转写",
  coarse: "粗筛", select: "Agent 选片", translate: "翻译", subtitles: "生成字幕",
  render: "FFmpeg 渲染", check: "成片自检",
};
const stageStatus = {
  pending: "待处理", running: "处理中", done: "已完成", failed: "失败", interrupted: "已中断",
};
const runStatus = {
  queued: "已提交", running: "处理中", completed: "已完成", incomplete: "未完成", no_clip: "整场不剪",
};
const stageItems = new Map(Object.entries(labels).map(([id, label]) => {
  const row = document.createElement("li");
  const name = document.createElement("span");
  const status = document.createElement("span");
  name.textContent = label;
  row.append(name, status);
  $("stages").append(row);
  return [id, {row, status}];
}));
let fixtureLink = null;
let connectionReady = false;
let submitting = false;
let current;
let clipId = null;
const trimEditor = new TrimEditor({link, aiPlayer: player});
const runHistory = createRunHistory((run) => {
  trimEditor.monitor("ai");
  renderResults(run ?? current, Boolean(run));
}, runStatus);

function syncForm() {
  const active = current && (current.status === "queued" || current.status === "running");
  const locked = submitting || active;
  link.disabled = count.disabled = locked;
  fillFixture.disabled = locked || !fixtureLink;
  start.disabled = locked || !connectionReady;
  start.textContent = active ? "正在处理" : "一键剪";
  trimEditor.sync(current, connectionReady && !submitting);
}

function showError(message) {
  $("request-error").hidden = !message;
  $("request-error").textContent = message || "";
}

function render(run) {
  if (JSON.stringify(run) === JSON.stringify(current)) {
    syncForm();
    return;
  }
  if (run && run.id !== current?.id) {
    link.value = run.link;
    count.value = run.count;
  }
  current = run;
  const stage = run?.stages.find((item) => item.status === "running");
  $("run-status").textContent = stage ? labels[stage.id] : (runStatus[run?.status] || "就绪");
  $("run-status").dataset.status = run?.status || "idle";
  const byId = new Map(run?.stages.map(({id, status}) => [id, status]));
  for (const [id, {row, status}] of stageItems) {
    row.dataset.status = byId.get(id) || "pending";
    status.textContent = stageStatus[row.dataset.status];
  }
  if (!runHistory.viewing) renderResults(run);
  syncForm();
}

function renderResults(run, historical = false) {
  const clip = run?.clips[0];
  const stage = run?.stages.find((item) => item.status === "running");
  $("results-heading").textContent = historical ? "历史成片" : "成片";
  $("result-context").hidden = !historical;
  $("result-context").textContent = historical ? `任务 ${run.id.slice(0, 8)} · ${runStatus[run.status]}` : "";
  $("delivery-count").textContent = `${run?.delivered ?? 0} / ${run?.count ?? 1}`;
  $("placeholder").hidden = Boolean(clip);
  $("preview-hint").textContent = stage ? labels[stage.id] : (runStatus[run?.status] || "等待成片");
  player.hidden = !clip;
  $("result").hidden = !clip;
  $("result-message").hidden = Boolean(clip) && !run?.message;
  $("result-message").textContent = run?.message || (run ? "通过自检后显示成片。" : "暂无成片。");
  $("result-message").classList.toggle("error", run?.status === "incomplete");
  if (clip && clip.id !== clipId) {
    player.src = clip.preview_url;
    $("clip-title").textContent = clip.title;
    const {start, end} = clip.source_range;
    $("clip-detail").textContent = `自检通过 · ${Number(clip.duration_seconds).toFixed(1)} 秒 · 原片 ${start}–${end} 秒`;
    $("download").href = clip.download_url;
  } else if (!clip && clipId) {
    player.removeAttribute("src");
    player.load();
    $("download").removeAttribute("href");
  }
  clipId = clip?.id ?? null;
  trimEditor.showAiResult(run);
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
    fixtureLink = data.fixture_link;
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

fillFixture.addEventListener("click", () => {
  link.value = fixtureLink;
  link.focus();
});
form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (start.disabled) return;
  const body = JSON.stringify({link: link.value.trim(), count: count.valueAsNumber});
  requestVersion += 1;
  submitting = true;
  showError(null);
  syncForm();
  try {
    const response = await fetch("/api/run", {method: "POST", headers: {"Content-Type": "application/json"}, body});
    const data = await response.json();
    if (response.ok) {
      render(data.run);
      runHistory.followLatest();
    } else {
      showError(data.error);
    }
  } catch {
    showError("未收到提交结果，正在刷新本机任务状态。");
  } finally {
    submitting = false;
    syncForm();
  }
});
render(null);
refresh();
