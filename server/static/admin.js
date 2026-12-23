/* AssetGatekeeper admin: rules, presets and the rescan stream.
 *
 * Rules of engagement, in the same spirit as the gate: nothing is sent to the
 * server until a button is pressed, every failure states what to fix, and the
 * page never pretends a save happened (it only clears the dirty flag when the
 * server says 200).
 */
"use strict";

const $ = (id) => document.getElementById(id);

const state = {
  csrf: "",
  user: null,
  presets: [],
  presetName: "",      // which formula the numbers came from (recorded in the audit)
  document: null,      // the rules document as the server has it
  original: "",        // serialised snapshot, for the dirty flag
  scan: null,
  stream: null,
  project: "",         // the folder the page is pointed at
  folderPath: "",      // the folder the Folders panel shows ("" = the allowed list)
};

/* - project */

function setProjectStatus(info) {
  const parts = [];
  parts.push(`rules.toml: ${info.rules_path}`);
  parts.push(info.rules_exists ? "found" : "will be created on save");
  $("project-status").textContent = parts.join(" - ");
  $("project-status").style.color = info.rules_error ? "var(--bad)" : "var(--muted)";
}

function renderRecent(rows) {
  const host = $("recent");
  host.innerHTML = "";
  for (const row of rows || []) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "small ghost";
    chip.textContent = row.label || row.path;
    chip.title = row.path;
    chip.addEventListener("click", () => {
      $("project-path").value = row.path;
      useProject();
    });
    host.appendChild(chip);
  }
  if (!(rows || []).length) host.innerHTML = `<span class="help">none yet</span>`;
}

async function useProject() {
  const path = $("project-path").value.trim();
  if (!path) { notice("Type or pick a folder first.", "warn"); return; }
  $("project-use").disabled = true;
  try {
    const info = await api("/admin/api/project", { method: "POST", json: { path } });
    $("where").textContent = info.rules_path;
    setProjectStatus(info);
    state.document = info.document || {};
    fillForm(state.document);
    renderRecent(info.recent);
    // The form now describes *that* file, not a preset. Leaving the dropdown on
    // "Nintendo 64" while the numbers show 50,000 is how a director saves a
    // budget they did not intend.
    $("preset").value = "";
    state.presetName = "";
    $("target").value = info.rules_exists ? "from rules.toml" : "- no rules.toml yet -";
    $("preset-notes").textContent = info.rules_exists
      ? "Numbers loaded from the project's rules.toml."
      : "No rules.toml here yet - pick a preset or type the numbers, then Save.";
    $("scan-root").textContent = info.project;
    state.project = info.project;
    loadFolders(info.project);
    notice(info.rules_exists
      ? `Project set: ${info.project} - existing rules.toml loaded.`
      : `Project set: ${info.project} - no rules.toml yet; Save will create one.`,
      "ok");
  } catch (error) {
    notice(`That folder cannot be used: ${error.message}`, "err");
  } finally {
    $("project-use").disabled = false;
  }
}

/* - Browse... and the Folders panel (16 Nov 2026) */
// Allow_Folder.bat was the only way to widen the allow-list, and it meant leaving
// the page and restarting the dashboard. Browse asks the server to open the
// computer's own folder window; the folder a person picks there is allowed at
// once. The page can ask for the window but can never name a folder itself.

function addAllowedOption(select, root) {
  if ([...select.options].some((option) => option.value.toLowerCase() === root.toLowerCase())) return;
  const option = document.createElement("option");
  option.value = root;
  option.textContent = root;
  select.appendChild(option);
}

async function browseFolder(inputId, buttonId, thenUse) {
  const button = $(buttonId);
  button.disabled = true;
  notice("A folder window is open on this computer. Choose the folder there "
    + "(it may be behind this browser).", "warn");
  try {
    const result = await api("/admin/api/browse", { method: "POST", json: {} });
    if (!result.ok) { notice("No folder chosen; nothing changed.", "warn"); return; }
    for (const root of result.allowed_roots || []) {
      addAllowedOption($("allowed-roots"), root);
      addAllowedOption($("wiz-allowed"), root);
    }
    $(inputId).value = result.path;
    if (thenUse) await useProject();
    else notice(`Allowed: ${result.path}${result.saved ? "" : " (until the dashboard restarts)"}`, "ok");
  } catch (error) {
    notice(`Browse did not work: ${error.message}`, "err");
  } finally {
    button.disabled = false;
  }
}

const FOLDER_STATE = {
  checked: ["checked", "checked"],
  ignored: ["ignored", "not checked: an .agkignore leaves it out"],
  outside: ["outside", "not checked: outside Check only"],
  some: ["some", "partly: Check only names folders inside"],
};

function relativeTo(base, path) {
  const norm = (text) => String(text || "").replace(/\\/g, "/").replace(/\/+$/, "");
  const from = norm(base);
  const to = norm(path);
  if (!from || to.toLowerCase() === from.toLowerCase()) return "";
  if (to.toLowerCase().startsWith(from.toLowerCase() + "/")) return to.slice(from.length + 1);
  return null;
}

function renderCrumbs(data) {
  const host = $("folder-crumbs");
  host.innerHTML = "";
  const add = (label, path) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "small ghost";
    button.textContent = label;
    button.title = path || "the folders this page may open";
    button.addEventListener("click", () => loadFolders(path));
    host.appendChild(button);
  };
  add("Allowed folders", "");
  if (!data.path) return;
  const root = (data.roots || []).find((item) => relativeTo(item, data.path) !== null);
  if (!root) return;
  const sep = root.includes("\\") ? "\\" : "/";
  let current = root;
  const span = document.createElement("span");
  span.className = "sep";
  span.textContent = "›";
  host.appendChild(span.cloneNode(true));
  add(root, root);
  for (const part of (relativeTo(root, data.path) || "").split("/").filter(Boolean)) {
    current = current.replace(/[\\/]+$/, "") + sep + part;
    host.appendChild(span.cloneNode(true));
    add(part, current);
  }
}

let folderRequest = 0;

async function loadFolders(path) {
  state.folderPath = path || "";
  const body = $("folder-rows");
  // Two quick loads (page start, then a project switch) can answer out of
  // order; only the last one asked for may draw.
  const ticket = ++folderRequest;
  let data;
  try {
    data = await api(`/admin/api/folders?path=${encodeURIComponent(state.folderPath)}`);
  } catch (error) {
    if (ticket !== folderRequest) return;
    body.innerHTML = `<tr><td colspan="4" class="sub">${escapeHtml(error.message)}</td></tr>`;
    return;
  }
  if (ticket !== folderRequest) return;
  renderCrumbs(data);
  body.innerHTML = "";
  const rows = data.folders || [];
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="4" class="sub">No folders inside`
      + `${data.assets ? ` - ${data.assets} asset file(s) here` : ""}.</td></tr>`;
  }
  const project = state.project || data.project || "";
  for (const row of rows) {
    const tr = document.createElement("tr");
    const [cls, label] = FOLDER_STATE[row.status] || ["", ""];
    const relative = relativeTo(project, row.path);
    tr.innerHTML = `
      <td><button type="button" class="open">${escapeHtml(row.name)}${row.has_folders ? " ›" : ""}</button></td>
      <td class="num">${row.assets === null || row.assets === undefined ? "" : row.assets}</td>
      <td>${label ? `<span class="state ${cls}">${escapeHtml(label)}</span>` : ""}</td>
      <td class="acts"></td>`;
    tr.querySelector(".open").addEventListener("click", () => loadFolders(row.path));
    const acts = tr.querySelector(".acts");
    const action = (text, title, handler) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "small ghost";
      button.textContent = text;
      button.title = title;
      button.addEventListener("click", handler);
      acts.appendChild(button);
    };
    if (relative) {
      action("Check only", `add ${relative}/** to Check only`, () => {
        const lines = scopePatterns();
        const pattern = `${relative}/**`;
        if (!lines.some((line) => line.toLowerCase() === pattern.toLowerCase())) lines.push(pattern);
        $("scope-include").value = lines.join("\n");
        markDirty();
        notice(`Added ${pattern} to Check only. Save to keep it.`, "ok");
      });
      action("Budget", `a polygon budget for every folder named ${row.name}`, () => {
        const tags = collectTags();
        if (!tags[row.name]) tags[row.name] = { max_triangles: Number($("prop-tris").value || 1) };
        renderTags(tags);
        markDirty();
        $("categories").scrollIntoView({ behavior: "smooth", block: "start" });
        notice(`Category "${row.name}" added with the prop budget; change its number, then Save.`, "ok");
      });
    }
    action("Use as project", `point the tool at ${row.path}`, () => {
      $("project-path").value = row.path;
      useProject();
    });
    body.appendChild(tr);
  }
  if (data.truncated) {
    body.insertAdjacentHTML("beforeend",
      `<tr><td colspan="4" class="sub">Only the first 500 folders are shown.</td></tr>`);
  }
}

/* - first-run wizard (10 Nov 2026) */
// A first start asked for nothing and offered a page of budget fields; a new
// user pressed Scan with no project picked and got the tool's own test files.
// The wizard asks three things - folder, engine, target - then saves and scans.

const ENGINE_HELP = {
  unreal: "Names are checked the Unreal way: <code>SM_</code>/<code>SK_</code> meshes, "
    + "<code>T_</code> textures with a map suffix (<code>_D</code>, <code>_N</code>, <code>_BaseColor</code>...).",
  unity: "Texture names need a Unity map suffix (<code>_Albedo</code>, <code>_Normal</code>, "
    + "<code>_MaskMap</code>...); meshes are not name-checked.",
  godot: "Texture names need a Godot map suffix (<code>_albedo</code>, <code>_normal</code>, "
    + "<code>_orm</code>...); meshes are not name-checked.",
  "": "Texture names need a common map suffix (<code>_BaseColor</code>, <code>_Normal</code>, "
    + "<code>_Albedo</code>...).",
};

function wizardEngine() {
  const picked = document.querySelector('input[name="wiz-engine"]:checked');
  return picked ? picked.value : "";
}

function setupWizard(data) {
  const params = new URLSearchParams(window.location.search);
  const first = !data.project && !(data.recent_projects || []).length;
  if (!(first || params.get("setup") === "1")) return;
  $("wizard").hidden = false;
  const allowed = $("wiz-allowed");
  const seen = new Set();
  for (const root of data.allowed_roots || []) {
    const key = String(root).toLowerCase();
    if (seen.has(key)) continue;
    seen.add(key);
    const option = document.createElement("option");
    option.value = root;
    option.textContent = root;
    allowed.appendChild(option);
  }
  allowed.addEventListener("change", (event) => {
    if (event.target.value) $("wiz-path").value = event.target.value;
    $("wiz-keep-row").hidden = true;
  });
  $("wiz-path").addEventListener("input", () => { $("wiz-keep-row").hidden = true; });
  const target = $("wiz-target");
  for (const preset of state.presets) {
    const option = document.createElement("option");
    option.value = preset.name;
    option.textContent = `${preset.label} - ${preset.character_triangles.toLocaleString()} `
      + `triangles, ${preset.max_texture_edge} px`;
    target.appendChild(option);
  }
  target.value = state.presets.some((row) => row.name === "pc") ? "pc" : (state.presets[0] || {}).name;
  document.querySelectorAll('input[name="wiz-engine"]').forEach((input) =>
    input.addEventListener("change", () => { $("wiz-engine-help").innerHTML = ENGINE_HELP[wizardEngine()]; }));
  $("wiz-browse").hidden = !data.can_browse;
  $("wiz-browse").addEventListener("click", () => browseFolder("wiz-path", "wiz-browse", false));
  $("wiz-go").addEventListener("click", runWizard);
  $("wiz-skip").addEventListener("click", () => { $("wizard").hidden = true; });
}

async function runWizard() {
  const path = $("wiz-path").value.trim();
  if (!path) { notice("Type your project folder, or pick an allowed one.", "warn"); return; }
  $("wiz-go").disabled = true;
  try {
    const info = await api("/admin/api/project", { method: "POST", json: { path } });
    // A project that already has rules: ask once whether to keep its numbers.
    if (info.rules_exists && $("wiz-keep-row").hidden) {
      $("wiz-keep-row").hidden = false;
      notice(`${info.project} already has a rules.toml. Keep its numbers, or untick the box `
        + "to use the budget you picked; then press the button again.", "warn");
      return;
    }
    $("project-path").value = info.project;
    state.project = info.project;
    $("where").textContent = info.rules_path;
    setProjectStatus(info);
    renderRecent(info.recent);
    state.document = info.document || {};
    fillForm(state.document);
    const keep = info.rules_exists && $("wiz-keep").checked;
    if (!keep) applyPreset($("wiz-target").value);
    const engine = wizardEngine();
    const document = budgetDocument();
    if (engine) document.naming = { preset: [engine] };
    const result = await api("/admin/api/apply", {
      method: "POST",
      json: { document, action: "rescan",
              summary: `first-run setup: ${engine || "other engine"}, `
                + (keep ? "kept the project's rules" : `preset ${$("wiz-target").value}`) },
    });
    $("wizard").hidden = true;
    markClean();
    notice(`Set up ${info.project}: ${engine ? engine[0].toUpperCase() + engine.slice(1) : "common"} `
      + `naming, ${keep ? "its own rules.toml" : $("wiz-target").selectedOptions[0].textContent}. `
      + "The first check is running below.", "ok");
    await loadState(false);
    if (result.scan && result.scan.started) watchScan();
    else if (result.scan && result.scan.blocked) notice(result.scan.blocked, "warn");
    $("scan-log").scrollIntoView({ behavior: "smooth", block: "center" });
  } catch (error) {
    notice(`That did not work: ${error.message}`, "err");
  } finally {
    $("wiz-go").disabled = false;
  }
}

/* - helpers */

function notice(message, kind = "ok") {
  const banner = $("banner");
  if (!message) { banner.hidden = true; return; }
  banner.textContent = message;
  banner.className = `notice ${kind}`;
  banner.hidden = false;
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[ch]));
}

async function api(path, options = {}) {
  const headers = Object.assign({ "Accept": "application/json" }, options.headers || {});
  if (state.csrf && options.method && options.method !== "GET") {
    headers["X-CSRF-Token"] = state.csrf;
  }
  if (options.json !== undefined) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.json);
    delete options.json;
  }
  const response = await fetch(path, Object.assign({}, options, { headers }));
  if (response.status === 401) {
    window.location.href = "/admin/login";
    throw new Error("signed out");
  }
  let body = null;
  try { body = await response.json(); } catch (_) { /* not JSON */ }
  if (!response.ok) {
    const detail = (body && (body.error || body.detail)) || response.statusText;
    throw new Error(detail);
  }
  return body;
}

/* - the form */

function budgetDocument() {
  // No `platform` key on purpose: the preset is a formula that fills these
  // numbers, not an overlay pointing at a [platforms.*] table. Writing a name
  // the gate cannot resolve would make the whole file refuse to load.
  return {
    mesh: {
      max_triangles: Number($("char-tris").value || 1),
      max_material_slots: Number($("slots").value || 1),
      max_uv_channels: Number($("uvs").value || 1),
      max_bone_influences: Number($("influences").value || 1),
      // Off is said the older way too, so a gate without [severity] agrees.
      check_references: ruleLevel("references") !== "off",
      allow_degenerate: ruleLevel("degenerate") === "off",
    },
    texture: {
      max_edge: Number($("tex-edge").value || 1),
      power_of_two: ruleLevel("power_of_two") !== "off",
      pbr: ruleLevel("base_colour") !== "off",
      naming: ruleLevel("naming") !== "off",
      // "warn" and "from the naming preset" are the defaults: the server leaves
      // those keys out of the file, so it stays readable by older gates.
      normal_check: $("normal-check").value,
      mask_check: $("mask-check").value,
      normal_convention: $("normal-convention").value,
    },
    severity: collectSeverity(),
    targets: [...document.querySelectorAll("#targets input:checked")].map((box) => box.value),
    tagging: { mode: $("tag-mode").value },
    tags: collectTags(),
    // Only include: [filters] exclude and anything else there is kept as it is.
    filters: { include: scopePatterns() },
  };
}

// [texture] normal_check / mask_check take "warn", "fail", "off", or true/false.
function severity(value) {
  if (value === false) return "off";
  const word = String(value === undefined || value === true ? "warn" : value).toLowerCase();
  return ["warn", "fail", "off"].includes(word) ? word : "warn";
}

// What "From the naming preset" means for this project, in words.
const ENGINE_GREEN = { unreal: "directx", unity: "opengl", godot: "opengl", gltf: "opengl" };

function describeConvention() {
  const note = $("normal-convention-note");
  if (!note) return;
  const chosen = $("normal-convention").value;
  const words = { directx: "down (DirectX)", opengl: "up (OpenGL)" };
  if (chosen) {
    note.textContent = `Normal maps are expected with green ${words[chosen]}.`;
    return;
  }
  let presets = ((state.document || {}).naming || {}).preset || [];
  if (!Array.isArray(presets)) presets = [presets];
  const found = [...new Set(presets.map((name) => ENGINE_GREEN[String(name).toLowerCase()])
    .filter(Boolean))];
  note.textContent = found.length === 1
    ? `[naming] preset = ${presets.join(", ")}: normal maps are expected with green ${words[found[0]]}.`
    : found.length > 1
      ? "[naming] names engines that disagree about green, so only a map whose name says "
        + "which it is (_nor_gl, _Normal_DX) is compared. Choose your engine here."
      : "No engine in [naming] preset, so only a map whose name says which it is "
        + "(_nor_gl, _Normal_DX) is compared. Choose your engine here to check every normal map.";
}

/* - what each rule does: [severity] */

// Rules whose on/off switch is older than [severity] and lives in another table.
const RULE_SWITCH = {
  naming: ["texture", "naming"], power_of_two: ["texture", "power_of_two"],
  base_colour: ["texture", "pbr"], references: ["mesh", "check_references"],
};

function ruleLevel(rule) {
  const select = document.querySelector(`#severity-rows select[data-rule="${rule}"]`);
  return select ? select.value : "fail";
}

function setRuleLevel(rule, level) {
  const select = document.querySelector(`#severity-rows select[data-rule="${rule}"]`);
  if (select) { select.value = level; shadeRule(select); }
}

function shadeRule(select) {
  select.closest("label").dataset.level = select.value;
}

function collectSeverity() {
  const levels = {};
  // The server drops the ones that say what the gate does anyway.
  for (const select of document.querySelectorAll("#severity-rows select")) {
    levels[select.dataset.rule] = select.value;
  }
  return levels;
}

function renderSeverity(rows) {
  const box = $("severity-rows");
  box.innerHTML = "";
  for (const group of [...new Set(rows.map((row) => row.group))]) {
    const block = document.createElement("div");
    block.className = "severity-group";
    const title = document.createElement("h3");
    title.textContent = group;
    block.appendChild(title);
    for (const row of rows.filter((entry) => entry.group === group)) {
      const label = document.createElement("label");
      const words = document.createElement("span");
      words.textContent = row.label;
      const select = document.createElement("select");
      select.dataset.rule = row.rule;
      for (const [value, text] of [["fail", "Fail"], ["warn", "Note"], ["off", "Off"]]) {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = value === row.default ? `${text} (default)` : text;
        select.appendChild(option);
      }
      select.addEventListener("change", () => { shadeRule(select); markDirty(); });
      label.append(words, select);
      block.appendChild(label);
    }
    box.appendChild(block);
  }
}

// The platforms a run checks against: the project's own [platforms.*], then the presets.
function renderTargets(rules) {
  const box = $("targets");
  const chosen = new Set((rules.targets || []).map((name) => String(name).toLowerCase()));
  const own = Object.keys(rules.platforms || {});
  const rows = own.map((name) => ({ name: name.toLowerCase(), label: `${name} (this project)` }))
    // Today's machines first (they render PBR), then the retro ones.
    .concat(state.presets.filter((row) => !row.legacy
      && !own.some((name) => name.toLowerCase() === row.name))
      .sort((a, b) => Number(b.pbr) - Number(a.pbr)));
  box.innerHTML = "";
  for (const row of rows) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.value = row.name;
    input.checked = chosen.has(row.name);
    input.addEventListener("change", markDirty);
    label.append(input, ` ${row.label}`);
    box.appendChild(label);
  }
}

function fillSeverity(rules) {
  const levels = rules.severity || {};
  for (const row of state.severity || []) {
    let level = levels[row.rule];
    if (level === true) level = "fail";
    if (level === false) level = "off";
    if (level === undefined && row.rule === "degenerate") {
      const mesh = rules.mesh || {};
      level = mesh.allow_degenerate ? "off"
        : { block: "fail", warn: "warn", allow: "off" }[String(mesh.degenerate || "").toLowerCase()];
    }
    const home = RULE_SWITCH[row.rule];
    if (home && (rules[home[0]] || {})[home[1]] === false) level = "off";
    setRuleLevel(row.rule, String(level === undefined ? row.default : level).toLowerCase());
  }
}

function scopePatterns() {
  return $("scope-include").value.split(/\r?\n/)
    .map((line) => line.trim()).filter((line) => line && !line.startsWith("#"));
}

function collectTags() {
  const tags = {};
  for (const row of $("tags").querySelectorAll("tr")) {
    // The "no categories yet" row is a <tr> too, and it has no inputs. Reading
    // .value from the null it returns is what broke Save on a project without
    // any [tags.*] entries, so skip any row that is not an editable one.
    const nameInput = row.querySelector("input[data-kind=name]");
    const trisInput = row.querySelector("input[data-kind=tris]");
    if (!nameInput || !trisInput) continue;
    const name = nameInput.value.trim();
    const tris = Number(trisInput.value || 0);
    if (!name || !tris) continue;
    // Keep what the form does not show ([tags.x.lod], materials...): Save used
    // to write back only the polygon number and drop the rest of the table.
    const budget = Object.assign({}, row.agkBudget || {}, { max_triangles: tris });
    const low = Number((row.querySelector("input[data-kind=size-min]") || {}).value || 0);
    const high = Number((row.querySelector("input[data-kind=size-max]") || {}).value || 0);
    if (low > 0 || high > 0) budget.size = [low, high];
    else delete budget.size;
    tags[name] = budget;
  }
  return tags;
}

const sizeValue = (budget, index) => {
  const size = Array.isArray(budget.size) ? budget.size : [];
  return Number(size[index] || 0) > 0 ? String(Number(size[index])) : "";
};

function renderTags(tags) {
  const body = $("tags");
  body.innerHTML = "";
  const entries = Object.entries(tags || {});
  if (!entries.length) {
    body.innerHTML = `<tr class="empty-row"><td colspan="4" class="sub">`
      + `No categories - every asset uses the project default. Add one below `
      + `(the folder or filename prefix, e.g. <code>actors</code>).</td></tr>`;
    return;
  }
  for (const [name, budget] of entries) {
    const row = document.createElement("tr");
    row.innerHTML = `
      <td><input data-kind="name" value="${escapeHtml(name)}"></td>
      <td class="num"><input data-kind="tris" type="number" min="1" step="1"
           value="${Number(budget.max_triangles || 1)}"></td>
      <td class="num size"><input data-kind="size-min" type="number" min="0" step="any"
           placeholder="min" title="smallest the largest side may be, in metres"
           value="${sizeValue(budget, 0)}"><span class="sub">to</span><input data-kind="size-max"
           type="number" min="0" step="any" placeholder="max"
           title="largest the largest side may be, in metres" value="${sizeValue(budget, 1)}"></td>
      <td class="num"><button type="button" class="small ghost" data-remove>remove</button></td>`;
    row.agkBudget = budget;
    row.querySelector("[data-remove]").addEventListener("click", () => {
      row.remove();
      markDirty();
    });
    row.querySelectorAll("input").forEach((input) => input.addEventListener("input", markDirty));
    body.appendChild(row);
  }
}

function fillForm(document) {
  const mesh = document.mesh || {};
  const texture = document.texture || {};
  const tags = document.tags || {};
  $("tag-mode").value = (document.tagging && document.tagging.mode) || "suggest";
  $("slots").value = mesh.max_material_slots || 3;
  $("uvs").value = mesh.max_uv_channels || 4;
  $("influences").value = mesh.max_bone_influences || 4;
  $("tex-edge").value = texture.max_edge || 2048;
  fillSeverity(document);
  renderTargets(document);
  const levels = document.severity || {};
  $("normal-check").value = severity(levels.normal_maps ?? texture.normal_check);
  $("mask-check").value = severity(levels.packed_masks ?? texture.mask_check);
  $("normal-convention").value = ["opengl", "directx"].includes(
    String(texture.normal_convention || "").toLowerCase())
    ? String(texture.normal_convention).toLowerCase() : "";
  describeConvention();
  $("scope-include").value = ((document.filters || {}).include || []).join("\n");

  // The two headline numbers are the character/prop categories; the base budget
  // is the character figure, so the form cannot disagree with itself.
  const character = tags.character ? tags.character.max_triangles : (mesh.max_triangles || 50000);
  const prop = tags.prop ? tags.prop.max_triangles : Math.round((mesh.max_triangles || 50000) / 4);
  $("char-tris").value = character;
  $("prop-tris").value = prop;

  const rest = Object.assign({}, tags);
  delete rest.character;
  delete rest.prop;
  renderTags(rest);
  markClean();
}

function syncCharacterBudget() {
  // The base budget follows the character cap; props are the exception, not the rule.
  const character = Number($("char-tris").value || 0);
  if (character > 0) state.character = character;
}

function markDirty() {
  state.character = state.character || 0;
  syncCharacterBudget();
  $("dirty").textContent = "unsaved changes";
  $("dirty").style.color = "var(--warn)";
}

function markClean() {
  $("dirty").textContent = "all changes saved";
  $("dirty").style.color = "var(--muted)";
}

function applyPreset(name) {
  const preset = state.presets.find((row) => row.name === name);
  if (!preset) { $("preset-notes").textContent = ""; return; }
  $("char-tris").value = preset.character_triangles;
  $("prop-tris").value = preset.prop_triangles;
  $("tex-edge").value = preset.max_texture_edge;
  $("slots").value = preset.max_material_slots;
  setRuleLevel("power_of_two", !preset.power_of_two ? "off"
    : (preset.severity || {}).power_of_two || "warn");
  setRuleLevel("base_colour", preset.pbr ? "warn" : "off");
  state.presetName = preset.name;
  $("target").value = `${preset.label} (${preset.name})`;
  $("preset-notes").textContent =
    `${preset.label}: ${preset.notes || ""} - these numbers are written directly; no platform overlay is set.`;
  markDirty();
}

/* - actions */

async function saveWithRescan(rescan) {
  const buttons = [$("save"), $("apply-scan")];
  buttons.forEach((button) => { button.disabled = true; });
  notice(rescan ? "Applying and starting a rescan" : "Applying", "warn");
  try {
    const result = await api("/admin/api/apply", {
      method: "POST",
      json: { document: budgetDocument(),
              action: rescan ? "rescan" : "save",
              summary: state.presetName ? `preset ${state.presetName}` : "manual edit" },
    });
    markClean();
    const changed = (result.changed || []).length;
    const notes = (result.notes || []).join(" ");
    notice((changed
      ? `Applied ${changed} change${changed === 1 ? "" : "s"} to ${result.path}.`
      : `No changes - ${result.path} already matches.`) + (notes ? ` ${notes}` : ""),
      notes ? "warn" : "ok");
    await loadState(false, true);
    if (result.scan && result.scan.started) watchScan();
    else if (rescan && result.scan && result.scan.blocked) notice(result.scan.blocked, "warn");
    else if (rescan) notice("A scan was already running; it was left alone.", "warn");
  } catch (error) {
    notice(`Could not apply: ${error.message}`, "err");
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
  }
}

/* - scan stream */

function scanLine(text, kind = "muted") {
  const line = document.createElement("div");
  line.className = kind;
  line.textContent = text;
  const log = $("scan-log");
  log.appendChild(line);
  log.scrollTop = log.scrollHeight;
}

function setCounts(totals) {
  $("c-total").textContent = totals.total || 0;
  $("c-passed").textContent = totals.passed || 0;
  $("c-failed").textContent = totals.failed || 0;
}

let toastTimer = 0;
function toast(text) {
  const box = $("toast");
  if (!box) return;
  box.textContent = text;
  box.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove("show"), 7000);
}

function watchScan() {
  if (state.stream) return;
  const stream = new EventSource("/admin/api/scan/events");
  state.stream = stream;
  $("scan-status").textContent = "running";

  stream.onmessage = (message) => {
    let event;
    try { event = JSON.parse(message.data); } catch (_) { return; }
    if (event.type === "scan_start") {
      $("scan-log").innerHTML = "";
      setCounts({ total: 0, passed: 0, failed: 0 });
      $("scan-status").textContent = "running";
      scanLine(`scan started: ${event.root}`, "muted");
    } else if (event.type === "asset") {
      const label = `${event.passed ? "PASS" : "FAIL"}  ${event.name}  ${event.metric || ""}`;
      scanLine(event.passed ? label : `${label}  ${(event.problems || []).join("; ")}`,
               event.passed ? "passed" : "failed");
      setCounts(event.totals || {});
    } else if (event.type === "log") {
      scanLine(event.text, "muted");
    } else if (event.type === "skipped") {
      scanLine(event.text, "muted");
    } else if (event.type === "scan_end") {
      setCounts(event.totals || {});
      $("scan-status").textContent = event.status === "done" ? "complete" : "failed";
      const skipped = (event.skipped && event.skipped.total)
        ? `, ${event.skipped.total} skipped (not a supported type)` : "";
      scanLine(event.status === "done"
        ? `done: ${event.totals.passed} passed, ${event.totals.failed} failed${skipped}`
        : `scan failed: ${event.error || "see the server log"}`, "muted");
      if (event.unchanged) {
        // The dashboard already has these verdicts: they were not added again.
        const files = event.unchanged === 1 ? "1 file" : `${event.unchanged} files`;
        const text = `${files} unchanged since the last audit: not added to the dashboard again`;
        scanLine(text, "muted");
        toast(text);
      }
      stream.close();
      state.stream = null;
    }
  };
  stream.onerror = () => {
    // EventSource retries by itself; a clean end closes above.
    $("scan-status").textContent = "reconnecting";
  };
}

/* - boot */

async function loadState(firstTime = true, keepEdits = false) {
  const data = await api("/admin/api/state");
  state.csrf = data.csrf;
  state.user = data.user;
  state.presets = data.presets || [];
  state.document = data.document || {};
  $("who").textContent = data.solo ? "Solo mode: just you on this PC"
    : `${data.user.username}  ${data.user.role}`;
  $("accounts-on").hidden = !data.solo;
  $("logout").hidden = !!data.solo;     // nothing to sign out of
  $("where").textContent = data.rules_path;
  $("scan-root").textContent = data.scan_root || "your project folder (pick it above)";
  $("project-path").value = data.project || data.scan_root || "";
  state.project = data.project || "";
  setProjectStatus({ rules_path: data.rules_path, rules_exists: data.rules_exists,
                     rules_error: data.rules_error });
  renderRecent(data.recent_projects);

  if (firstTime) {
    state.severity = data.severity || [];
    renderSeverity(state.severity);
    const select = $("preset");
    for (const preset of state.presets) {
      const option = document.createElement("option");
      option.value = preset.name;
      option.textContent = `${preset.label} - ${preset.character_triangles.toLocaleString()} char`;
      select.appendChild(option);
    }
    setupWizard(data);
    $("project-use").addEventListener("click", useProject);
    $("project-browse").hidden = !data.can_browse;
    $("project-browse").addEventListener("click",
      () => browseFolder("project-path", "project-browse", true));
    $("project-path").addEventListener("keydown", (event) => {
      if (event.key === "Enter") { event.preventDefault(); useProject(); }
    });
    const allowed = $("allowed-roots");
    const seenRoots = new Set();
    for (const root of data.allowed_roots || []) {
      const key = String(root).toLowerCase();
      if (seenRoots.has(key)) continue;      // one entry per folder, always
      seenRoots.add(key);
      const option = document.createElement("option");
      option.value = root;
      option.textContent = root;
      allowed.appendChild(option);
    }
    allowed.addEventListener("change", (event) => {
      if (event.target.value) $("project-path").value = event.target.value;
    });
    $("preset").addEventListener("change", (event) => applyPreset(event.target.value));
    $("save").addEventListener("click", () => saveWithRescan(false));
    $("apply-scan").addEventListener("click", () => saveWithRescan(true));
    $("add-tag").addEventListener("click", () => {
      const name = $("new-tag").value.trim();
      const tris = Number($("new-tag-tris").value || 0);
      if (!name || !tris) { notice("A category needs a name and a polygon budget.", "warn"); return; }
      const tags = collectTags();
      tags[name] = { max_triangles: tris };
      renderTags(tags);
      $("new-tag").value = "";
      $("new-tag-tris").value = "";
      markDirty();
    });
    $("logout").addEventListener("click", async () => {
      await fetch("/admin/api/logout", { method: "POST", headers: { "X-CSRF-Token": state.csrf } });
      window.location.href = "/admin/login";
    });
    // No "platform" here: that input is a read-only target display now.
    for (const id of ["char-tris", "prop-tris", "tex-edge", "slots", "uvs",
                      "influences", "tag-mode"]) {
      $(id).addEventListener("input", markDirty);
    }
    for (const id of ["normal-check", "mask-check", "normal-convention"]) {
      $(id).addEventListener("change", markDirty);
    }
    $("normal-convention").addEventListener("change", describeConvention);
  }

  // After a save, a change made while the page was reading back stays.
  if (!keepEdits || $("dirty").textContent !== "unsaved changes") fillForm(state.document);
  loadFolders(state.folderPath || state.project);
  renderAudit(data.audit || []);
  if (data.scan) {
    state.scan = data.scan;
    setCounts(data.scan.totals || {});
    $("scan-status").textContent = data.scan.status || "idle";
    if (data.scan.status === "running") watchScan();
  }
}

function renderAudit(rows) {
  const body = $("audit");
  body.innerHTML = "";
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="5" class="sub">No changes recorded yet.</td></tr>`;
    return;
  }
  for (const row of rows) {
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td>${escapeHtml((row.changed_at || "").replace("T", " "))}</td>
      <td class="who-col">${escapeHtml(row.username)} <span class="sub">(${escapeHtml(row.role)})</span></td>
      <td><code>${escapeHtml(row.target)}</code></td>
      <td class="old">${escapeHtml(row.old_value)}</td>
      <td class="new">${escapeHtml(row.new_value)}</td>`;
    body.appendChild(tr);
  }
}

window.addEventListener("beforeunload", (event) => {
  if ($("dirty").textContent === "unsaved changes") {
    event.preventDefault();
    event.returnValue = "";
  }
});

loadState().catch((error) => notice(`Cannot load the rules: ${error.message}`, "err"));
