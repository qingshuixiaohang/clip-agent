"use strict";

// Kept intervals and the playhead are always in original-recording time.
// The same ordered list drives preview and export.
class TrimEditor {
  constructor({submitRecording, aiPlayer, aiResults}) {
    const el = (id) => document.getElementById(id);
    Object.assign(this, {
      submitRecording, aiPlayer, aiResults,
      screen: el("preview-screen"), player: el("trim-player"),
      heading: el("preview-heading"), tag: el("preview-tag"), caption: el("preview-caption"),
      original: el("prepare-original"),
      editor: el("trim-editor"), origin: el("trim-origin"), track: el("trim-track"),
      rail: el("trim-rail"), segments: el("trim-segments"),
      seek: el("trim-seek"), inPoint: el("trim-in"), outPoint: el("trim-out"),
      split: el("trim-split"), remove: el("trim-remove"),
      start: el("trim-start"), end: el("trim-end"), length: el("trim-length"),
      position: el("trim-position"), total: el("trim-total"),
      play: el("trim-play"), save: el("trim-save"), status: el("trim-status"),
      outputs: el("trim-outputs"), list: el("trim-output-list"),
      mode: "ai", connected: false, busy: false, sourcePlayable: false,
    });
    this.original.addEventListener("click", () => this.openOriginal());
    this.save.addEventListener("click", () => this.exportEdit());
    this.play.addEventListener("click", () => this.togglePlay());
    this.seek.addEventListener("input", () => this.seekTo(this.seek.valueAsNumber));
    this.split.addEventListener("click", () => this.splitAtPosition());
    this.remove.addEventListener("click", () => this.removeRange());
    this.segments.addEventListener("click", (event) => {
      const button = event.target.closest("button[data-range]");
      if (!button || this.busy) return;
      const index = Number(button.dataset.range);
      this.selectRange(index);
      this.pauseAt(this.selectedRange.start);
      this.message(null);
    });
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
    this.player.addEventListener("pause", () => {
      clearTimeout(this.cutTimer);
      this.updateControls();
    });
    this.player.addEventListener("waiting", () => clearTimeout(this.cutTimer));
    this.player.addEventListener("timeupdate", () => this.updatePosition());
    for (const event of ["playing", "seeked", "ratechange"]) {
      this.player.addEventListener(event, () => this.scheduleCut());
    }
  }

  sync(run, connected, pageChosen) {
    this.run = run;
    this.connected = connected;
    this.pageChosen = pageChosen;
    this.updateControls();
  }

  get selectedRange() {
    return this.draft?.ranges[this.draft.selected];
  }

  updateControls() {
    const locked = this.busy || !this.connected;
    const valid = this.readRange();
    this.original.disabled = locked || !this.pageChosen;
    for (const button of this.aiResults.querySelectorAll("[data-trim-ai]")) button.disabled = locked;
    for (const field of [this.start, this.end, this.inPoint, this.outPoint]) {
      field.disabled = this.busy || !this.selectedRange;
    }
    this.segments.toggleAttribute("inert", this.busy);
    this.seek.disabled = !valid || this.busy;
    this.play.disabled = !valid || !this.sourcePlayable || this.busy;
    this.remove.disabled = !this.selectedRange || this.busy;
    this.updateSplit();
    this.save.disabled = locked || !valid || !this.sourcePlayable;
    this.play.textContent = this.mode === "source" && !this.player.paused ? "暂停" : "播放保留区间";
  }

  splitIndex(position) {
    return this.draft?.ranges.findIndex(({start, end}) => start < position && position < end) ?? -1;
  }

  updateSplit() {
    this.split.disabled = this.busy || !this.sourcePlayable || !this.readRange() ||
      this.splitIndex(trimRound(this.draft.position)) < 0;
  }

  async openOriginal() {
    await this.perform("正在准备原录播，不运行 AI 选片。", async () => {
      const source = await this.submitRecording((link) => this.findOrPrepareOriginal(link));
      if (!source) {
        this.message(null);
        return;
      }
      this.loadSource(await trimWait("source", "source", source, ["queued", "preparing"]));
    });
  }

  async findOrPrepareOriginal(link) {
    const aiOriginal = this.run?.link === link && this.run.stages.some(
      ({id, status}) => id === "probe" && status === "done",
    );
    const acquiredId = this.draft?.source.link === link ? this.draft.source.id :
      aiOriginal ? this.run.source_id : null;
    if (acquiredId) {
      try {
        return (await workbenchRequest(`/api/source/${acquiredId}`)).source;
      } catch (error) {
        if (error.status !== 404) throw error;
      }
    }
    return (await workbenchRequest("/api/source", {link})).source;
  }

  async openAiRange(clip, sourceId) {
    await this.perform("正在定位选片记录对应的原片区间。", async () => {
      const {source} = await workbenchRequest(`/api/source/${sourceId}`);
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
    this.draft = {source, ranges: [span], selected: 0, position: span.start};
    for (const field of [this.seek, this.inPoint, this.outPoint]) field.max = duration;
    this.total.textContent = trimTime(duration);
    const page = new URL(source.link).searchParams.get("p");
    const origin = seed ? "来自 AI 选片记录" : "来自原录播";
    this.origin.textContent = `${origin}${page ? ` · P${page}` : ""} · 拖动边界或输入秒数。定位播放点切开，再选择要删除的区间。`;
    this.editor.hidden = false;
    this.paintRanges();
    this.pauseAt(span.start);
    this.message(null);
  }

  readRange() {
    if (!this.selectedRange) return null;
    const start = this.start.valueAsNumber;
    const end = this.end.valueAsNumber;
    const valid = this.start.validity.valid && this.end.validity.valid && start < end &&
      trimRound(start) === start && trimRound(end) === end;
    return valid ? {start, end} : null;
  }

  dragBoundary(which, value) {
    const span = this.selectedRange;
    this.start.value = which === "start" ?
      Math.max(Number(this.start.min), Math.min(value, trimRound(span.end - 0.001))) : span.start;
    this.end.value = which === "end" ?
      Math.min(Number(this.end.max), Math.max(value, trimRound(span.start + 0.001))) : span.end;
    this.adjustRange(which);
  }

  adjustRange(which) {
    const span = this.readRange();
    this.track.toggleAttribute("data-invalid", !span);
    if (!span) {
      if (this.mode === "source") this.player.pause();
      this.length.textContent = "—";
      this.message("起点须小于终点，且不能超出原片或与相邻区间重叠。", true);
    } else {
      this.draft.ranges[this.draft.selected] = span;
      this.paintRanges();
      this.pauseAt(which ? span[which] : Math.min(span.end, Math.max(span.start, this.draft.position)));
      this.message(null);
    }
    this.updateControls();
  }

  selectRange(index) {
    this.draft.selected = index;
    this.paintRanges();
  }

  paintRanges() {
    const {ranges, selected, source} = this.draft;
    const duration = source.duration_seconds;
    const span = this.selectedRange;
    this.track.removeAttribute("data-invalid");
    this.rail.replaceChildren();
    // Keep the same buttons when only selection/boundaries change, so keyboard focus stays put.
    while (this.segments.childElementCount > ranges.length) this.segments.lastElementChild.remove();
    ranges.forEach(({start, end}, i) => {
      const block = document.createElement("span");
      block.className = "trim-retained";
      block.style.left = `${start / duration * 100}%`;
      block.style.width = `${(end - start) / duration * 100}%`;
      block.toggleAttribute("data-selected", i === selected);
      this.rail.append(block);
      const button = this.segments.children[i] ?? this.segments.appendChild(document.createElement("button"));
      button.type = "button";
      button.dataset.range = i;
      button.textContent = `${i + 1} · ${trimTime(start)} – ${trimTime(end)}`;
      button.setAttribute("aria-pressed", i === selected);
    });
    this.start.min = this.end.min = ranges[selected - 1]?.end ?? 0;
    this.start.max = this.end.max = ranges[selected + 1]?.start ?? duration;
    this.start.value = span?.start ?? "";
    this.end.value = span?.end ?? "";
    this.inPoint.value = span?.start ?? 0;
    this.outPoint.value = span?.end ?? 0;
    this.inPoint.setAttribute("aria-valuetext", trimTime(this.inPoint.valueAsNumber));
    this.outPoint.setAttribute("aria-valuetext", trimTime(this.outPoint.valueAsNumber));
    const total = ranges.reduce((sum, {start, end}) => sum + end - start, 0);
    this.length.textContent = ranges.length ? `保留 ${trimTime(total)}` : "没有保留区间";
    this.updateControls();
  }

  get playhead() {
    return this.mode === "source" && !this.player.paused && !this.player.seeking ?
      this.player.currentTime : this.draft.position;
  }

  splitAtPosition() {
    const position = trimRound(this.playhead);
    const index = this.splitIndex(position);
    if (index < 0 || !this.readRange()) return;
    const {start, end} = this.draft.ranges[index];
    this.draft.ranges.splice(index, 1, {start, end: position}, {start: position, end});
    this.selectRange(index + 1);
    this.pauseAt(position);
    this.message(null);
  }

  removeRange() {
    const {ranges, selected} = this.draft;
    const position = this.playhead;
    if (!this.selectedRange) return;
    const [removed] = ranges.splice(selected, 1);
    this.selectRange(Math.min(selected, ranges.length - 1));
    if (!ranges.length) {
      if (this.mode === "source") this.player.pause();
      this.message("没有保留区间，不能导出。可从原片或 AI 成片重新开剪。");
      return;
    }
    if (position >= removed.start && position <= removed.end) {
      if (ranges[selected]) this.setPosition(ranges[selected].start, true);
      else this.pauseAt(ranges.at(-1).end);
    }
    this.scheduleCut();
    this.message(null);
  }

  seekTo(position) {
    const {ranges} = this.draft;
    let index = ranges.findIndex(({end}) => position < end);
    if (index < 0) index = ranges.length - 1;
    const span = ranges[index];
    if (!span) return;
    if (index !== this.draft.selected) this.selectRange(index);
    this.pauseAt(Math.min(span.end, Math.max(span.start, position)));
  }

  pauseAt(position) {
    this.monitor("source");
    this.player.pause();
    const {ranges} = this.draft;
    const isKept = ranges.some(({start, end}) => start <= position && position < end);
    const ending = isKept ? null : ranges.find(({end}) => position === end);
    // The playhead can sit exactly on an out-point while the monitor shows
    // the preceding kept frame, not the first frame on the discarded side.
    this.player.currentTime = ending ? Math.max(ending.start, position - 0.001) : position;
    this.setPosition(position);
  }

  setPosition(position, seekVideo = false) {
    this.draft.position = position;
    if (seekVideo && this.mode === "source") this.player.currentTime = position;
    this.seek.value = trimRound(position);
    this.seek.setAttribute("aria-valuetext", trimTime(position));
    this.position.textContent = trimTime(position);
    this.updateSplit();
  }

  scheduleCut() {
    clearTimeout(this.cutTimer);
    if (this.mode !== "source" || this.player.paused || this.player.seeking || this.player.readyState < 3) return;
    const time = this.player.currentTime;
    const {ranges} = this.draft;
    // requestAnimationFrame may be throttled in a background preview pane.
    const edge = ranges.find((span, i) => time < span.end && span.end !== ranges[i + 1]?.start);
    if (!edge) {
      this.updatePosition();
      return;
    }
    const wait = (edge.end - time - trimLead(edge)) / this.player.playbackRate;
    this.cutTimer = setTimeout(() => {
      this.updatePosition();
      this.scheduleCut();
    }, Math.max(8, wait * 1000));
  }

  updatePosition() {
    if (this.mode !== "source" || this.player.paused || this.player.seeking || this.player.readyState < 1) return;
    const time = this.player.currentTime;
    const {ranges} = this.draft;
    if (!ranges.length) return;
    const index = ranges.findIndex(({end}) => time < end);
    if (index < 0) {
      this.pauseAt(ranges.at(-1).end);
      return;
    }
    const {start, end} = ranges[index];
    const following = ranges[index + 1];
    if (time < start - 0.001) {
      this.setPosition(start, true);
    } else if (end !== following?.start && end - time <= trimLead({start, end})) {
      // Seek one display tick ahead of a gap so a deleted frame does not flash.
      if (following) this.setPosition(following.start, true);
      else this.pauseAt(end);
    } else {
      this.setPosition(time);
    }
  }

  async togglePlay() {
    if (this.mode === "source" && !this.player.paused) {
      this.player.pause();
      return;
    }
    this.monitor("source");
    const {ranges, position} = this.draft;
    const next = ranges.find(({end}) => position < end);
    this.setPosition(next ? Math.max(position, next.start) : ranges[0].start, true);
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

  async exportEdit() {
    if (!this.readRange()) return;
    const {source, ranges} = this.draft;
    await this.perform("正在准备字幕并渲染，不运行 AI 选片。", async () => {
      let {edit} = await workbenchRequest("/api/trim", {source_id: source.id, source_ranges: ranges});
      edit = await trimWait("trim", "edit", edit, ["queued", "running"]);
      if (edit.status !== "completed") throw new Error(edit.message ?? "未能生成双语成片。");
      this.showOutput(edit);
      this.message("双语成片已就绪，可预览或保存 MP4。原片和此前成片未被改动。");
    });
  }

  showOutput(edit) {
    const row = document.createElement("li");
    const title = document.createElement("small");
    const ranges = edit.source_ranges.map(({start, end}) => `${trimTime(start)} – ${trimTime(end)}`);
    title.textContent = `原片 ${ranges.join("、")}`;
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
const trimLead = ({start, end}) => Math.min(0.032, (end - start) / 2);
function trimTime(seconds) {
  const ms = Math.round(seconds * 1000);
  const hours = Math.floor(ms / 3600000);
  const minutes = String(Math.floor(ms / 60000) % 60).padStart(2, "0");
  const remainder = String(Math.floor(ms / 1000) % 60).padStart(2, "0");
  return `${hours ? `${hours}:` : ""}${minutes}:${remainder}.${String(ms % 1000).padStart(3, "0")}`;
}

async function workbenchRequest(path, body) {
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
    const error = new Error(data.error ?? "剪辑台请求未成功。");
    error.status = response.status;
    if (response.status === 422) error.pages = data.pages;
    throw error;
  }
  return data;
}

async function trimWait(resource, key, item, pending) {
  while (pending.includes(item.status)) {
    await new Promise((resolve) => setTimeout(resolve, 350));
    item = (await workbenchRequest(`/api/${resource}/${item.id}`))[key];
  }
  return item;
}
