(() => {
  "use strict";

  const dataEl = document.getElementById("analytics-data");
  if (!dataEl) return;

  const csrfMeta = document.querySelector('meta[name="csrf-token"]');
  const csrf = csrfMeta ? csrfMeta.content : "";
  const analyticsRoot = document.getElementById("analytics");
  const canGenerate = analyticsRoot && analyticsRoot.dataset.canGenerate !== "false";

  const state = {
    data: { tools: [], runs: [] },
    allRuns: [],
    recipeId: null,
    filters: { categories: new Set() },
    pollTimer: null,
    visibleEntries: [],
    previewIndex: -1,
    previewSeq: 0,
    previewTrigger: null,
  };

  const els = {
    recipeSelect: document.getElementById("recipe-select"),
    downloadVisible: document.getElementById("download-visible-button"),
    controls: document.getElementById("param-controls"),
    note: document.getElementById("recipe-note"),
    generate: document.getElementById("generate-button"),
    refresh: document.getElementById("refresh-button"),
    importButton: document.getElementById("import-button"),
    status: document.getElementById("analytics-status"),
    error: document.getElementById("analytics-error"),
    gallery: document.getElementById("gallery"),
    empty: document.getElementById("gallery-empty"),
    categoryFilters: document.getElementById("category-filters"),
    previewDialog: document.getElementById("preview-dialog"),
    previewTitle: document.getElementById("preview-title"),
    previewMeta: document.getElementById("preview-meta"),
    previewCounter: document.getElementById("preview-counter"),
    previewCaption: document.getElementById("preview-caption"),
    previewBody: document.getElementById("preview-body"),
    previewSettings: document.getElementById("preview-settings"),
    previewSettingsDetails: document.getElementById("preview-settings-details"),
    previewVariants: document.getElementById("preview-variants"),
    previewDownload: document.getElementById("preview-download"),
    previewSidecarDownload: document.getElementById("preview-sidecar-download"),
    previewClose: document.getElementById("preview-close"),
    previewPrev: document.getElementById("preview-prev"),
    previewNext: document.getElementById("preview-next"),
  };

  function h(tag, attrs, children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = String(value);
      else if (key === "text") node.textContent = String(value);
      else if (key === "dataset") Object.assign(node.dataset, value);
      else if (key.startsWith("on") && typeof value === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else {
        node.setAttribute(key, value === true ? "" : String(value));
      }
    }
    const list = Array.isArray(children) ? children : children === undefined ? [] : [children];
    for (const child of list) {
      if (child === null || child === undefined) continue;
      if (child instanceof Node) node.append(child);
      else node.append(document.createTextNode(String(child)));
    }
    return node;
  }

  // One statistics tool produces every chart family (stats, animations,
  // countries), so there is no tool selection any more.
  function currentTool() {
    return (state.data.tools || [])[0] || null;
  }

  function currentRecipe() {
    const tool = currentTool();
    if (!tool) return null;
    return (tool.recipes || []).find((recipe) => recipe.id === state.recipeId) || null;
  }

  function setStatus(text, kind, detail) {
    if (!els.status) return;
    els.status.replaceChildren();
    const pillKind = kind === "running" ? "warn" : kind;
    const classes = "pill" + (pillKind ? " " + pillKind : "");
    els.status.append(h("span", { class: classes, text }));
    if (detail) els.status.append(h("span", { class: "muted", text: detail }));
  }

  function showError(message) {
    if (!els.error) return;
    els.error.textContent = String(message || "Unknown error");
    els.error.hidden = false;
  }

  function hideError() {
    if (!els.error) return;
    els.error.textContent = "";
    els.error.hidden = true;
  }

  function setBusy(busy) {
    if (els.generate) {
      els.generate.disabled = busy;
      els.generate.textContent = busy ? "Generating…" : "Generate";
    }
    if (els.importButton) els.importButton.disabled = busy;
  }

  function formatTime(value) {
    if (!value) return "unknown time";
    const date = value instanceof Date ? value : new Date(value);
    if (Number.isNaN(date.getTime())) return String(value);
    const pad = (number) => String(number).padStart(2, "0");
    return (
      `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
      `${pad(date.getHours())}:${pad(date.getMinutes())}`
    );
  }

  function summarizeParams(params) {
    if (!params || typeof params !== "object") return "";
    const parts = [];
    for (const [key, value] of Object.entries(params)) {
      if (value === null || value === undefined || value === "") continue;
      if (Array.isArray(value)) {
        if (!value.length) continue;
        parts.push(`${key}=${value.join(",")}`);
      } else if (value !== false) {
        parts.push(`${key}=${value}`);
      }
    }
    return parts.join(" · ");
  }

  function artifactUrl(run, artifact) {
    const slug = encodeURIComponent(run.tool_slug);
    const runId = run.imported ? "imported" : encodeURIComponent(run.id);
    const relative = String(artifact.path || artifact.name || "");
    const path = relative.split("/").map(encodeURIComponent).join("/");
    return `/analytics/artifact/${slug}/${runId}/${path}`;
  }

  // Mirror of artifact_caption() in analytics_spec.py, used for runs cached
  // before captions were stored in their manifests.
  const VARIANT_TOKENS = new Set(["clean", "unclean", "timeline", "data"]);

  function normalizeArtifactClass(name) {
    const base = String(name || "").split("/").pop() || "";
    const stem = base.replace(/\.[^.]*$/, "").toLowerCase();
    const tokens = stem.split(/[_-]+/).filter(Boolean);
    const kept = tokens.filter((token) => !VARIANT_TOKENS.has(token));
    const classId = (kept.length ? kept : tokens).join("-");
    // Mirror _canonical_image_class in analytics_spec.py: per-year
    // negative-host-effect files (…-all-<year>) share the by-year class;
    // the year stays in the filename/title and sidecar settings.
    return /^negative-host-effect-all-\d{4}$/.test(classId)
      ? "negative-host-effect-all-by-year"
      : classId;
  }

  function captionFor(artifact) {
    if (artifact && artifact.caption) return artifact.caption;
    const captions = state.data.captions || {};
    const classes = captions.classes || {};
    const kinds = captions.kinds || {};
    const classId = normalizeArtifactClass(artifact && (artifact.name || artifact.path));
    if (classes[classId]) return classes[classId];
    if (classId.split("-").includes("edges") && kinds.edges) return kinds.edges;
    return (artifact && kinds[artifact.kind]) || kinds.other || "";
  }

  function dirAndStem(artifact) {
    const relative = String((artifact && (artifact.path || artifact.name)) || "");
    const parts = relative.split("/");
    const base = parts.pop() || "";
    return {
      dir: parts.join("/"),
      stem: base.replace(/\.[^.]*$/, "").toLowerCase(),
    };
  }

  // Clean/unclean counterparts: upstream names the unclean variant with an
  // `unclean_` prefix (clean files carry no marker); the sidecar meta, when
  // present, says the variant explicitly. Both share one core stem.
  function variantOf(artifact) {
    const metaVariant = artifact && artifact.meta && artifact.meta.variant;
    if (metaVariant === "clean" || metaVariant === "unclean") return metaVariant;
    const { stem } = dirAndStem(artifact);
    return stem.split(/[_-]+/).includes("unclean") ? "unclean" : "clean";
  }

  function variantKey(artifact) {
    const { dir, stem } = dirAndStem(artifact);
    const core = stem
      .split(/[_-]+/)
      .filter((token) => token && token !== "clean" && token !== "unclean");
    return `${dir}/${core.join("_")}`;
  }

  // The clean/unclean pair an image belongs to within its run (either may
  // be null when only one variant was generated).
  function variantGroupFor(run, artifact) {
    const group = { clean: null, unclean: null };
    if (!artifact || artifact.kind !== "image") return group;
    const key = variantKey(artifact);
    for (const candidate of (run && run.artifacts) || []) {
      if (candidate.kind !== "image") continue;
      if (variantKey(candidate) !== key) continue;
      const variant = variantOf(candidate);
      if (!group[variant]) group[variant] = candidate;
    }
    return group;
  }

  // The .txt sidecar belonging to an image: attached server-side on newer
  // runs, matched by directory + stem on runs cached before pairing existed.
  function sidecarFor(run, artifact) {
    if (!artifact || artifact.kind !== "image") return null;
    if (artifact.sidecar) {
      return {
        name: artifact.sidecar.name,
        path: artifact.sidecar.path,
        description: artifact.description || "",
        meta: artifact.meta || null,
      };
    }
    const { dir, stem } = dirAndStem(artifact);
    const found = (run.artifacts || []).find((candidate) => {
      if (candidate.kind !== "text") return false;
      if (!String(candidate.name || "").toLowerCase().endsWith(".txt")) return false;
      const other = dirAndStem(candidate);
      return other.dir === dir && other.stem === stem;
    });
    return found ? { name: found.name, path: found.path, description: "", meta: null } : null;
  }

  function parseSidecarHeader(text) {
    const meta = {};
    for (const line of String(text || "").split("\n")) {
      if (line.trim() === "# ---") break;
      if (!line.startsWith("# ")) break;
      const body = line.slice(2).trim();
      const colon = body.indexOf(":");
      if (colon <= 0) continue;
      meta[body.slice(0, colon).trim()] = body.slice(colon + 1).trim();
    }
    return meta;
  }

  function stripSidecarHeader(text) {
    const value = String(text || "");
    if (!value.startsWith("# ")) return value;
    const lines = value.split("\n");
    const separator = lines.findIndex((line) => line.trim() === "# ---");
    if (separator >= 0) return lines.slice(separator + 1).join("\n");
    let index = 0;
    while (index < lines.length && lines[index].startsWith("# ")) index += 1;
    return lines.slice(index).join("\n");
  }

  // -- controls ----------------------------------------------------------

  function renderRecipeOptions() {
    const tool = currentTool();
    els.recipeSelect.replaceChildren();
    const recipes = tool && Array.isArray(tool.recipes) ? tool.recipes : [];
    for (const recipe of recipes) {
      els.recipeSelect.append(h("option", { value: recipe.id, text: recipe.title }));
    }
    const preferred = recipes.find((recipe) => recipe.id === "sa3.all");
    state.recipeId = recipes.length ? (preferred || recipes[0]).id : null;
    if (state.recipeId) els.recipeSelect.value = state.recipeId;
    renderControls();
  }

  function buildSlider(param) {
    const field = h("div", { class: "field" }, [
      h("label", { for: `field-${param.name}`, text: param.label }),
    ]);
    const row = h("div", { class: "check" });
    const nullable = Boolean(param.nullable);
    let toggle = null;
    let enabled = true;
    if (nullable) {
      enabled = param.default !== null && param.default !== undefined;
      toggle = h("input", { type: "checkbox", id: `enable-${param.name}`, "data-enable": param.name });
      toggle.checked = enabled;
      row.append(toggle, h("span", { text: "set" }));
    }
    const fallback = param.min === null || param.min === undefined ? 0 : param.min;
    const value = param.default === null || param.default === undefined ? fallback : param.default;
    const range = h("input", {
      type: "range",
      id: `field-${param.name}`,
      "data-param": param.name,
      min: param.min,
      max: param.max,
      step: param.step,
      value,
    });
    range.disabled = !enabled;
    const output = h("output", { text: String(value) });
    range.addEventListener("input", () => {
      output.textContent = range.value;
    });
    if (toggle) {
      toggle.addEventListener("change", () => {
        range.disabled = !toggle.checked;
      });
    }
    row.append(range, output);
    field.append(row);
    if (param.help) field.append(h("div", { class: "hint", text: param.help }));
    return field;
  }

  function buildSelect(param) {
    const field = h("div", { class: "field" }, [
      h("label", { for: `field-${param.name}`, text: param.label }),
    ]);
    const select = h("select", { id: `field-${param.name}`, "data-param": param.name });
    const choices = param.choices || [];
    const hasBlank = choices.some((choice) => choice.value === "");
    if ((param.nullable || param.default === "") && !hasBlank) {
      select.append(h("option", { value: "", text: "(none)" }));
    }
    for (const choice of choices) {
      select.append(h("option", { value: choice.value, text: choice.label }));
    }
    const desired = param.default === null || param.default === undefined ? "" : String(param.default);
    select.value = desired;
    if (select.value !== desired) select.selectedIndex = 0;
    field.append(select);
    if (param.help) field.append(h("div", { class: "hint", text: param.help }));
    return field;
  }

  function buildField(param) {
    if (param.type === "multiselect") {
      const field = h("fieldset");
      field.append(h("legend", { text: param.label }));
      const checks = h("div", { class: "checks" });
      const selected = new Set(Array.isArray(param.default) ? param.default : []);
      for (const choice of param.choices || []) {
        const checkbox = h("input", {
          type: "checkbox",
          name: `param_${param.name}`,
          value: choice.value,
          "data-param": param.name,
        });
        checkbox.checked = selected.has(choice.value);
        checks.append(h("label", { class: "check" }, [checkbox, choice.label]));
      }
      field.append(checks);
      if (param.help) field.append(h("div", { class: "hint", text: param.help }));
      return field;
    }

    if (param.type === "checkbox") {
      const checkbox = h("input", {
        type: "checkbox",
        id: `field-${param.name}`,
        "data-param": param.name,
      });
      checkbox.checked = Boolean(param.default);
      const field = h("div", { class: "field" }, [
        h("label", { class: "check" }, [checkbox, param.label]),
      ]);
      if (param.help) field.append(h("div", { class: "hint", text: param.help }));
      return field;
    }

    if (param.type === "slider") return buildSlider(param);
    if (param.type === "select" || param.type === "meeting" || param.type === "file") {
      return buildSelect(param);
    }

    const field = h("div", { class: "field" }, [
      h("label", { for: `field-${param.name}`, text: param.label }),
    ]);
    field.append(
      h("input", {
        type: "text",
        id: `field-${param.name}`,
        "data-param": param.name,
        value: param.default === null || param.default === undefined ? "" : param.default,
        placeholder: param.help || "",
      })
    );
    if (param.help) field.append(h("div", { class: "hint", text: param.help }));
    return field;
  }

  function renderControls() {
    if (!els.controls || !els.note) return;
    els.controls.replaceChildren();
    els.note.replaceChildren();
    const recipe = currentRecipe();
    if (!recipe) return;
    if (recipe.description) els.note.append(h("div", { text: recipe.description }));
    if (recipe.warn) els.note.append(h("div", { class: "warn-text", text: recipe.warn }));
    for (const param of recipe.params) els.controls.append(buildField(param));
  }

  function collectParams() {
    const recipe = currentRecipe();
    const params = {};
    if (!recipe) return params;
    for (const param of recipe.params) {
      const nodes = els.controls.querySelectorAll(`[data-param="${param.name}"]`);
      if (param.type === "multiselect") {
        params[param.name] = Array.from(nodes)
          .filter((node) => node.checked)
          .map((node) => node.value);
      } else if (param.type === "checkbox") {
        params[param.name] = nodes.length ? nodes[0].checked : false;
      } else if (param.type === "slider" && param.nullable) {
        const toggle = els.controls.querySelector(`[data-enable="${param.name}"]`);
        params[param.name] = toggle && !toggle.checked ? "" : nodes[0] ? nodes[0].value : "";
      } else {
        params[param.name] = nodes[0] ? nodes[0].value : "";
      }
    }
    return params;
  }

  // -- generate / poll ---------------------------------------------------

  async function generate() {
    const tool = currentTool();
    const recipe = currentRecipe();
    if (!tool || !recipe) return;
    hideError();
    setBusy(true);
    setStatus(`Starting ${recipe.title}…`, "running");

    const params = collectParams();
    const body = new URLSearchParams();
    body.set("tool", tool.slug);
    body.set("recipe", recipe.id);
    for (const param of recipe.params) {
      const key = `param_${param.name}`;
      const value = params[param.name];
      if (param.type === "multiselect") {
        const items = Array.isArray(value) ? value : [];
        if (!items.length) body.append(key, "");
        for (const item of items) body.append(key, item);
      } else if (param.type === "checkbox") {
        body.set(key, value ? "true" : "false");
      } else {
        body.set(key, value === null || value === undefined ? "" : String(value));
      }
    }

    try {
      const response = await fetch("/analytics/generate", {
        method: "POST",
        body,
        headers: { Accept: "application/json", "X-CSRF-Token": csrf },
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) {
        showError(payload.error || `Generation failed (HTTP ${response.status}).`);
        setStatus("Request rejected", "error");
        setBusy(false);
        return;
      }
      setStatus(`Running ${recipe.title}`, "running", payload.run && payload.run.id);
      pollRun(payload.run);
    } catch (error) {
      showError(`Could not start the run: ${error}`);
      setStatus("Request failed", "error");
      setBusy(false);
    }
  }

  async function pollRun(run) {
    clearTimeout(state.pollTimer);
    if (!run || !run.id) {
      showError("The server did not return a run identifier.");
      setStatus("Request failed", "error");
      setBusy(false);
      return;
    }
    const url = `/analytics/status/${encodeURIComponent(run.tool_slug)}/${encodeURIComponent(run.id)}`;
    let manifest;
    try {
      const response = await fetch(url, {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      manifest = await response.json();
    } catch (error) {
      showError(`Could not read run status: ${error}`);
      setStatus("Status check failed", "error");
      setBusy(false);
      return;
    }

    if (manifest.status === "running") {
      // Progress: elapsed time, files written so far, and the last line
      // of the command's streamed output (a stage/step indicator).
      const started = manifest.created_at ? new Date(manifest.created_at).getTime() : NaN;
      const elapsed = Number.isFinite(started) ? `${Math.round((Date.now() - started) / 1000)}s` : "";
      const tailLines = String(manifest.output_tail || "").split("\n").filter((line) => line.trim());
      let lastLine = tailLines.length ? tailLines[tailLines.length - 1].trim() : "";
      if (lastLine.length > 120) lastLine = `…${lastLine.slice(-119)}`;
      const parts = [manifest.id, elapsed];
      if (manifest.artifacts_sofar) parts.push(`${manifest.artifacts_sofar} file(s) so far`);
      if (lastLine) parts.push(lastLine);
      setStatus(
        `Running ${manifest.recipe_title || run.recipe_title}…`,
        "running",
        parts.filter(Boolean).join(" · ")
      );
      state.pollTimer = setTimeout(() => pollRun(run), 1000);
      return;
    }

    setBusy(false);
    if (manifest.status === "ok") {
      const count = (manifest.artifacts || []).length;
      setStatus("Finished", "ok", `${manifest.duration_s ?? "?"}s · ${count} artifact(s)`);
    } else {
      setStatus("Failed", "error", `${manifest.duration_s ?? "?"}s`);
      showError(manifest.error || "The command failed.");
    }
    await loadRuns();
  }

  // -- gallery -----------------------------------------------------------

  function chipButton(label, active, onClick) {
    const button = h("button", {
      type: "button",
      class: `chip${active ? " active" : ""}`,
      text: label,
      "aria-pressed": active ? "true" : "false",
    });
    button.addEventListener("click", onClick);
    return button;
  }

  function renderFilters() {
    if (!els.categoryFilters) return;
    const selected = state.filters.categories;
    els.categoryFilters.replaceChildren();
    els.categoryFilters.append(
      chipButton("All", selected.size === 0, () => {
        selected.clear();
        renderFilters();
        renderGallery();
      })
    );
    const categories = state.data.categories || [];
    for (const category of categories) {
      const active = selected.has(category.value);
      els.categoryFilters.append(
        chipButton(category.label, active, () => {
          if (selected.has(category.value)) selected.delete(category.value);
          else selected.add(category.value);
          renderFilters();
          renderGallery();
        })
      );
    }
  }

  function buildTile(run, artifact, index) {
    const url = artifactUrl(run, artifact);
    const caption = artifact.description || captionFor(artifact);
    const tile = h("div", {
      class: "tile",
      title: caption ? `${artifact.title}\n${caption}` : artifact.title,
    });
    // The thumb button stretches over the whole tile (see CSS), so the
    // tile still opens the preview with one click / tab stop, while the
    // sidecar download link sits on top of the thumbnail.
    const thumb = h("button", {
      type: "button",
      class: "thumb thumb-button",
      "aria-label": `Open ${artifact.title || artifact.name}`,
    });
    if (artifact.kind === "image") {
      thumb.append(h("img", { src: url, alt: artifact.title, loading: "lazy" }));
    } else {
      const glyph =
        artifact.kind === "table"
          ? "▤"
          : artifact.kind === "text"
            ? "TXT"
            : artifact.kind === "graph"
              ? "GEXF"
              : "FILE";
      thumb.append(h("span", { class: "glyph", text: glyph }));
    }
    const meta = `${run.recipe_title}`;
    const when =
      run.imported && artifact.mtime
        ? `source ${formatTime(artifact.mtime)}`
        : formatTime(run.created_at);
    const bodyChildren = [
      h("div", { class: "name", text: artifact.title || artifact.name }),
      h("div", { class: "meta", text: meta }),
      h("div", { class: "meta", text: when }),
    ];
    const variants = variantGroupFor(run, artifact);
    if (variants.clean && variants.unclean) {
      bodyChildren.push(h("div", { class: "meta", text: "clean + unclean variants" }));
    }
    if (caption) bodyChildren.push(h("div", { class: "caption", text: caption }));
    tile.append(thumb, h("div", { class: "body" }, bodyChildren));
    thumb.addEventListener("click", () => openPreview(run, artifact, index, thumb));
    const sidecar = sidecarFor(run, artifact);
    if (sidecar) {
      tile.append(
        h("a", {
          class: "data-link",
          href: artifactUrl(run, sidecar),
          download: sidecar.name || "data.txt",
          title: `Download data file ${sidecar.name || ""}`,
          text: "⤓ .txt",
        })
      );
    }
    return tile;
  }

  function renderGallery() {
    const entries = [];
    for (const run of state.allRuns || []) {
      // .txt sidecars belong to their image's tile, not to the gallery
      // (newer runs already exclude them; this covers older cached runs).
      const imageKeys = new Set(
        (run.artifacts || [])
          .filter((artifact) => artifact.kind === "image")
          .map((artifact) => {
            const { dir, stem } = dirAndStem(artifact);
            return `${dir}/${stem}`;
          })
      );
      const filtered = [];
      for (const artifact of run.artifacts || []) {
        if (artifact.kind === "text" && imageKeys.size) {
          const { dir, stem } = dirAndStem(artifact);
          if (
            String(artifact.name || "").toLowerCase().endsWith(".txt") &&
            imageKeys.has(`${dir}/${stem}`)
          ) {
            continue;
          }
        }
        if (
          state.filters.categories.size &&
          !(artifact.tags || []).some((tag) => state.filters.categories.has(tag))
        )
          continue;
        filtered.push(artifact);
      }
      // Group clean/unclean image counterparts into a single tile (the
      // clean one, or the unclean one when no clean variant exists); the
      // preview dialog switches between them.
      const groups = new Map();
      for (const artifact of filtered) {
        if (artifact.kind !== "image") continue;
        const key = variantKey(artifact);
        if (!groups.has(key)) groups.set(key, { clean: null, unclean: null });
        const group = groups.get(key);
        const variant = variantOf(artifact);
        if (!group[variant]) group[variant] = artifact;
      }
      const emitted = new Set();
      for (const artifact of filtered) {
        if (artifact.kind === "image") {
          const key = variantKey(artifact);
          const group = groups.get(key);
          if (group && (group.clean || group.unclean)) {
            if (emitted.has(key)) continue;
            emitted.add(key);
            entries.push({ run, artifact: group.clean || group.unclean });
            continue;
          }
        }
        entries.push({ run, artifact });
      }
    }
    els.gallery.replaceChildren();
    els.empty.hidden = entries.length > 0;
    state.visibleEntries = entries;
    entries.slice(0, 200).forEach((entry, index) => {
      els.gallery.append(buildTile(entry.run, entry.artifact, index));
    });
    if (els.downloadVisible) {
      const count = Math.min(entries.length, 200);
      els.downloadVisible.disabled = count === 0;
      els.downloadVisible.textContent =
        count > 0 ? `Download visible (${count})` : "Download visible";
    }
  }

  // Bundle every currently visible tile (plus each image's .txt sidecar,
  // resolved server-side) into one timestamped zip.
  async function downloadVisible() {
    const items = (state.visibleEntries || []).slice(0, 200).map((entry) => ({
      tool_slug: entry.run.tool_slug,
      run_id: entry.run.imported ? "imported" : entry.run.id,
      path: entry.artifact.path || entry.artifact.name,
    }));
    if (!items.length) return;
    hideError();
    const button = els.downloadVisible;
    if (button) button.disabled = true;
    try {
      const response = await fetch("/analytics/download-visible", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ items }),
      });
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        throw new Error(payload.error || `HTTP ${response.status}`);
      }
      const disposition = response.headers.get("Content-Disposition") || "";
      const match = disposition.match(/filename="?([^";]+)"?/);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = (match && match[1]) || "analytics.zip";
      document.body.append(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (error) {
      showError(`Could not bundle visible views: ${error}`);
    } finally {
      if (button) button.disabled = !(state.visibleEntries || []).length;
    }
  }

  async function loadRuns() {
    try {
      const response = await fetch("/analytics/runs?limit=200", {
        headers: { Accept: "application/json" },
        cache: "no-store",
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const payload = await response.json();
      state.allRuns = Array.isArray(payload) ? payload : [];
    } catch (error) {
      showError(`Could not load cached runs: ${error}`);
      return;
    }
    renderFilters();
    renderGallery();
  }

  // -- preview -----------------------------------------------------------

  function parseDelimited(text, delimiter) {
    const rows = [];
    let row = [];
    let field = "";
    let quoted = false;
    for (let index = 0; index < text.length; index += 1) {
      const character = text[index];
      if (quoted) {
        if (character === '"') {
          if (text[index + 1] === '"') {
            field += '"';
            index += 1;
          } else {
            quoted = false;
          }
        } else {
          field += character;
        }
      } else if (character === '"') {
        quoted = true;
      } else if (character === delimiter) {
        row.push(field);
        field = "";
      } else if (character === "\n") {
        row.push(field);
        rows.push(row);
        row = [];
        field = "";
      } else if (character !== "\r") {
        field += character;
      }
    }
    if (field.length || row.length) {
      row.push(field);
      rows.push(row);
    }
    return rows;
  }

  function buildTable(text, name) {
    const include = String(name || "").toLowerCase().endsWith(".tsv") ? "\t" : ",";
    const chunk = text.length > 2_000_000 ? text.slice(0, 2_000_000) : text;
    const rows = parseDelimited(chunk, include);
    const wrapper = h("div", { class: "table-wrap" });
    if (!rows.length) {
      wrapper.append(h("p", { class: "muted", text: "Empty table." }));
      return wrapper;
    }
    const table = document.createElement("table");
    const header = document.createElement("thead");
    const headerRow = document.createElement("tr");
    for (const cell of rows[0]) headerRow.append(h("th", { text: cell }));
    header.append(headerRow);
    table.append(header);
    const body = document.createElement("tbody");
    const dataRows = rows.slice(1, 201);
    for (const row of dataRows) {
      const tr = document.createElement("tr");
      for (const cell of row) tr.append(h("td", { text: cell }));
      body.append(tr);
    }
    table.append(body);
    wrapper.append(table);
    if (rows.length > 201) {
      wrapper.append(
        h("p", {
          class: "muted",
          text: `Showing the first 200 of ${rows.length - 1} data rows.`,
        })
      );
    }
    return wrapper;
  }

  async function fetchText(url) {
    const response = await fetch(url, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.text();
  }

  function entryIndexOf(run, artifact) {
    return (state.visibleEntries || []).findIndex(
      (entry) =>
        entry.run === run &&
        (entry.artifact === artifact ||
          (entry.artifact.path || entry.artifact.name) ===
            (artifact.path || artifact.name))
    );
  }

  function stepPreview(delta) {
    const next = state.previewIndex + delta;
    if (next < 0 || next >= (state.visibleEntries || []).length) return;
    const entry = state.visibleEntries[next];
    openPreview(entry.run, entry.artifact, next, state.previewTrigger);
  }

  function closePreview() {
    if (els.previewDialog && els.previewDialog.open) els.previewDialog.close();
  }

  const SETTINGS_ORDER = [
    "variant",
    "source",
    "year",
    "period",
    "scope",
    "meetings_count",
    "meetings_first",
    "meetings_last",
    "chart_type",
    "mode",
    "top",
    "sort",
    "scale",
    "color_scale_vmax",
    "items_shown",
    "items_total",
    "frames_count",
    "frame_duration_s",
    "dpi",
    "figsize",
    "title",
  ];

  function renderSettings(meta) {
    els.previewSettings.replaceChildren();
    if (!meta || typeof meta !== "object") {
      els.previewSettingsDetails.hidden = true;
      return;
    }
    const skip = new Set(["description", "image_file", "meetings"]);
    const keys = Object.keys(meta).filter((key) => !skip.has(key) && meta[key] !== "");
    keys.sort((a, b) => {
      const ia = SETTINGS_ORDER.indexOf(a);
      const ib = SETTINGS_ORDER.indexOf(b);
      if (ia >= 0 && ib >= 0) return ia - ib;
      if (ia >= 0) return -1;
      if (ib >= 0) return 1;
      return a.localeCompare(b);
    });
    if (!keys.length) {
      els.previewSettingsDetails.hidden = true;
      return;
    }
    const dl = document.createElement("dl");
    for (const key of keys) {
      dl.append(
        h("dt", { text: key.replace(/_/g, " ") }),
        h("dd", { text: String(meta[key]) })
      );
    }
    els.previewSettings.append(dl);
    // Show the <details> wrapper but leave it collapsed; openPreview
    // resets the open state for each new preview.
    els.previewSettingsDetails.hidden = false;
  }

  // Clean/unclean switch in the preview dialog (only when both variants
  // of this image exist in the run). Toggling reopens the preview on the
  // counterpart artifact, keeping the gallery position.
  function renderVariantSwitch(run, artifact) {
    const group = variantGroupFor(run, artifact);
    els.previewVariants.replaceChildren();
    if (!group.clean || !group.unclean) {
      els.previewVariants.hidden = true;
      return;
    }
    els.previewVariants.hidden = false;
    const current = variantOf(artifact);
    for (const variant of ["clean", "unclean"]) {
      const button = h("button", {
        type: "button",
        class: `chip${variant === current ? " active" : ""}`,
        text: variant === "clean" ? "Clean" : "Unclean",
        "aria-pressed": variant === current ? "true" : "false",
      });
      button.addEventListener("click", () => {
        if (variant !== current) {
          openPreview(run, group[variant], state.previewIndex, state.previewTrigger);
        }
      });
      els.previewVariants.append(button);
    }
  }

  function resetPreview() {
    state.previewSeq += 1;
    state.previewIndex = -1;
    els.previewBody.replaceChildren();
    els.previewSettings.replaceChildren();
    els.previewSettingsDetails.hidden = true;
    els.previewSettingsDetails.removeAttribute("open");
    els.previewVariants.replaceChildren();
    els.previewVariants.hidden = true;
    els.previewSidecarDownload.hidden = true;
    els.previewTitle.textContent = "";
    els.previewMeta.textContent = "";
    els.previewCounter.textContent = "";
    els.previewCaption.textContent = "";
    const trigger = state.previewTrigger;
    state.previewTrigger = null;
    if (trigger && trigger.isConnected) trigger.focus();
  }

  async function openPreview(run, artifact, index, trigger) {
    const seq = (state.previewSeq += 1);
    // Metadata starts collapsed for every preview (async sidecar fetches
    // below re-render its contents without touching the open state).
    els.previewSettingsDetails.removeAttribute("open");
    renderVariantSwitch(run, artifact);
    state.previewTrigger = trigger || state.previewTrigger;
    state.previewIndex =
      Number.isInteger(index) && index >= 0 ? index : entryIndexOf(run, artifact);

    els.previewTitle.textContent = artifact.title || artifact.name;
    const summary = summarizeParams(run.params);
    const when =
      run.imported && artifact.mtime
        ? `source ${formatTime(artifact.mtime)}`
        : formatTime(run.created_at);
    els.previewMeta.textContent = [run.recipe_title, when, summary]
      .filter(Boolean)
      .join(" · ");
    const total = (state.visibleEntries || []).length;
    els.previewCounter.textContent =
      state.previewIndex >= 0 && total > 1
        ? `${state.previewIndex + 1} of ${total} — ←/→ to browse`
        : "";
    const sidecar = sidecarFor(run, artifact);
    const sidecarMeta = sidecar && sidecar.meta ? sidecar.meta : null;
    els.previewCaption.textContent =
      artifact.description ||
      (sidecarMeta && sidecarMeta.description) ||
      captionFor(artifact);
    renderSettings(sidecarMeta || artifact.meta || null);
    els.previewPrev.disabled = state.previewIndex <= 0;
    els.previewNext.disabled =
      state.previewIndex < 0 || state.previewIndex >= total - 1;
    els.previewBody.replaceChildren();
    const url = artifactUrl(run, artifact);
    els.previewDownload.href = url;
    els.previewDownload.setAttribute("download", artifact.name || "artifact");
    els.previewDownload.textContent = `Download ${artifact.name || "artifact"}`;
    if (sidecar) {
      els.previewSidecarDownload.href = artifactUrl(run, sidecar);
      els.previewSidecarDownload.setAttribute(
        "download",
        sidecar.name || "data.txt"
      );
      els.previewSidecarDownload.textContent = `Download data ${sidecar.name || "(.txt)"}`;
      els.previewSidecarDownload.hidden = false;
    } else {
      els.previewSidecarDownload.hidden = true;
    }

    const dialog = els.previewDialog;
    if (dialog && !dialog.open) {
      if (typeof dialog.showModal === "function") dialog.showModal();
      else dialog.setAttribute("open", "");
      els.previewClose.focus();
    }

    // Runs cached before pairing: fetch the sidecar's metadata header now
    // to fill in the specific description and generation settings.
    if (sidecar && !sidecarMeta && !artifact.meta) {
      fetchText(artifactUrl(run, sidecar))
        .then((text) => {
          if (seq !== state.previewSeq) return;
          const meta = parseSidecarHeader(text);
          if (meta.description) els.previewCaption.textContent = meta.description;
          renderSettings(meta);
        })
        .catch(() => {});
    }

    try {
      if (artifact.kind === "image") {
        els.previewBody.append(h("img", { src: url, alt: artifact.title }));
      } else if (artifact.kind === "table") {
        const node = buildTable(await fetchText(url), artifact.name);
        if (seq === state.previewSeq) els.previewBody.append(node);
      } else if (artifact.kind === "text") {
        const fetched = await fetchText(url);
        if (seq !== state.previewSeq) return;
        const header = parseSidecarHeader(fetched);
        if (header.description) els.previewCaption.textContent = header.description;
        renderSettings(header);
        const text = stripSidecarHeader(fetched);
        const firstLine = text.split("\n", 1)[0] || "";
        if (firstLine.includes(",") || firstLine.includes("\t")) {
          const name = firstLine.includes("\t") ? "data.tsv" : "data.csv";
          els.previewBody.append(buildTable(text, name));
        } else {
          els.previewBody.append(h("pre", { text }));
        }
      } else {
        els.previewBody.append(
          h("p", {
            class: "muted",
            text: "No inline preview for this file type; use the download link below.",
          })
        );
      }
    } catch (error) {
      if (seq === state.previewSeq) {
        els.previewBody.append(
          h("p", { class: "warn", text: `Could not load preview: ${error}` })
        );
      }
    }
  }

  async function importExisting() {
    hideError();
    setBusy(true);
    setStatus("Importing existing outputs…", "running");
    try {
      const response = await fetch("/analytics/import", {
        method: "POST",
        headers: { Accept: "application/json" },
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(payload.error || `HTTP ${response.status}`);
      setStatus("Import complete", "ok", `${payload.count ?? 0} file(s)`);
      await loadRuns();
    } catch (error) {
      showError(`Import failed: ${error}`);
      setStatus("Import failed", "error");
    } finally {
      setBusy(false);
    }
  }

  function init() {
    try {
      const parsed = JSON.parse(dataEl.textContent || "{}");
      state.data = parsed && typeof parsed === "object" ? parsed : {};
    } catch (error) {
      showError("Could not parse the analytics configuration.");
      return;
    }
    state.data.tools = Array.isArray(state.data.tools) ? state.data.tools : [];
    state.allRuns = Array.isArray(state.data.runs) ? state.data.runs : [];
    if (canGenerate && els.recipeSelect && els.generate && els.controls && els.note) {
      renderRecipeOptions();
      els.recipeSelect.addEventListener("change", () => {
        state.recipeId = els.recipeSelect.value;
        renderControls();
      });
      els.generate.addEventListener("click", generate);
    }
    renderFilters();
    renderGallery();

    if (els.downloadVisible) {
      els.downloadVisible.addEventListener("click", downloadVisible);
    }
    if (els.importButton) els.importButton.addEventListener("click", importExisting);
    if (els.refresh) els.refresh.addEventListener("click", loadRuns);
    els.previewClose.addEventListener("click", closePreview);
    els.previewPrev.addEventListener("click", () => stepPreview(-1));
    els.previewNext.addEventListener("click", () => stepPreview(1));
    // Native <dialog>: Esc fires "close"; a click on the backdrop is
    // treated as dismiss too. Backdrop clicks target the dialog element
    // itself, so test that instead of the click coordinates: handlers for
    // controls inside the dialog (variant switch, prev/next) replace the
    // preview content before the click bubbles here, and the not-yet-loaded
    // replacement image shrinks/re-centers the dialog, which would put the
    // click point outside the new box and misread it as a backdrop click.
    els.previewDialog.addEventListener("close", resetPreview);
    els.previewDialog.addEventListener("click", (event) => {
      if (event.target === els.previewDialog) closePreview();
    });
    els.previewDialog.addEventListener("keydown", (event) => {
      if (event.key === "ArrowLeft") stepPreview(-1);
      else if (event.key === "ArrowRight") stepPreview(1);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
