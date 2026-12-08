"use strict";

function createRunHistory(onView, statusLabels) {
  const list = document.getElementById("history-list");
  const empty = document.getElementById("history-empty");
  const back = document.getElementById("show-latest");
  const error = document.getElementById("history-error");
  const dateFormat = new Intl.DateTimeFormat("zh-CN", {
    year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", second: "2-digit",
  });
  let recent = [];
  let latestId = null;
  let viewing = null;
  let version = 0;
  let rendered;

  function showError(message) {
    error.textContent = message;
    error.hidden = !message;
  }

  function redraw() {
    const signature = JSON.stringify([recent, latestId, viewing?.id]);
    if (signature === rendered) return;
    rendered = signature;
    back.hidden = !viewing;
    empty.hidden = recent.length > 0;
    empty.textContent = "还没有任务。";
    const focusedId = document.activeElement?.dataset.runId;
    list.replaceChildren(...recent.map((run) => {
      const row = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.runId = run.id;
      button.setAttribute("aria-pressed", String(run.id === (viewing?.id ?? latestId)));
      const name = document.createElement("span");
      const label = document.createElement("strong");
      const source = document.createElement("small");
      const counts = document.createElement("span");
      const timestamp = dateFormat.format(new Date(run.created_at));
      label.textContent = `${run.id === latestId ? "当前 · " : ""}${timestamp} · ${run.id.slice(0, 8)}`;
      source.textContent = run.link;
      source.className = "history-source";
      counts.textContent = `${statusLabels[run.status] ?? run.status} · ${run.delivered} / ${run.count}`;
      name.append(label, source);
      button.append(name, counts);
      button.addEventListener("click", () => view(run.id));
      row.append(button);
      if (run.id === focusedId) button.dataset.restoreFocus = "";
      return row;
    }));
    list.querySelector("[data-restore-focus]")?.focus({preventScroll: true});
  }

  function followLatest() {
    ++version;
    viewing = null;
    showError("");
    redraw();
    onView(null);
  }

  async function view(runId) {
    if (runId === latestId) {
      followLatest();
      return;
    }
    const requested = ++version;
    showError("");
    try {
      const response = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
      if (!response.ok) throw new Error();
      const {run} = await response.json();
      if (requested !== version) return;
      viewing = run;
      redraw();
      onView(run);
    } catch {
      if (requested === version) showError("无法打开此任务，请再试一次。");
    }
  }

  back.addEventListener("click", followLatest);
  return {
    get viewing() { return viewing !== null; },
    followLatest,
    update(runs, liveId) {
      recent = runs;
      latestId = liveId;
      if (viewing && viewing.id === latestId) followLatest();
      else redraw();
    },
  };
}
