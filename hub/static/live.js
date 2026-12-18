(() => {
  "use strict";

  function pad(value) {
    return String(value).padStart(2, "0");
  }

  // Deterministic local 24-hour time: YYYY-MM-DD HH:MM.
  function formatLocal(value, withSeconds) {
    if (value === null || value === undefined || value === "") return "—";
    const date = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    const base =
      `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
      `${pad(date.getHours())}:${pad(date.getMinutes())}`;
    return withSeconds ? `${base}:${pad(date.getSeconds())}` : base;
  }

  function formatAge(seconds) {
    if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return "—";
    const value = Number(seconds);
    if (value < 60) return `${Math.floor(value)} s`;
    if (value < 3600) return `${Math.floor(value / 60)} m`;
    if (value < 86400) return `${(value / 3600).toFixed(1)} h`;
    return `${(value / 86400).toFixed(1)} d`;
  }

  function make(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function makePill(text, className) {
    return make("span", `pill${className ? " " + className : ""}`, text);
  }

  // -- live operations ---------------------------------------------------
  function initOperations() {
    const table = document.querySelector("[data-live-operations]");
    if (!table) return;
    const rows = Array.from(table.querySelectorAll("tr[data-operation]"));

    function elapsedSeconds(started) {
      if (!started) return null;
      const stamp = new Date(started).getTime();
      if (Number.isNaN(stamp)) return null;
      return Math.max(0, Math.round((Date.now() - stamp) / 1000));
    }

    function renderElapsed() {
      for (const row of rows) {
        if (row.dataset.opStatus !== "running") continue;
        const started = row.dataset.opStarted;
        const duration = row.querySelector("[data-op-duration]");
        if (!duration) continue;
        const seconds = elapsedSeconds(started);
        if (seconds !== null) duration.textContent = `${seconds}s`;
      }
    }

    function applyStatus(row, status) {
      const previous = row.dataset.opStatus || "";
      row.dataset.opStatus = status && status.status ? String(status.status) : "";
      row.dataset.opStarted =
        status && status.status === "running" && status.started ? String(status.started) : "";

      const badge = row.querySelector("[data-op-badge]");
      if (badge) {
        badge.replaceChildren();
        if (status && status.status) {
          badge.append(make("span", `badge ${status.status}`, status.status));
        }
      }

      const duration = row.querySelector("[data-op-duration]");
      if (duration) {
        if (status && status.status === "running" && status.started) {
          const seconds = elapsedSeconds(status.started);
          duration.textContent = seconds === null ? "" : `${seconds}s`;
        } else if (status && status.duration_s !== null && status.duration_s !== undefined) {
          duration.textContent = `${status.duration_s}s`;
        } else {
          duration.textContent = "";
        }
      }

      const never = row.querySelector("[data-op-never]");
      if (never) never.hidden = Boolean(status);

      const error = row.querySelector("[data-op-error]");
      if (error) {
        const message = status && status.error ? String(status.error).split("\n")[0] : "";
        error.textContent = message;
        error.hidden = !message;
      }

      const output = row.querySelector("[data-op-output]");
      const outputText = row.querySelector("[data-op-output-text]");
      if (output && outputText) {
        const text = status && status.output ? String(status.output) : "";
        output.hidden = !text;
        if (outputText.textContent !== text) outputText.textContent = text;
      }

      const last = row.querySelector("[data-op-last]");
      if (last) {
        const stamp = status ? status.finished || status.started : null;
        last.textContent = stamp ? formatLocal(stamp) : "never";
      }

      const run = row.querySelector("[data-op-run]");
      if (run) run.disabled = Boolean(status && status.status === "running");

      if (previous === "running" && (!status || status.status !== "running")) {
        table.dispatchEvent(new CustomEvent("operations:finished", { detail: { row, status } }));
      }
    }

    let timer = null;
    async function poll() {
      let interval = 8000;
      try {
        const response = await fetch("/operations/status", {
          headers: { Accept: "application/json" },
          cache: "no-store",
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = await response.json();
        const operations = payload && payload.operations ? payload.operations : {};
        for (const row of rows) {
          const status = operations[row.dataset.operation] || null;
          applyStatus(row, status);
        }
        const anyRunning = rows.some((row) => row.dataset.opStatus === "running");
        interval = anyRunning ? 2000 : 10000;
      } catch (_error) {
        // Failed polls are silent and non-destructive.
        const anyRunning = rows.some((row) => row.dataset.opStatus === "running");
        interval = anyRunning ? 2000 : 10000;
      } finally {
        clearTimeout(timer);
        timer = setTimeout(poll, interval);
      }
    }

    setInterval(renderElapsed, 1000);
    renderElapsed();
    clearTimeout(timer);
    timer = setTimeout(poll, 1500);
    window.addEventListener("online", poll);
  }

  // -- health auto refresh ----------------------------------------------
  function updateServiceCard(card, service) {
    const status = card.querySelector("[data-service-status]");
    if (status) {
      status.replaceChildren();
      if (service.ok === null || service.ok === undefined) {
        status.append(makePill("no URL"));
      } else if (service.ok) {
        status.append(makePill(`ok ${service.status_code ?? ""}`.trim(), "ok"));
      } else {
        status.append(makePill(`failed${service.status_code ? " " + service.status_code : ""}`, "error"));
      }
    }
    const latency = card.querySelector("[data-service-latency]");
    if (latency) {
      latency.textContent =
        service.latency_ms === null || service.latency_ms === undefined ? "" : `${service.latency_ms} ms`;
    }
    const error = card.querySelector("[data-service-error]");
    if (error) {
      error.textContent = service.error || "";
      error.hidden = !service.error;
    }
    const manifest = card.querySelector("[data-service-manifest]");
    if (manifest) {
      manifest.replaceChildren();
      const data = service.manifest;
      if (data) {
        const version = data.version ? `v${data.version} · ` : "";
        const detail = (data.health && data.health.detail) || "no detail";
        manifest.append(make("p", "muted", `${version}${detail}`));
        const updated = data.data && data.data.updated_at;
        if (updated) manifest.append(make("p", "muted", `data ${formatLocal(updated)}`));
        const counts = data.data && data.data.counts;
        if (counts && typeof counts === "object" && !Array.isArray(counts)) {
          const text = Object.entries(counts).map(([key, value]) => `${key} ${value}`).join(" · ");
          if (text) manifest.append(make("p", "muted", text));
        }
      }
    }
    const manifestError = card.querySelector("[data-service-manifest-error]");
    if (manifestError) {
      manifestError.textContent = service.manifest_error ? `manifest: ${service.manifest_error}` : "";
      manifestError.hidden = !service.manifest_error;
    }
  }

  function renderHealthJobs(tbody, jobs) {
    tbody.replaceChildren();
    for (const job of jobs || []) {
      const tr = document.createElement("tr");
      const nameCell = document.createElement("td");
      nameCell.append(make("strong", "", job.name));
      if (job.stale) {
        nameCell.append(document.createTextNode(" "));
        nameCell.append(makePill("stale", "warn"));
      }
      const error = make("div", "muted", job.error || "");
      error.hidden = !job.error;
      nameCell.append(error);
      tr.append(nameCell);

      tr.append(make("td", "", job.schedule));
      const statusCell = document.createElement("td");
      let cls = "";
      if (job.status === "ok") cls = "ok";
      else if (job.status === "failed") cls = "error";
      else if (job.status === "running") cls = "warn";
      statusCell.append(makePill(job.status, cls));
      tr.append(statusCell);

      const finishedCell = document.createElement("td");
      if (job.finished) finishedCell.textContent = formatLocal(job.finished);
      else finishedCell.append(make("span", "muted", "never"));
      tr.append(finishedCell);

      tr.append(make("td", "", formatAge(job.age_s)));
      tbody.append(tr);
    }
  }

  function renderHealthSummary(container, summary) {
    container.replaceChildren();
    for (const item of summary || []) {
      const stat = make("div", "stat");
      stat.append(make("span", "value", item.value));
      stat.append(make("span", "label", item.label));
      container.append(stat);
    }
  }

  function renderWarnings(container, list, warnings) {
    if (!container || !list) return;
    list.replaceChildren();
    for (const warning of warnings || []) {
      const li = document.createElement("li");
      li.append(make("span", "muted", warning.source));
      li.append(document.createTextNode(` — ${warning.message}`));
      list.append(li);
    }
    container.hidden = !(warnings && warnings.length);
  }

  function initHealth() {
    const root = document.querySelector("[data-health-page]");
    if (!root) return;
    const generated = root.querySelector("[data-health-generated]");
    const warningsBox = root.querySelector("[data-health-warnings]");
    const warningsList = root.querySelector("[data-health-warnings-list]");
    const summary = root.querySelector("[data-health-summary]");
    const jobsBody = root.querySelector("[data-health-jobs]");
    const cards = Array.from(root.querySelectorAll("[data-service-card]"));

    async function refresh() {
      try {
        const response = await fetch("/health/data", {
          headers: { Accept: "application/json" },
          cache: "no-store",
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = await response.json();
        const health = payload.health || {};
        const inventory = payload.inventory || {};
        if (generated) generated.textContent = formatLocal(health.generated_at);
        const warnings = [...(health.warnings || []), ...(inventory.warnings || [])];
        renderWarnings(warningsBox, warningsList, warnings);
        if (summary) renderHealthSummary(summary, inventory.summary);
        for (const card of cards) {
          const service = (health.services || []).find(
            (item) => String(item.name) === card.dataset.serviceCard
          );
          if (service) updateServiceCard(card, service);
        }
        if (jobsBody) renderHealthJobs(jobsBody, health.jobs);
      } catch (_error) {
        // Keep the previous snapshot on a failed poll.
      } finally {
        setTimeout(refresh, 30000);
      }
    }

    setTimeout(refresh, 30000);
  }

  // -- feed filter / pagination enhancements ----------------------------
  function appendEvent(list, event) {
    const wrapper = make("div", "event");
    if (event.id !== undefined) wrapper.dataset.eventId = String(event.id);
    const badges = document.createElement("div");
    badges.append(makePill(event.severity, event.severity));
    badges.append(document.createTextNode(" "));
    badges.append(makePill(event.kind));
    if (event.subject) {
      badges.append(document.createTextNode(" "));
      badges.append(makePill(event.subject));
    }
    wrapper.append(badges);

    const title = document.createElement("div");
    if (event.url) {
      const link = make("a", "", event.title);
      link.href = event.url;
      link.target = "_blank";
      link.rel = "noreferrer";
      title.append(link);
    } else {
      title.textContent = event.title || "";
    }
    wrapper.append(title);

    const meta = formatLocal(event.created_at);
    wrapper.append(make("div", "meta", event.source ? `${meta} · ${event.source}` : meta));
    if (event.detail) wrapper.append(make("div", "muted", event.detail));
    list.append(wrapper);
  }

  function initFeed() {
    document.querySelectorAll("select[data-auto-submit]").forEach((select) => {
      select.addEventListener("change", () => {
        const form = select.form;
        if (!form) return;
        if (typeof form.requestSubmit === "function") form.requestSubmit();
        else form.submit();
      });
    });

    document.querySelectorAll("[data-load-more]").forEach((link) => {
      link.addEventListener("click", async (event) => {
        event.preventDefault();
        if (link.dataset.loading) return;
        const list = document.querySelector("[data-event-list]");
        if (!list) return;
        link.dataset.loading = "1";
        const base = link.dataset.dataUrl || "/changes/data";
        const offset = link.dataset.nextOffset || "0";
        const limit = link.dataset.limit || "100";
        const separator = base.includes("?") ? "&" : "?";
        const url = `${base}${separator}offset=${encodeURIComponent(offset)}&limit=${encodeURIComponent(limit)}`;
        try {
          const response = await fetch(url, {
            headers: { Accept: "application/json" },
            cache: "no-store",
          });
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          const events = await response.json();
          if (!Array.isArray(events)) throw new Error("invalid feed response");
          for (const item of events) appendEvent(list, item);
          if (events.length < Number(limit)) {
            link.remove();
            return;
          }
          const nextOffset = Number(offset) + events.length;
          link.dataset.nextOffset = String(nextOffset);
          const params = new URLSearchParams(window.location.search);
          params.set("offset", String(nextOffset));
          params.set("limit", String(limit));
          link.href = `${window.location.pathname}?${params.toString()}`;
        } catch (_error) {
          // Keep the link in place; the no-JS fallback still works.
        } finally {
          delete link.dataset.loading;
        }
      });
    });
  }

  function init() {
    initOperations();
    initHealth();
    initFeed();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
