"use strict";

// The one retained interval is always in original-recording time. No preview
// URL, edited-media time, or local file path is ever accepted as export input.
class TrimEditor {
  constructor({link, aiPlayer}) {
    const el = (id) => document.getElementById(id);
    Object.assign(this, {
      link, aiPlayer,
      screen: el("preview-screen"), player: el("trim-player"),
      heading: el("preview-heading"), tag: el("preview-tag"), caption: el("preview-caption"),
      original: el("prepare-original"), editAi: el("trim-ai"), previewAi: el("preview-ai"),
      editor: el("trim-editor"), origin: el("trim-origin"), track: el("trim-track"),
      seek: el("trim-seek"), inPoint: el("trim-in"), outPoint: el("trim-out"),
      start: el("trim-start"), end: el("trim-end"), length: el("trim-length"),
      position: el("trim-position"), total: el("trim-total"),
      play: el("trim-play"), save: el("trim-save"), status: el("trim-status"),
      outputs: el("trim-outputs"), list: el("trim-output-list"),
      mode: "ai", connected: false, busy: false, sourcePlayable: false,
    });
    this.original.addEventListener("click", () => this.openOriginal());
    this.editAi.addEventListener("click", () => this.openAiRange());
    this.previewAi.addEventListener("click", () => this.monitor("ai"));
    this.link.addEventListener("input", () => this.updateControls());
    this.save.addEventListener("click", () => this.exportRange());
    this.play.addEventListener("click", () => this.togglePlay());
    this.seek.addEventListener("input", () => this.seekTo(this.seek.valueAsNumber));
    for (const bound of [this.start, this.end]) {
      bound.addEventListener("input", () => this.adjustRange());
    }
    this.inPoint.addEventListener("input", () => this.dragBoundary("start", this.inPoint.valueAsNumber));
    this.outPoint.addEventListener("input", () => this.dragBoundary("end", this.outPoint.valueAsNumber));
    this.player.addEventListener("loadedmetadata", () => {
      if (this.mode !== "source") return;
      this.sourcePlayable = true;
      this.player.currentTime = this.draft.position;
      this.updateControls();
    });
    this.player.addEventListener("error", () => {
      if (this.mode === "source") this.sourcePlayable = false;
      this.message(this.mode === "source" ? "此原录播无法在浏览器中播放。" : "此手动成片不可播放。", true);
      this.updateControls();
    });
    this.player.addEventListener("play", () => {
      this.updateControls();
      const tick = () => {
        this.updatePosition();
        if (this.mode === "source" && !this.player.paused) this.frame = requestAnimationFrame(tick);
      };
      cancelAnimationFrame(this.frame);
      if (this.mode === "source") this.frame = requestAnimationFrame(tick);
    });
    this.player.addEventListener("pause", () => this.updateControls());
    this.player.addEventListener("timeupdate", () => this.updatePosition());
  }

  sync(run, connected) {
    this.run = run;
    this.connected = connected;
    this.updateControls();
  }

  showAiResult(run) {
    this.result = run;
    this.updateControls();
  }

  updateControls() {
    const locked = this.busy || !this.connected;
    const hasAi = Boolean(this.result?.clips?.length);
    const valid = this.draft && this.readRange();
    this.original.disabled = locked;
    this.editAi.disabled = locked || !hasAi;
    this.previewAi.hidden = !hasAi || this.mode === "ai";
    for (const field of [this.start, this.end, this.inPoint, this.outPoint]) field.disabled = this.busy;
    this.seek.disabled = !valid || this.busy;
    this.play.disabled = !valid || !this.sourcePlayable;
    this.save.disabled = locked || !valid || !this.sourcePlayable;
    this.play.textContent = this.mode === "source" && !this.player.paused ? "暂停" : "播放选段";
  }

  async openOriginal() {
    const link = this.link.value.trim();
    if (!link || !this.link.checkValidity()) {
      this.link.reportValidity();
      return;
    }
    await this.perform("正在准备原录播，不运行 AI 选片。", async () => {
      let source;
      const aiOriginal = this.run?.link === link && this.run.stages.some(
        ({id, status}) => id === "probe" && status === "done",
      );
      const acquiredId = this.draft?.source.link === link ? this.draft.source.id :
        aiOriginal ? this.run.source_id : null;
      if (acquiredId) {
        try {
          source = (await trimRequest(`/api/source/${acquiredId}`)).source;
        } catch (error) {
          if (error.status !== 404) throw error;
        }
      }
      if (!source) {
        source = (await trimRequest("/api/source", {link})).source;
        source = await trimWait("source", "source", source, ["queued", "preparing"]);
      }
      this.loadSource(source);
    });
  }

  async openAiRange() {
    const run = this.result;
    const clip = run?.clips?.[0];
    if (!clip) return;
    await this.perform("正在定位选片记录对应的原片区间。", async () => {
      const {source} = await trimRequest(`/api/source/${clip.source_id ?? run.source_id}`);
      this.loadSource(source, clip.source_range);
    });
  }

  loadSource(source, seed) {
    if (source.status !== "ready") throw new Error(source.message ?? "原录播还未就绪。");
    const duration = source.duration_seconds;
    const span = seed ?? {start: 0, end: Math.min(duration, 30)};
    if (!(span.start >= 0 && span.start < span.end && span.end <= duration)) {
      throw new Error("成片的原片区间与当前原录播不匹配，不能开剪。");
    }
    if (this.draft?.source.id !== source.id) this.sourcePlayable = false;
    this.draft = {source, span, position: span.start};
    for (const field of [this.start, this.end, this.seek, this.inPoint, this.outPoint]) field.max = duration;
    this.start.value = span.start;
    this.end.value = span.end;
    this.total.textContent = trimTime(duration);
    this.origin.textContent = seed ? "来自 AI 选片记录 · 拖动两端或输入秒数，点击轨道定位。" :
      "来自原录播 · 拖动两端或输入秒数，点击轨道定位。";
    this.editor.hidden = false;
    this.paintSpan();
    this.seekTo(span.start);
    this.message(null);
  }

  readRange() {
    const start = this.start.valueAsNumber;
    const end = this.end.valueAsNumber;
    const valid = this.start.validity.valid && this.end.validity.valid && start < end &&
      trimRound(start) === start && trimRound(end) === end;
    return valid ? {start, end} : null;
  }

  dragBoundary(which, value) {
    const span = this.draft.span;
    this.start.value = which === "start" ? Math.min(value, trimRound(span.end - 0.001)) : span.start;
    this.end.value = which === "end" ? Math.max(value, trimRound(span.start + 0.001)) : span.end;
    this.adjustRange(which);
  }

  adjustRange(which) {
    const span = this.readRange();
    this.track.toggleAttribute("data-invalid", !span);
    if (!span) {
      if (this.mode === "source") this.player.pause();
      this.length.textContent = "—";
      this.message("请在原片时长内设置起止时间，起点须小于终点。", true);
    } else {
      this.draft.span = span;
      this.paintSpan();
      this.seekTo(which ? span[which] : this.draft.position);
      this.message(null);
    }
    this.updateControls();
  }

  paintSpan() {
    const {span, source} = this.draft;
    this.track.removeAttribute("data-invalid");
    this.track.style.setProperty("--trim-from", `${span.start / source.duration_seconds * 100}%`);
    this.track.style.setProperty("--trim-to", `${span.end / source.duration_seconds * 100}%`);
    this.inPoint.value = span.start;
    this.outPoint.value = span.end;
    this.inPoint.setAttribute("aria-valuetext", trimTime(span.start));
    this.outPoint.setAttribute("aria-valuetext", trimTime(span.end));
    this.length.textContent = `保留 ${trimTime(span.end - span.start)}`;
  }

  seekTo(position) {
    this.monitor("source");
    this.player.pause();
    this.setPosition(position);
  }

  setPosition(position, seekVideo = true) {
    const {span} = this.draft;
    const bounded = Math.min(span.end, Math.max(span.start, position));
    this.draft.position = bounded;
    if (seekVideo) this.player.currentTime = bounded;
    this.seek.value = trimRound(bounded);
    this.seek.setAttribute("aria-valuetext", trimTime(bounded));
    this.position.textContent = trimTime(bounded);
  }

  updatePosition() {
    if (this.mode !== "source" || this.player.readyState < 1 || this.player.seeking) return;
    const time = this.player.currentTime;
    const {end} = this.draft.span;
    if (!this.player.paused && time >= end) {
      this.player.pause();
      this.setPosition(end);
    } else {
      this.setPosition(time, false);
    }
  }

  async togglePlay() {
    if (this.mode === "source" && !this.player.paused) {
      this.player.pause();
      return;
    }
    this.monitor("source");
    const {span, position} = this.draft;
    this.setPosition(position >= span.end - 0.001 ? span.start : position);
    try {
      await this.player.play();
    } catch (error) {
      if (error.name !== "AbortError") this.message("无法播放当前原片区间。", true);
    }
  }

  monitor(mode, edit) {
    if (this.mode === mode && mode === "ai") return;
    if (this.mode === mode && mode === "source" &&
        this.player.getAttribute("src") === this.draft.source.preview_url && !this.player.error) return;
    this.mode = mode;
    this.aiPlayer.pause();
    this.player.pause();
    this.screen.toggleAttribute("data-trim-preview", mode !== "ai");
    this.player.hidden = mode === "ai";
    this.player.controls = mode === "output";
    if (mode === "ai") {
      this.heading.textContent = "成片预览";
      this.tag.textContent = "中日双语 · MP4";
      this.caption.textContent = "成片保留来源音轨，内嵌日语／简体中文字幕。";
    } else {
      const isSource = mode === "source";
      this.heading.textContent = isSource ? "原片区间预览" : "手动成片预览";
      this.player.setAttribute("aria-label", this.heading.textContent);
      this.tag.textContent = isSource ? "原声 · 原片" : "中日双语 · MP4";
      this.caption.textContent = isSource ? "预览保留的原片区间，使用时间线播放；导出时烧录中日双语字幕。" :
        "此成片是独立 MP4；可回到时间线继续预览原片或另存一段。";
      const url = isSource ? this.draft.source.preview_url : edit.preview_url;
      if (this.player.getAttribute("src") !== url) this.player.src = url;
      else if (this.player.error) this.player.load();
    }
    this.updateControls();
  }

  async exportRange() {
    const span = this.readRange();
    if (!span || !this.draft) return;
    await this.perform("正在准备字幕并渲染，不运行 AI 选片。", async () => {
      let {edit} = await trimRequest("/api/trim", {source_id: this.draft.source.id, source_range: span});
      edit = await trimWait("trim", "edit", edit, ["queued", "running"]);
      if (edit.status !== "completed") throw new Error(edit.message ?? "未能生成双语成片。");
      this.showOutput(edit);
      this.message("双语成片已就绪，可预览或保存 MP4。原片和此前成片未被改动。");
    });
  }

  showOutput(edit) {
    const row = document.createElement("li");
    const title = document.createElement("small");
    const {start, end} = edit.source_range;
    title.textContent = `原片 ${trimTime(start)} – ${trimTime(end)}`;
    const actions = document.createElement("div");
    actions.className = "clip-actions";
    const preview = document.createElement("button");
    preview.type = "button";
    preview.className = "link-button";
    preview.textContent = "预览手动成片";
    preview.addEventListener("click", () => this.monitor("output", edit));
    const download = document.createElement("a");
    download.className = "download";
    download.href = edit.download_url;
    download.textContent = "保存 MP4";
    actions.append(preview, download);
    row.append(title, actions);
    this.list.prepend(row);
    this.outputs.hidden = false;
  }

  message(text, error = false) {
    this.status.hidden = !text;
    this.status.textContent = text ?? "";
    this.status.classList.toggle("error", error);
  }

  async perform(progress, action) {
    if (this.busy) return;
    this.busy = true;
    this.message(progress);
    this.updateControls();
    try {
      await action();
    } catch (error) {
      this.message(error.message, true);
    } finally {
      this.busy = false;
      this.updateControls();
    }
  }
}

const trimRound = (seconds) => Math.round(seconds * 1000) / 1000;
function trimTime(seconds) {
  const ms = Math.round(seconds * 1000);
  const hours = Math.floor(ms / 3600000);
  const minutes = String(Math.floor(ms / 60000) % 60).padStart(2, "0");
  const remainder = String(Math.floor(ms / 1000) % 60).padStart(2, "0");
  return `${hours ? `${hours}:` : ""}${minutes}:${remainder}.${String(ms % 1000).padStart(3, "0")}`;
}

async function trimRequest(path, body) {
  let response, data;
  try {
    response = await fetch(path, body && {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body),
    });
    data = await response.json();
  } catch {
    throw new Error("未收到本机剪辑台的结果，请检查连接。");
  }
  if (!response.ok) {
    const error = new Error(data.error ?? "手动剪辑请求未成功。");
    error.status = response.status;
    throw error;
  }
  return data;
}

async function trimWait(resource, key, item, pending) {
  while (pending.includes(item.status)) {
    await new Promise((resolve) => setTimeout(resolve, 350));
    item = (await trimRequest(`/api/${resource}/${item.id}`))[key];
  }
  return item;
}
