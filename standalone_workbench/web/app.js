import {updateCoverageWorkspace} from "./coverage-workspace.js";
import {mountCanvas} from "./canvas.js";
import {readableArtifact} from "./reading.js";
import {localized} from "./zh.js";

const stages = [
  ["requirements", "需求"],
  ["design", "设计"],
  ["cases", "测试用例"],
  ["implementation", "实现"],
  ["verification", "验收"],
];
const changes = {new: "新增功能", requirements: "需求变更", optimization: "实现优化", retained: "沿用功能"};
const branches = {main: "业务主干", exception: "异常分支", resource: "资源分支", performance: "性能分支"};
const branchKinds = ["exception", "resource", "performance"];
const states = {
  missing_owner: "缺负责人", missing_case: "缺用例", pending_review: "待复核", pending_test: "待测",
  unknown: "结果未知", failed: "失败", passed: "通过",
};
const returnStages = {requirements: "需求", design: "设计", implementation: "实现", environment: "环境"};
const ui = Object.fromEntries([
  "projects", "project-count", "project-title", "project-code", "project-meta", "project-summary", "project-actions", "refresh",
  "load-status", "project-view", "stages", "snapshot-summary", "iterations", "tree", "node-count", "detail",
  "received-link", "received", "received-body", "close-received", "artifact", "artifact-title", "artifact-body",
  "close-artifact", "canvas-title", "viewport", "world", "canvas-layer", "connections", "canvas-empty",
  "zoom-out", "zoom-in", "zoom-label", "fit", "canvas-size", "branch-filters", "toggle-branches", "highlight", "change-summary",
  "search", "search-results", "detail-drawer", "detail-title", "close-detail", "drawer-views", "drawer-scroll",
  "output-documents",
].map(id => [id, document.getElementById(id)]));
const state = {
  projects: [], projectId: null, iterations: [], requested: null, snapshot: null, nodes: new Map(),
  iterationGroups: new Map(),
  stage: "requirements", focusKey: null, focusCard: null, focusTrail: null, collapsed: new Set(), parentKeys: new Set(),
  branchKinds: new Set(branchKinds), trunkOnly: false, highlight: false,
  drawerOpen: false, drawerView: "stage", drawerTrigger: null,
  loading: false, generation: 0, controller: null, artifactUrl: null, artifactTrigger: null, receivedPending: false,
};
const canvas = mountCanvas(ui);
const workspace = ui.viewport.closest(".workspace");
let normalViewport;

function resizeCanvas(mode) {
  const {viewport} = ui;
  if (mode !== "normal" && !normalViewport) {
    normalViewport = {x: viewport.scrollLeft, y: viewport.scrollTop,
      snapshot: state.snapshot, card: state.focusCard, zoom: ui["zoom-label"].textContent};
  }
  workspace.dataset.canvasSize = mode;
  ui["canvas-size"].value = mode;
  canvas.refresh();
  if (mode === "normal" && normalViewport) {
    if (state.snapshot === normalViewport.snapshot) viewport.scrollTo(normalViewport.x, normalViewport.y);
    if (state.snapshot !== normalViewport.snapshot || state.focusCard !== normalViewport.card ||
        ui["zoom-label"].textContent !== normalViewport.zoom) {
      canvas.reveal(canvas.control(state.focusCard) ? state.focusCard : state.focusKey);
    }
    normalViewport = null;
  }
}

function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}

function button(label, className, onClick) {
  const node = element("button", className, label);
  node.type = "button";
  node.addEventListener("click", onClick);
  return node;
}

function readingLink(label, onClick) {
  const link = element("a", "quiet-link received-link", label);
  link.href = "#received";
  link.addEventListener("click", event => {
    event.preventDefault();
    onClick();
  });
  return link;
}

function display(value) {
  if (value === null || value === undefined || value === "") return "未登记";
  if (Array.isArray(value)) return value.length ? value.map(display).join(" · ") : "无";
  if (typeof value === "object") {
    const entries = Object.entries(value);
    return entries.length ? entries.map(([key, item]) => key + "  " + display(item)).join("\n") : "无";
  }
  return String(value);
}

function facts(rows) {
  const list = element("dl", "facts");
  for (const [label, value] of rows) list.append(element("dt", "", label), element("dd", "", display(value)));
  return list;
}

function empty(message) {
  return element("p", "empty", message);
}

function badge(label, kind) {
  const node = element("span", "state", label);
  node.dataset.state = kind;
  return node;
}

function eventLabel(id) {
  return id == null ? null : "#" + id;
}

function card(title, rows) {
  const section = element("section", "record-card");
  section.append(element("h4", "", title), facts(rows));
  return section;
}

function setStatus(message, failed = false) {
  ui["load-status"].textContent = message;
  ui["load-status"].classList.toggle("error", failed);
  ui["load-status"].hidden = !message;
}

function cancelRequest() {
  state.controller?.abort();
  state.controller = null;
  state.generation += 1;
  if (state.receivedPending) clearReceived();
}

function beginRequest() {
  cancelRequest();
  state.controller = new AbortController();
  return {generation: state.generation, signal: state.controller.signal};
}

function active(request) {
  return state.generation === request.generation && !request.signal.aborted;
}

function sameSelection(snapshot) {
  return snapshot != null && state.snapshot === snapshot &&
    state.projectId === snapshot.project.id && state.snapshot.selected === snapshot.selected;
}

function latestIteration(iterations) {
  return iterations.at(-1)?.id ?? null;
}

function isLatest(snapshot) {
  return snapshot.selected === latestIteration(snapshot.iterations);
}

function projectUrl(project, suffix = "", fields = {}) {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(fields)) {
    if (value !== null && value !== undefined) params.set(name, value);
  }
  const query = params.toString();
  return "/api/project/" + encodeURIComponent(project) + suffix + (query ? "?" + query : "");
}

async function readJson(url, request) {
  const response = await fetch(url, {signal: request.signal, cache: "no-store"});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "HTTP " + response.status);
  return data;
}

function clearArtifact() {
  if (state.artifactUrl) URL.revokeObjectURL(state.artifactUrl);
  state.artifactUrl = null;
  state.artifactTrigger = null;
  if (ui.artifact.open) ui.artifact.close();
  ui["artifact-body"].replaceChildren();
}

function clearReceived() {
  state.receivedPending = false;
  ui.received.hidden = true;
  ui["received-body"].replaceChildren();
}

function iterationAt(id) {
  return state.iterations.find(item => item.id === id);
}

function setIterations(versions) {
  state.iterations = versions;
  state.iterationGroups.clear();
  for (const version of versions) {
    if (!state.iterationGroups.has(version.spec)) {
      state.iterationGroups.set(version.spec, {number: state.iterationGroups.size + 1, versions: []});
    }
    state.iterationGroups.get(version.spec).versions.push(version);
  }
}

function selectedSpec() {
  return state.snapshot?.iteration_detail?.spec;
}

function iterationLabel(id) {
  const iteration = iterationAt(id);
  return iteration ? iteration.label : (id == null ? "当前" : "迭代 " + eventLabel(id));
}

function tone(id) {
  const group = state.iterationGroups.get(iterationAt(id)?.spec);
  return String(((group?.number ?? 1) - 1) % 5);
}

function iterationTag(id) {
  const tag = element("span", "tag iteration-tag", iterationLabel(id));
  tag.dataset.tone = tone(id);
  return tag;
}

function projectName(project) {
  return project?.display_name ?? project?.name;
}

function renderProjectList() {
  ui["project-count"].textContent = String(state.projects.length).padStart(2, "0");
  if (!state.projects.length) {
    ui.projects.replaceChildren(element("p", "sidebar-note", "暂无登记项目"));
    return;
  }
  ui.projects.replaceChildren(...state.projects.map(project => {
    const control = button("", "project-button", () => loadProject(project.id));
    control.dataset.projectId = project.id;
    const name = projectName(project);
    control.title = project.code + " · " + name;
    control.setAttribute("aria-label", control.title);
    control.append(element("span", "project-code", project.code), element("span", "project-name", name));
    return control;
  }));
}

function renderHeader() {
  const project = state.snapshot?.project ?? state.projects.find(item => item.id === state.projectId);
  ui["project-title"].textContent = projectName(project) ?? "项目生长树";
  ui["project-code"].hidden = !project;
  ui["project-code"].textContent = project?.code ?? "";
  ui["project-meta"].textContent = state.snapshot?.selected != null
    ? (isLatest(state.snapshot) ? "当前迭代" : "历史快照") + " · " + iterationLabel(state.snapshot.selected)
    : "";
  ui["project-actions"].hidden = !project;
  ui["project-summary"].hidden = !state.snapshot;
  ui["project-summary"].replaceChildren();
  if (state.snapshot) {
    const groups = [...state.iterationGroups.values()];
    const completed = groups.filter(group => group.versions[0].id <= state.snapshot.selected).length;
    for (const [value, label] of [
      [state.snapshot.nodes.length, "当前功能"], [completed, "累计迭代"],
    ]) {
      const stat = element("div");
      stat.append(element("strong", "", String(value).padStart(2, "0")), element("small", "", label));
      ui["project-summary"].append(stat);
    }
  }
  ui["received-link"].hidden = !state.snapshot;
  for (const control of ui.projects.querySelectorAll("[data-project-id]")) {
    control.setAttribute("aria-pressed", control.dataset.projectId === state.projectId);
  }
}

function renderIterations() {
  const activeSpec = document.activeElement?.dataset.iterationSpec;
  const snapshot = state.snapshot;
  const selected = iterationAt(snapshot?.selected ?? state.requested ?? latestIteration(state.iterations));
  ui["snapshot-summary"].textContent = snapshot?.cutoff
    ? "截至事件 " + eventLabel(snapshot.cutoff.event) + " · " + display(snapshot.cutoff.recorded_at)
    : snapshot ? "暂无可用的事件截止点" : "";
  ui["snapshot-summary"].title = ui["snapshot-summary"].textContent;
  let focus;
  const controls = [...state.iterationGroups].map(([spec, {number, versions}]) => {
    const iteration = versions.at(-1);
    const control = button("", "iteration-button", () => loadProject(state.projectId, iteration.id));
    control.dataset.iterationId = iteration.id;
    control.dataset.iterationSpec = spec;
    control.dataset.tone = tone(iteration.id);
    control.setAttribute("aria-pressed", spec === selected?.spec);
    const dot = element("span", "iteration-dot");
    dot.setAttribute("aria-hidden", "true");
    const label = element("span");
    label.append(element("strong", "", "第 " + number + " 轮"), element("small", "", iteration.label),
      element("small", "iteration-spec", spec));
    control.title = iteration.spec + " · " + eventLabel(iteration.id) + " · " + iteration.label;
    control.append(dot, label);
    if (spec === activeSpec) focus = control;
    return control;
  });
  if (controls.length) ui.iterations.replaceChildren(...controls);
  else ui.iterations.replaceChildren(empty(state.loading ? "正在读取迭代…" : "暂无可显示的迭代"));
  focus?.focus({preventScroll: true});
}

function trailFor(key) {
  const trail = new Set();
  while (state.nodes.has(key) && !trail.has(key)) {
    trail.add(key);
    key = state.nodes.get(key).parent;
  }
  return [...trail];
}

function revealPath(key, includeAttachments = false) {
  const path = state.stage === "requirements" ? [key] : trailFor(key);
  for (const ancestor of path) {
    const kind = state.nodes.get(ancestor).branch;
    if (branchKinds.includes(kind)) {
      state.branchKinds.add(kind);
      state.trunkOnly = false;
    }
    if (ancestor !== key) state.collapsed.delete(ancestor);
  }
  if (includeAttachments) {
    state.trunkOnly = false;
    state.collapsed.delete(key);
  }
}

function selectNode(key, {view = "stage", target = null, trigger = null, reveal = false} = {}) {
  if (!state.nodes.has(key)) return;
  state.focusKey = key;
  state.focusCard = target?.id ?? key;
  state.focusTrail = trailFor(key);
  state.drawerOpen = true;
  state.drawerView = view;
  state.drawerTrigger = trigger;
  cancelRequest();
  clearArtifact();
  clearReceived();
  if (reveal) {
    revealPath(key, target !== null);
    if (branchKinds.includes(target?.branch)) state.branchKinds.add(target.branch);
    renderTree();
  } else canvas.select(key);
  renderDetail(target);
  const revealId = trigger?.dataset.nodeKey ? key : target?.id ?? key;
  canvas.reveal(revealId);
  if (reveal && target?.kind === "criterion") state.drawerTrigger = canvas.control(revealId) ?? trigger;
}

function outcomeFor(ac, planned) {
  const candidate = ac.candidate?.event;
  const mode = planned.mode;
  const unresolved = ac.pending.some(item => item.candidate === candidate && item.case === planned.event);
  if (unresolved || (mode === "real" && ac.state === "unknown")) {
    return {state: "unknown", label: "结果未知"};
  }
  const receipt = mode === "stub" ? ac.stub : ac.test;
  if (receipt && receipt.candidate === candidate && receipt.case === planned.event && receipt.mode === mode) {
    const label = testOutcome(receipt);
    let status = receipt.passed === true ? "passed" : "failed";
    if (status === "passed" && mode === "stub") status = "stub";
    if (receipt.return_to === "environment" && receipt.assertion_executed === false) status = "blocked";
    return {receipt, state: status, label};
  }
  if (mode === "stub") return {state: "pending_test", label: "替身待测"};
  const status = ac.state === "passed" ? "pending_test" : ac.state;
  return {state: status, label: states[status] ?? "待测"};
}

function phaseCards(node) {
  const cards = [];
  for (const ac of node.acs) {
    function add(kind, fields) {
      const id = [node.key, ac.id, kind, fields.caseEvent ?? fields.event ?? "scope"].join("::");
      const branch = ac.branch ?? "main";
      const related = ac.related_acs ?? [];
      const item = {id, ac: ac.id, kind, branch, ...fields};
      item.search = [ac.id, ...(item.search ?? [])];
      if (branch !== "main") {
        item.label = (branch === "exception" ? "异常 AC" : branches[branch]) + " · " + item.label;
      }
      if (related.length) {
        item.note = "关联 " + related.join("、") + " · " + (item.note ?? "");
        item.search = [...(item.search ?? []), ...related];
      }
      cards.push(item);
      return item;
    }
    if (state.stage === "requirements") {
      add("criterion", {label: "验收判据", title: ac.title, note: ac.then, detailKind: "criterion",
        search: [ac.id, ac.given, ac.when, ac.prototype?.location]});
    } else if (state.stage === "design") {
      add("design", {label: "AC 设计", title: ac.title,
        detailKind: "design", event: ac.design?.event, note: ac.design ? reviewLabel(ac.design.reviewed) : ac.title,
        search: [ac.id, ac.design?.detail]});
    } else if (state.stage === "implementation") {
      const owner = ac.handoff?.owner ?? ac.route?.owner;
      const sha = ac.candidate?.sha;
      add("implementation", {label: "负责人 / 候选", title: owner ?? "缺负责人", detailKind: "candidate",
        event: ac.candidate?.event, note: sha ? "SHA " + sha.slice(0, 12) : "暂无候选",
        search: [owner, sha, ac.candidate?.test_entry]});
    } else {
      if (!ac.cases.length) {
        add(state.stage === "cases" ? "case" : "result", {label: "验收标准", title: states[ac.state] ?? "缺用例",
          state: ac.state, note: ac.title});
      }
      for (const planned of ac.cases) {
        const label = planned.mode === "stub" ? "替身用例" : "真实用例";
        const plannedCard = add("case", {label, title: planned.id, note: planned.entry, detailKind: "case",
          event: planned.event, caseEvent: planned.event, search: Object.values(planned.scenario ?? {})});
        if (state.stage === "verification") {
          const outcome = outcomeFor(ac, planned);
          const test = outcome.receipt;
          add("result", {parent: plannedCard.id, label: planned.mode === "stub" ? "替身结果" : "真实验收",
            title: outcome.label, state: outcome.state, note: test ? "测试 " + eventLabel(test.event) : planned.id,
            detailKind: test ? "test" : "case", event: test?.event ?? planned.event, caseEvent: planned.event,
            testEvent: test?.event});
        }
      }
    }
  }
  return cards;
}

function changedHere(node) {
  return node.iteration === state.snapshot?.selected && node.change !== "retained";
}

function buildCanvasCard({node, primary, item}) {
  if (!node) {
    const face = element("div", "tree-node project-root");
    const label = state.stage === "requirements" ? "项目需求" : "项目根";
    face.append(element("span", "root-icon", "⌁"), element("strong", "", projectName(state.snapshot.project)),
      element("small", "", state.snapshot.project.code + " · " + label));
    return {face};
  }

  const target = item ?? (state.stage === "requirements" && !node.prototype && node.acs.length === 1 ?
    phaseCards(node)[0] : null);
  const face = button("", "tree-node", event => selectNode(node.key, {target, trigger: event.currentTarget}));
  face.dataset.tone = tone(node.iteration);
  if (state.highlight && node.spec !== selectedSpec()) face.classList.add("dimmed");
  const meta = element("span", "canvas-node-meta");
  if (item) {
    face.classList.add("phase-card");
    face.dataset.phaseCard = item.kind;
    face.dataset.phaseAc = item.ac;
    face.dataset.acBranch = item.branch;
    if (item.kind === "criterion" && state.highlight && node.spec === selectedSpec()) {
      face.dataset.criterionHighlighted = "true";
    }
    if (item.caseEvent !== undefined) face.dataset.caseEvent = item.caseEvent;
    if (item.testEvent !== undefined) face.dataset.testEvent = item.testEvent;
    if (item.kind === "result" && item.state) face.dataset.resultState = item.state;
    meta.append(element("span", "", item.label), element("span", "", item.ac));
    face.append(meta, element("strong", "node-name", localized(item.title)), element("small", "canvas-node-note", localized(item.note)));
    face.title = [item.label, item.ac, localized(item.title), localized(item.note)].filter(Boolean).join(" · ");
    return {face};
  }

  face.classList.add("node-button", primary ? "trunk-card" : "branch-card");
  face.dataset.nodeKey = node.key;
  face.dataset.branch = node.branch;
  face.setAttribute("aria-pressed", node.key === state.focusKey);
  face.title = node.local_id + " · " + localized(node.title);
  meta.append(element("span", "", node.local_id), iterationTag(node.iteration));
  if (!primary) meta.firstElementChild.textContent = branches[node.branch] ?? node.branch;
  const footer = element("span", "canvas-node-footer");
  footer.append(element("span", "canvas-change", changes[node.change] ?? node.change), element("span", "", "↗"));
  face.append(meta, element("strong", "node-name", localized(node.title)));
  if (primary) face.append(element("small", "canvas-node-note", node.acs.length + " 条验收标准"));
  face.append(footer);

  const hasChildren = state.stage === "requirements" ? node.acs.length > 0 : state.parentKeys.has(node.key);
  if (!state.trunkOnly && hasChildren) {
    const collapsed = state.collapsed.has(node.key);
    const toggle = button(collapsed ? "+" : "−", "node-toggle", () => {
      if (collapsed) state.collapsed.delete(node.key);
      else state.collapsed.add(node.key);
      renderTree();
      canvas.control(node.key)?.nextElementSibling?.focus({preventScroll: true});
    });
    toggle.setAttribute("aria-expanded", !collapsed);
    toggle.setAttribute("aria-label", (collapsed ? "展开 " : "收起 ") + localized(node.title));
    return {face, toggle};
  }
  return {face};
}

function renderTree(reset = false) {
  const snapshot = state.snapshot;
  const all = snapshot?.nodes ?? [];
  const requirements = state.stage === "requirements";
  const visible = all.filter(node => (requirements ? [node.key] : trailFor(node.key)).every(key => {
    const branch = state.nodes.get(key).branch;
    const eligible = branch === "main" || (!state.trunkOnly && state.branchKinds.has(branch));
    return eligible && (key === node.key || !state.collapsed.has(key));
  }));
  const attachments = new Map();
  if (!state.trunkOnly) {
    for (const node of visible) {
      if (!state.collapsed.has(node.key)) attachments.set(node.key, phaseCards(node).filter(item =>
        item.branch === "main" || state.branchKinds.has(item.branch)));
    }
  }
  ui["canvas-title"].textContent = stages.find(([key]) => key === state.stage)[1] + "树";
  ui["node-count"].textContent = snapshot ? visible.length + " 个功能" : "";
  const projected = requirements ? visible.map(node => ({...node, parent: null})) : visible;
  canvas.render(projected, attachments, buildCanvasCard, tone, {reset,
    emptyText: state.loading ? "正在读取功能树…" : all.length ? "当前筛选下暂无可见功能" : "所选迭代暂无可显示的功能记录"});
  updateCanvasControls(all);
}

function renderChanges() {
  const snapshot = state.snapshot;
  ui["output-documents"].disabled = !snapshot?.documents;
  if (!snapshot) {
    ui["change-summary"].replaceChildren();
    return;
  }
  const nodes = snapshot.nodes.filter(changedHere);
  const label = element("span", "change-summary-title", "本版变化");
  const chips = nodes.map(node => {
    const control = button("", "change-chip", event => selectNode(node.key, {
      view: "history", trigger: event.currentTarget, reveal: true,
    }));
    control.dataset.changeKey = node.key;
    control.dataset.tone = tone(node.iteration);
    control.append(element("strong", "", changes[node.change] ?? node.change),
      element("span", "", node.local_id + " · " + localized(node.title)), element("span", "", "↗"));
    return control;
  });
  ui["change-summary"].replaceChildren(label, ...(chips.length ? chips : [element("span", "muted", "本版暂无功能变化")]));
}

function updateCanvasControls(nodes) {
  ui.search.disabled = !nodes.length;
  ui.highlight.disabled = !nodes.some(node => node.spec === selectedSpec() && node.acs.length);
  ui.highlight.setAttribute("aria-pressed", state.highlight);
  ui["branch-filters"].hidden = !nodes.length || state.trunkOnly;
  for (const control of ui["branch-filters"].children) {
    control.setAttribute("aria-pressed", state.branchKinds.has(control.dataset.branchKind));
  }
  const toggle = ui["toggle-branches"];
  const title = state.trunkOnly ? "展开分支" : "收起分支";
  toggle.disabled = !nodes.length;
  toggle.textContent = state.trunkOnly ? "⊞" : "⊟";
  toggle.title = title;
  toggle.setAttribute("aria-label", title);
  toggle.setAttribute("aria-pressed", state.trunkOnly);
}

function renderSearch() {
  const query = ui.search.value.trim().toLocaleLowerCase();
  const list = ui["search-results"];
  list.replaceChildren();
  list.hidden = !query || !state.snapshot;
  if (list.hidden) return;
  const matches = fields => fields.some(value => typeof value === "string" && (value.toLocaleLowerCase().includes(query) || localized(value).toLocaleLowerCase().includes(query)));
  const results = [];
  for (const node of state.snapshot.nodes) {
    if (matches([node.key, node.local_id, node.title])) results.push({node});
    for (const item of phaseCards(node)) {
      if (matches([item.title, item.note, ...(item.search ?? [])])) results.push({node, item});
    }
  }
  if (!results.length) {
    list.append(empty("当前迭代与阶段没有匹配项"));
    return;
  }
  function appendBatch(start) {
    const end = Math.min(start + 12, results.length);
    const batch = results.slice(start, end).map(({node, item}) => {
      const control = button("", "search-result", event => {
        const trigger = event.currentTarget;
        ui.search.value = "";
        renderSearch();
        selectNode(node.key, {target: item, reveal: true, trigger});
      });
      control.dataset.searchKey = node.key;
      if (item?.kind === "criterion") control.dataset.searchAc = item.ac;
      control.append(element("strong", "", localized(item?.title ?? node.title)),
        element("small", "", [node.local_id, item?.label, item?.kind === "criterion" ? item.ac : null]
          .filter(Boolean).join(" · ")));
      return control;
    });
    list.append(...batch);
    if (end < results.length) {
      const more = button("显示更多（" + (results.length - end) + " 项）", "search-result", event => {
        event.stopPropagation();
        event.currentTarget.remove();
        appendBatch(end).focus();
      });
      list.append(more);
    }
    return batch[0];
  }
  appendBatch(0);
}

function mountCanvasNavigation() {
  ui["canvas-size"].addEventListener("change", event => resizeCanvas(event.currentTarget.value));
  for (const [index, kind] of branchKinds.entries()) {
    const control = button("", "branch-filter", () => {
      if (state.branchKinds.has(kind)) state.branchKinds.delete(kind);
      else state.branchKinds.add(kind);
      renderTree();
    });
    control.dataset.branchKind = kind;
    control.append(element("span", "", ["↳", "□", "↗"][index]), document.createTextNode(branches[kind]));
    ui["branch-filters"].append(control);
  }
  ui["toggle-branches"].addEventListener("click", () => {
    state.trunkOnly = !state.trunkOnly;
    renderTree();
  });
  ui.highlight.addEventListener("click", () => {
    state.highlight = !state.highlight;
    renderTree();
  });
  ui.search.addEventListener("input", renderSearch);
  ui.search.addEventListener("focus", renderSearch);
  document.addEventListener("click", event => {
    if (!event.target.closest(".search-wrap")) ui["search-results"].hidden = true;
  });
}

function renderSnapshot(reset = false) {
  updateCoverageWorkspace(state.snapshot);
  renderHeader();
  renderStages();
  renderIterations();
  renderChanges();
  renderTree(reset);
  renderSearch();
  renderDetail();
}

async function loadProject(projectId, iteration = null, {openIteration = false} = {}) {
  if (state.projectId !== projectId) {
    setIterations([]);
    state.focusTrail = null;
    state.collapsed.clear();
    state.branchKinds = new Set(branchKinds);
    state.trunkOnly = false;
    state.highlight = false;
    state.drawerOpen = false;
    state.drawerView = "stage";
    state.drawerTrigger = null;
    ui.search.value = "";
    state.stage = "requirements";
  }
  const request = beginRequest();
  state.loading = true;
  state.projectId = projectId;
  state.requested = iteration;
  state.snapshot = null;
  state.nodes = new Map();
  state.parentKeys = new Set();
  state.focusKey = null;
  clearArtifact();
  clearReceived();
  ui["project-view"].hidden = false;
  setStatus("正在读取项目记录…");
  renderSnapshot();
  try {
    const snapshot = await readJson(projectUrl(projectId, "", {iteration}), request);
    if (!active(request) || state.projectId !== projectId || state.requested !== iteration) return null;
    if (snapshot.project?.id !== projectId || !Array.isArray(snapshot.iterations) || !Array.isArray(snapshot.nodes)) {
      throw new Error("项目响应不属于所选范围");
    }
    const expected = iteration ?? latestIteration(snapshot.iterations);
    const expectedVersion = snapshot.iterations.find(item => item.id === expected);
    if (snapshot.selected !== expected ||
        (expected !== null && (!expectedVersion || snapshot.iteration_detail?.requirements !== expected ||
          snapshot.iteration_detail.spec !== expectedVersion.spec ||
          snapshot.documents?.project !== projectId || snapshot.documents.spec !== expectedVersion.spec ||
          snapshot.documents.iteration !== expected || snapshot.documents.after !== false ||
          !Array.isArray(snapshot.documents.refs)))) {
      throw new Error("迭代响应不属于所选范围");
    }
    state.loading = false;
    state.snapshot = snapshot;
    setIterations(snapshot.iterations);
    state.nodes = new Map(snapshot.nodes.map(node => [node.key, node]));
    state.parentKeys = new Set(snapshot.nodes.map(node => node.parent).filter(key => state.nodes.has(key)));
    state.focusKey = state.focusTrail?.find(key => state.nodes.has(key)) ?? null;
    state.focusCard = state.focusKey;
    if (openIteration && snapshot.iteration_detail) {
      state.drawerOpen = true;
      state.drawerView = "iteration";
      state.highlight = true;
      for (const node of snapshot.nodes) {
        if (node.spec === selectedSpec() && node.acs.length) revealPath(node.key, true);
      }
    } else if (state.drawerOpen && state.focusKey !== null) revealPath(state.focusKey);
    setStatus("");
    renderSnapshot(true);
    if (state.drawerOpen && state.drawerView === "iteration") {
      state.drawerTrigger = [...ui.iterations.children].find(control => control.dataset.iterationSpec === selectedSpec());
      if (openIteration) ui.detail.focus({preventScroll: true});
    } else if (state.drawerOpen) canvas.reveal(state.focusKey);
    return snapshot;
  } catch (error) {
    if (active(request)) {
      state.loading = false;
      state.snapshot = null;
      state.nodes.clear();
      state.focusKey = null;
      setStatus("读取项目失败 · " + error.message, true);
      renderSnapshot();
    }
    return null;
  }
}

function changeStage(stage) {
  if (state.stage === stage) return;
  state.stage = stage;
  if (state.drawerView !== "iteration" && state.drawerView !== "documents") state.drawerView = "stage";
  if (state.snapshot) {
    cancelRequest();
    clearArtifact();
    clearReceived();
  }
  renderStages();
  renderTree();
  renderSearch();
  renderDetail();
}

function renderStages() {
  for (const tab of ui.stages.querySelectorAll("[data-stage]")) {
    const selected = tab.dataset.stage === state.stage;
    tab.setAttribute("aria-selected", selected);
    tab.tabIndex = selected ? 0 : -1;
  }
  ui.detail.setAttribute("aria-labelledby", "stage-" + state.stage);
}

function mountStages() {
  const tabs = stages.map(([key, title], index) => {
    const tab = button("", "stage-tab", () => changeStage(key));
    tab.id = "stage-" + key;
    tab.dataset.stage = key;
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-controls", "detail");
    const number = element("span", "stage-number", String(index + 1).padStart(2, "0"));
    number.setAttribute("aria-hidden", "true");
    tab.append(number, document.createTextNode(title));
    return tab;
  });
  const moves = {
    ArrowLeft: index => (index + tabs.length - 1) % tabs.length,
    ArrowRight: index => (index + 1) % tabs.length,
    Home: () => 0,
    End: () => tabs.length - 1,
  };
  for (const [index, tab] of tabs.entries()) {
    tab.addEventListener("keydown", event => {
      if (!Object.hasOwn(moves, event.key)) return;
      event.preventDefault();
      const next = tabs[moves[event.key](index)];
      changeStage(next.dataset.stage);
      next.focus();
    });
  }
  ui.stages.append(...tabs);
  renderStages();
}

function criteria(ac) {
  return facts([["前置条件", localized(ac.given)], ["操作", localized(ac.when)], ["预期结果", localized(ac.then)]]);
}

function comparison(node, snapshot) {
  const history = state.drawerView === "history";
  const changesCriteria = (history || state.stage === "requirements") && node.change === "requirements";
  const changesCandidate = (history || state.stage === "implementation") && node.change === "optimization";
  if (!node.previous || !(changesCriteria || changesCandidate)) return null;
  const previous = node.previous;
  const box = element("section", "comparison");
  box.append(element("h4", "", changesCriteria ? "需求判据对比" : "实现候选对比"));
  const columns = element("div", "compare-grid");
  for (const [side, definition, before] of [["变更前", previous, true], ["变更后", node, false]]) {
    const column = element("div", "record-card");
    column.append(element("h4", "", side + " · " + iterationLabel(definition.iteration)),
      element("p", "muted", localized(definition.title) + " · 需求 " + eventLabel(definition.requirements)));
    if (!definition.acs.length) column.append(empty("该版暂无验收标准"));
    for (const ac of definition.acs) {
      column.append(element("h4", "section-label", ac.id + " · " + localized(ac.title)),
        changesCriteria ? criteria(ac) : facts([["候选 SHA", before ? ac.candidate_sha : ac.candidate?.sha]]));
    }
    columns.append(column);
  }
  box.append(columns);
  if (!history) box.append(historyButton(snapshot, previous.iteration, "查看前一迭代"));
  return box;
}

function historyButton(snapshot, iteration, label) {
  const control = button(label, "quiet-button", () => {
    if (sameSelection(snapshot)) loadProject(snapshot.project.id, iteration);
  });
  control.dataset.historyIteration = iteration ?? latestIteration(snapshot.iterations);
  return control;
}

function renderHistory(node, snapshot) {
  const section = element("section", "record-card");
  section.append(element("h4", "", "版本历史"), element("p", "muted", "本版定义 · " + iterationLabel(node.iteration)));
  const links = element("div", "history-links");
  if (node.previous) {
    links.append(historyButton(snapshot, node.previous.iteration, "查看前一迭代 · " + iterationLabel(node.previous.iteration)));
  } else section.append(empty("暂无更早登记定义"));
  if (!isLatest(snapshot)) links.append(historyButton(snapshot, null, "回到当前迭代"));
  section.append(links);
  ui.detail.append(section);
  for (const ac of node.acs) {
    const group = element("section", "ac-card");
    group.append(element("h3", "", ac.id + " · " + localized(ac.title)),
      badge(states[ac.state] ?? "状态未登记", ac.state), criteria(ac));
    ui.detail.append(group);
  }
}

function appendEvidence(target, refs, snapshot, title, documents = null) {
  target.append(element("h4", "section-label", title));
  if (!refs?.length) {
    target.append(empty("所选版本暂无此处的登记原件"));
    return;
  }
  const list = element("ul", "artifact-list");
  for (const ref of refs) {
    const item = element("li");
    const control = button(ref.label, "artifact-button", event =>
      openArtifact(ref, snapshot, event.currentTarget, documents));
    control.dataset.artifactSha = ref.sha256;
    control.dataset.artifactIteration = ref.iteration ?? "";
    control.append(element("small", "", [ref.path, "事件 " + eventLabel(ref.event),
      documents ? null : iterationLabel(ref.iteration)]
      .filter(Boolean).join(" · ")));
    item.append(control);
    list.append(item);
  }
  target.append(list);
}

function appendPrototype(target, prototype, snapshot) {
  if (!prototype) return;
  if (prototype.location) target.append(facts([["原型位置", prototype.location]]));
  if (prototype.image) appendImage(target, prototype.image, snapshot, "原型位置截图");
}

async function readArtifact(ref, snapshot, request, documents = null) {
  const iteration = ref.iteration ?? null;
  const url = documents
    ? projectUrl(snapshot.project.id, "/document", {iteration, event: ref.event, sha: ref.sha256,
      after: documents.after ? 1 : 0})
    : projectUrl(snapshot.project.id, "/artifact/" + encodeURIComponent(ref.sha256), {iteration});
  const data = await readJson(url, request);
  if (data.project !== snapshot.project.id || data.iteration !== iteration || data.sha256 !== ref.sha256 ||
      data.encoding !== "base64" || typeof data.content !== "string" ||
      (documents && (data.spec !== documents.spec || data.event !== ref.event || data.after !== documents.after))) {
    throw new Error("原件响应不属于所选范围");
  }
  return data;
}

async function appendImage(target, ref, snapshot, title) {
  const figure = element("figure", "evidence-image");
  figure.dataset.imageSha = ref.sha256;
  figure.dataset.imageEvent = ref.event;
  const caption = element("figcaption", "section-label", title);
  figure.append(caption, element("p", "muted", "正在读取截图…"));
  target.append(figure);
  const visible = () => sameSelection(snapshot) && figure.isConnected;
  const unavailable = () => {
    if (visible()) figure.replaceChildren(caption, empty("无法预览此截图"));
  };
  try {
    const {content} = await readArtifact(ref, snapshot, {});
    if (!visible()) return;
    const signature = atob(content.slice(0, 12));
    const media = signature.startsWith("\x89PNG\r\n\x1a\n") ? "image/png" :
      signature.startsWith("\xff\xd8\xff") ? "image/jpeg" : null;
    if (!media) return unavailable();
    const img = element("img", "");
    img.alt = title;
    img.addEventListener("error", unavailable, {once: true});
    img.src = "data:" + media + ";base64," + content;
    figure.replaceChildren(caption, img);
  } catch {
    unavailable();
  }
}

function reviewLabel(reviewed) {
  return reviewed === true ? "已通过" : "未取得通过";
}

function detailRecord(section, kind, event) {
  section.dataset.detailKind = kind;
  section.dataset.detailEvent = event;
  return section;
}

function renderDesign(ac, target) {
  if (ac.route) {
    target.append(card("路由 · " + eventLabel(ac.route.event), [
      ["负责人", ac.route.owner], ["角色", ac.route.roles], ["依赖", ac.route.dependencies], ["检查", ac.route.checks],
    ]));
  } else target.append(empty("所选版本暂无路由"));
  if (ac.design) {
    const rows = [["具体设计", ac.design.detail ?? "此 AC 未登记单独设计说明"],
      ["作者", ac.design.author], ["独立设计评审", reviewLabel(ac.design.reviewed)]];
    if (ac.design.required_outputs != null) rows.push(["必要输出", ac.design.required_outputs]);
    target.append(detailRecord(card("设计 · " + eventLabel(ac.design.event), rows), "design", ac.design.event));
  } else target.append(empty("所选版本暂无设计"));
}

function caseDetail(planned, outcome) {
  const kind = planned.mode === "stub" ? "替身用例" : "真实用例";
  const rows = [["用例事件", eventLabel(planned.event)], ["作者", planned.author], ["测试入口", planned.entry],
    ["版本", planned.version]];
  if (outcome) rows.push(["本版状态", outcome.label]);
  const section = detailRecord(card(kind + " · " + planned.id, rows), "case", planned.event);
  section.append(planned.scenario ? criteria(planned.scenario) : empty("此用例未登记步骤和预期"));
  return section;
}

function renderCases(ac, target) {
  if (!ac.cases.length) target.append(empty("所选版本暂无用例"));
  for (const planned of ac.cases) target.append(caseDetail(planned));
}

function renderHandoff(ac, target, snapshot, spec) {
  const handoff = ac.handoff;
  if (!handoff) {
    target.append(empty("所选候选暂无交接记录"));
    return;
  }
  const box = element("section", "handoff");
  const current = isLatest(snapshot) && handoff.current === true;
  box.append(element("h4", "", current ? "同版交接 · Git 待核对" : "历史交接"),
    facts([
      ["交接事件", eventLabel(handoff.handoff)], ["项目", handoff.project], ["Spec", handoff.spec],
      ["负责人", handoff.owner], ["工作树", handoff.worktree], ["分支", handoff.branch], ["基线", handoff.base],
      ["候选事件", eventLabel(handoff.candidate)], ["候选 SHA", handoff.sha], ["用例事件", eventLabel(handoff.case)],
      ["测试入口", handoff.entry], ["下一步", handoff.next],
    ]));
  if (handoff.project !== snapshot.project.id || handoff.spec !== spec || handoff.candidate !== ac.candidate?.event ||
      handoff.sha !== ac.candidate?.sha || handoff.entry !== ac.candidate?.test_entry) {
    box.append(element("p", "notice error", "交接范围与所选候选不匹配，需核对原记录。"));
    target.append(box);
    return;
  }

  function preview(kind, payload) {
    const pre = element("pre", "", JSON.stringify(payload, null, 2));
    pre.dataset.handoffKind = kind;
    return pre;
  }

  const scope = {project: handoff.project, spec: handoff.spec};
  const instruction = element("p", "muted",
    "先以 resume 核对实际 Git 和工作树。把 JSON 存为请求文件，通过 CLI 调用，也可直接作为 MCP workbench 的参数。");
  instruction.append(element("br"), element("code", "", "python -B -m standalone_workbench --store DIR call REQUEST"));
  box.append(instruction, element("h4", "section-label", "核对现场 · resume"),
    preview("resume", {action: "resume", ...scope, handoff: handoff.handoff}));
  if (current && ac.cases.some(planned => planned.mode === "real" && planned.event === handoff.case)) {
    box.append(element("h4", "section-label", "实际验证 · check"),
      element("p", "muted", "现场匹配后，填入实际接手人和稳定请求 ID。现场漂移时保留原记录，先核对差异。"),
      preview("check", {action: "check", ...scope, request_id: "<稳定请求 ID>",
        data: {candidate: handoff.candidate, case: handoff.case, actor: "<实际接手人>"}}));
  } else {
    box.append(empty(current ? "暂无同版真实用例可接手" : "在当前迭代选择适用的候选及用例"));
  }
  target.append(box);
}

function renderImplementation(ac, target, snapshot, spec) {
  if (ac.candidate) {
    const candidate = ac.candidate;
    const entry = card("候选 · " + eventLabel(candidate.event), [
      ["提交 SHA", candidate.sha], ["交付者", candidate.author], ["贡献者", candidate.contributors],
      ["测试入口", candidate.test_entry], ["独立实现评审", reviewLabel(candidate.reviewed)],
    ]);
    target.append(detailRecord(entry, "candidate", candidate.event));
  } else target.append(empty("所选版本暂无候选提交"));
  target.append(element("h4", "section-label", "任务与依赖"));
  if (!ac.tasks.length) target.append(empty("所选版本暂无任务记录"));
  for (const task of ac.tasks) {
    target.append(card(task.id + " · 计划 " + eventLabel(task.plan), [
      ["模块", task.module], ["职责", task.role], ["依赖", task.requires], ["写入路径", task.paths],
      ["输出", task.outputs], ["分支", task.branch], ["工作树", task.worktree],
      ["完成事件", eventLabel(task.completed?.event)], ["提交 SHA", task.completed?.sha], ["前置交付", task.completed?.consumed],
    ]));
  }
  renderHandoff(ac, target, snapshot, spec);
  const planned = ac.cases.find(item => item.mode === "real");
  const receipt = planned && outcomeFor(ac, planned).receipt;
  if (receipt?.screenshot) appendImage(target, receipt.screenshot, snapshot, "验收截图 · " + testOutcome(receipt));
}

function testOutcome(test) {
  if (test.passed === true) {
    if (test.mode === "stub") return "替身通过";
    return test.mode === "real" ? "通过" : "结果待核对";
  }
  if (test.passed === false) {
    if (test.return_to === "environment" && test.assertion_executed === false) return "环境阻塞";
    if (test.assertion_executed === true) return "断言失败";
    return "失败";
  }
  return "结果未知";
}

function testMode(test) {
  if (test.mode === "stub") return "替身检查 · 不计真实验收";
  return test.mode === "real" ? "真实测试" : "类型待核对";
}

function testCard(test, title) {
  const assertion = test.assertion_executed === true ? "已执行" : test.assertion_executed === false ? "未执行" : null;
  const rows = [
    ["检查类型", testMode(test)], ["实际结果", testOutcome(test)],
    ["候选事件", eventLabel(test.candidate)], ["提交 SHA", test.sha],
    ["用例事件", eventLabel(test.case)], ["用例编号", test.case_id],
    ["产品断言", assertion], ["录入时间", test.recorded_at],
  ];
  if (test.return_to) rows.push(["退回", returnStages[test.return_to] ?? test.return_to]);
  if (test.reason) rows.push(["实际原因", test.reason]);
  return detailRecord(card(title + " · " + eventLabel(test.event), rows), "test", test.event);
}

function renderVerification(ac, target, snapshot, spec) {
  const currentEvents = new Set();
  if (!ac.cases.length) target.append(empty("所选版本暂无真实测试结果"));
  for (const planned of ac.cases) {
    const outcome = outcomeFor(ac, planned);
    const entry = caseDetail(planned, outcome);
    if (outcome.receipt) {
      const receipt = outcome.receipt;
      currentEvents.add(receipt.event);
      const result = testCard(receipt, planned.mode === "stub" ? "本版替身测试" : "本版真实测试");
      if (receipt.screenshot) appendImage(result, receipt.screenshot, snapshot, "验收截图 · " + testOutcome(receipt));
      else if (planned.mode === "real" && receipt.assertion_executed) result.append(empty("此结果未登记验收截图"));
      entry.append(result);
    }
    target.append(entry);
  }
  for (const pending of ac.pending) {
    target.append(card("未决请求 · 待核对", [
      ["请求 ID", pending.request_id], ["候选事件", eventLabel(pending.candidate)],
      ["用例事件", eventLabel(pending.case)], ["意图时间", pending.recorded_at],
    ]));
  }
  const history = ac.history.filter(item => !currentEvents.has(item.event));
  if (history.length) {
    target.append(element("h4", "section-label", "历史测试"));
    for (const item of history) {
      target.append(testCard(item, item.mode === "stub" ? "历史替身测试" : "历史真实测试"));
    }
  }
  const real = ac.cases.find(planned => planned.mode === "real");
  if (ac.candidate && real) {
    const link = readingLink("在当前入口查看此候选和用例的晚到结果", () =>
      showReceived(snapshot, {spec, candidate: ac.candidate.event, case: real.event}));
    link.dataset.receivedAc = ac.id;
    target.append(link);
  }
}

function renderAc(ac, node, snapshot) {
  const item = element("article", "ac-card");
  item.dataset.acId = ac.id;
  const flags = element("div", "badges");
  flags.append(badge(states[ac.state] ?? "状态未登记", ac.state));
  if (ac.stale) flags.append(badge("有过期证据", "stale"));
  const stubCase = ac.cases.find(planned => planned.mode === "stub");
  if (stubCase && outcomeFor(ac, stubCase).receipt?.passed === true) {
    flags.append(badge(ac.state === "passed" ? "替身通过" : "仅替身通过", "stub"));
  }
  item.append(element("h3", "", ac.id + " · " + localized(ac.title)), flags);
  if ((ac.branch ?? "main") !== "main") {
    flags.append(element("span", "tag", ac.branch === "exception" ? "异常 AC" : branches[ac.branch]));
  }
  if (ac.related_acs?.length) item.append(facts([["关联正常 AC", ac.related_acs.join("、")]]));
  if (state.stage === "requirements") {
    item.append(criteria(ac));
    appendPrototype(item, ac.prototype, snapshot);
  }
  if (state.stage === "design") renderDesign(ac, item);
  if (state.stage === "cases") renderCases(ac, item);
  if (state.stage === "implementation") renderImplementation(ac, item, snapshot, node.spec);
  if (state.stage === "verification") renderVerification(ac, item, snapshot, node.spec);
  return item;
}

function renderIterationDetail(snapshot) {
  const iteration = snapshot.iteration_detail;
  const group = state.iterationGroups.get(iteration.spec);
  const header = element("header", "detail-top");
  header.append(element("p", "eyebrow", "第 " + group.number + " 轮"),
    element("h3", "", iteration.spec), element("p", "muted", iteration.title));
  ui.detail.append(header);

  const versions = element("section", "record-card");
  versions.append(element("h4", "", "PRD 版本"));
  const controls = element("div", "history-links");
  for (const [index, version] of group.versions.entries()) {
    const label = "版本 " + (index + 1) + " · " + version.label + " · " + eventLabel(version.id);
    const control = button(label, "quiet-button", () => {
      if (sameSelection(snapshot)) loadProject(snapshot.project.id, version.id, {openIteration: true});
    });
    control.dataset.iterationVersion = version.id;
    control.setAttribute("aria-pressed", version.id === snapshot.selected);
    controls.append(control);
  }
  versions.append(controls);
  ui.detail.append(versions);

  const reviews = element("section", "iteration-reviews");
  reviews.append(element("h4", "section-label", "评审记录 · " + iteration.reviews.length + " 条"));
  if (!iteration.reviews.length) reviews.append(empty("这个版本截点内暂无登记评审"));
  for (const [index, version] of group.versions.entries()) {
    const entries = iteration.reviews.filter(review => review.requirements === version.id);
    if (!entries.length) continue;
    const block = element("details", "record-card iteration-review-group");
    block.open = version.id === snapshot.selected;
    block.append(element("summary", "", "PRD 版本 " + (index + 1) + " · " +
      eventLabel(version.id) + " · " + entries.length + " 条评审"));
    for (const review of entries) {
      const stage = stages.find(([key]) => key === review.stage)?.[1] ?? review.stage;
      const conclusion = {passed: "通过", needs_revision: "需修订", needs_clarification: "待澄清"}[review.conclusion];
      const row = element("article", "iteration-review");
      row.dataset.reviewEvent = review.event;
      row.dataset.reviewRequirement = review.requirements;
      row.dataset.subjectVersion = review.subject_version;
      row.append(element("h4", "", stage + "评审 · " + conclusion), facts([
        ["评审人", review.reviewer], ["评审轮次", "第 " + review.round + " 轮"],
        ["评审对象", eventLabel(review.subject)], ["对象版本", review.subject_version],
      ]));
      block.append(row);
    }
    reviews.append(block);
  }
  ui.detail.append(reviews);
}

function openDocuments() {
  if (!state.snapshot?.documents) return;
  cancelRequest();
  clearArtifact();
  clearReceived();
  state.drawerOpen = true;
  state.drawerView = "documents";
  state.drawerTrigger = ui["output-documents"];
  renderDetail();
  ui.detail.focus({preventScroll: true});
}

function renderDocuments(snapshot) {
  const scope = snapshot.documents;
  const header = element("header", "detail-top");
  header.append(element("h3", "", scope.spec), element("p", "muted", iterationLabel(scope.iteration)));
  ui.detail.append(header);
  appendEvidence(ui.detail, scope.refs, snapshot, "所选截点内的文档", scope);
  if (scope.has_cutoff) {
    const later = element("section", "document-later");
    const list = element("div", "");
    later.append(button("查看截点后登记的文档", "quiet-button", () => showLaterDocuments(snapshot, list)), list);
    ui.detail.append(later);
  }
}

async function showLaterDocuments(snapshot, target) {
  const request = beginRequest();
  const {spec, iteration} = snapshot.documents;
  const visible = () => active(request) && sameSelection(snapshot) &&
    state.drawerOpen && state.drawerView === "documents" && target.isConnected;
  const loading = element("p", "notice", "正在查询截点后登记的文档…");
  target.replaceChildren(loading);
  try {
    const result = await readJson(projectUrl(snapshot.project.id, "/late-documents", {iteration}), request);
    if (!visible()) return;
    if (result.project !== snapshot.project.id || result.spec !== spec || result.iteration !== iteration ||
        result.after !== true || !Array.isArray(result.refs) ||
        result.refs.some(ref => ref.iteration !== iteration || ref.event <= snapshot.cutoff.event)) {
      throw new Error("文档响应不属于所选 Spec 和截点");
    }
    target.replaceChildren();
    appendEvidence(target, result.refs, snapshot, "当前查阅 · 截点后登记", result);
  } catch (error) {
    if (visible()) target.replaceChildren(element("p", "notice error", "读取文档失败 · " + error.message));
  } finally {
    if (!active(request) && target.firstChild === loading) target.replaceChildren();
  }
}

function syncDrawer() {
  const iteration = state.drawerOpen && state.drawerView === "iteration" && !!state.snapshot?.iteration_detail;
  const documents = state.drawerOpen && state.drawerView === "documents" && !!state.snapshot?.documents;
  const selected = state.drawerOpen && state.drawerView !== "iteration" && state.drawerView !== "documents" &&
    state.snapshot !== null && state.nodes.has(state.focusKey);
  const drawer = ui["detail-drawer"];
  const visible = selected || iteration || documents;
  const changed = drawer.hidden === visible;
  drawer.hidden = !visible;
  ui["drawer-views"].hidden = !selected;
  ui.detail.hidden = !visible;
  ui["output-documents"].setAttribute("aria-expanded", documents);
  ui["detail-title"].textContent = documents ? "产出文档" : iteration ? "迭代详情" : "功能详情";
  if (changed) canvas.refresh();
}

function focusDetail(target) {
  const section = [...ui.detail.querySelectorAll("[data-ac-id]")].find(item => item.dataset.acId === target.ac);
  if (!section) return;
  const record = [...section.querySelectorAll("[data-detail-kind]")].find(item =>
    item.dataset.detailKind === target.detailKind && item.dataset.detailEvent === String(target.event));
  const match = record ?? section;
  match.tabIndex = -1;
  match.dataset.detailActive = "true";
  const scroller = ui["drawer-scroll"];
  scroller.scrollTop += match.getBoundingClientRect().top - scroller.getBoundingClientRect().top - 10;
  match.focus({preventScroll: true});
}

function renderDetail(target = null) {
  ui.detail.replaceChildren();
  syncDrawer();
  const snapshot = state.snapshot;
  const node = state.nodes.get(state.focusKey);
  if (!snapshot || !state.drawerOpen) return;
  ui["drawer-scroll"].scrollTop = 0;
  if (state.drawerView === "documents" && snapshot.documents) {
    ui.detail.setAttribute("aria-labelledby", "detail-title");
    renderDocuments(snapshot);
    return;
  }
  if (state.drawerView === "iteration" && snapshot.iteration_detail) {
    ui.detail.setAttribute("aria-labelledby", "detail-title");
    renderIterationDetail(snapshot);
    return;
  }
  if (!node) return;
  ui.detail.setAttribute("aria-labelledby", "stage-" + state.stage);
  for (const control of ui["drawer-views"].children) {
    control.setAttribute("aria-pressed", control.dataset.drawerView === state.drawerView);
  }
  const criterion = target ? node.acs.find(ac => ac.id === target.ac) : null;
  const header = element("header", "detail-top");
  header.dataset.selectedNode = node.key;
  header.append(element("p", "eyebrow", node.local_id + " · 需求 " + eventLabel(node.requirements)),
    element("h3", "", localized(node.title)));
  const tags = element("div", "badges");
  tags.append(iterationTag(node.iteration), element("span", "tag", changes[node.change] ?? node.change),
    element("span", "tag", branches[node.branch] ?? node.branch));
  header.append(tags);
  if (node.iteration !== snapshot.selected) header.append(element("p", "muted", "沿用此功能的实际定义"));
  if (state.stage === "requirements" && state.drawerView === "stage" && !criterion) {
    appendPrototype(header, node.prototype, snapshot);
  }
  ui.detail.append(header);
  const compare = criterion ? null : comparison(node, snapshot);
  if (compare) ui.detail.append(compare);
  if (state.drawerView === "history") renderHistory(node, snapshot);
  else {
    if (!node.acs.length) ui.detail.append(empty("该功能在所选版本暂无验收标准"));
    for (const ac of criterion ? [criterion] : node.acs) ui.detail.append(renderAc(ac, node, snapshot));
    if (target) focusDetail(target);
  }
}

function returnFocus(trigger) {
  if (trigger?.isConnected && trigger.getClientRects().length) trigger.focus({preventScroll: true});
  else (canvas.control(state.focusKey) ?? ui.viewport).focus({preventScroll: true});
}

function closeArtifact() {
  const trigger = state.artifactTrigger;
  cancelRequest();
  clearArtifact();
  returnFocus(trigger);
}

function wrapArtifactFocus(event) {
  if (event.key !== "Tab" || event.defaultPrevented) return;
  const controls = [...ui.artifact.querySelectorAll("button:not([disabled]), a[href], summary, [tabindex]")]
    .filter(control => {
      const folded = control.closest("details:not([open])");
      return control.tabIndex >= 0 && control.getClientRects().length &&
        (!folded || folded.firstElementChild === control);
    });
  const focused = document.activeElement;
  const boundary = event.shiftKey ? controls[0] : controls.at(-1);
  if (!controls.length || (controls.includes(focused) && focused !== boundary)) return;
  event.preventDefault();
  (event.shiftKey ? controls.at(-1) : controls[0]).focus();
}

function closeDrawer() {
  const trigger = state.drawerTrigger ?? state.artifactTrigger;
  state.drawerOpen = false;
  state.drawerTrigger = null;
  cancelRequest();
  clearArtifact();
  renderDetail();
  returnFocus(trigger);
}

function textFrom(bytes) {
  try {
    const text = new TextDecoder("utf-8", {fatal: true}).decode(bytes);
    return /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/u.test(text) ? null : text;
  } catch {
    return null;
  }
}

async function openArtifact(ref, snapshot, trigger, documents = null) {
  if (!sameSelection(snapshot)) return;
  const request = beginRequest();
  clearArtifact();
  state.artifactTrigger = trigger;
  const iteration = ref.iteration ?? null;
  const title = ref.path || ref.label || "原件";
  ui["artifact-title"].textContent = title;
  ui["artifact-title"].title = title;
  ui["artifact-body"].append(element("p", "notice", "正在读取原件…"));
  ui.artifact.showModal();
  ui["artifact-body"].scrollTop = 0;
  try {
    const data = await readArtifact(ref, snapshot, request, documents);
    if (!active(request) || !sameSelection(snapshot)) return;
    const bytes = Uint8Array.from(atob(data.content), char => char.charCodeAt(0));
    const text = textFrom(bytes);
    const basename = (ref.path || "artifact.bin").split(/[/\\]/).at(-1);
    const filename = basename.replace(/[<>:"/\\|?*\u0000-\u001f]/gu, "_").slice(0, 160);
    state.artifactUrl = URL.createObjectURL(new Blob([bytes], {type: "application/octet-stream"}));
    const download = element("a", "quiet-link", "下载原件 · " + bytes.length + " 字节");
    download.href = state.artifactUrl;
    download.download = filename || "artifact.bin";
    const metadata = element("details", "reading-metadata");
    const rows = [["项目", data.project], ["迭代", iterationLabel(iteration)], ["SHA-256", data.sha256]];
    if (documents) rows.splice(1, 0, ["Spec", data.spec], ["事件", eventLabel(data.event)],
      ["文档范围", data.after ? "所选截点后登记" : "所选截点内"]);
    metadata.append(element("summary", "", "原文与版本信息"), facts(rows));
    if (text === null) {
      ui["artifact-body"].replaceChildren(element("p", "muted", "此原件无法作为文本预览。"), download, metadata);
    } else {
      metadata.append(download, element("pre", "artifact-text", text));
      const content = text.trim() ? readableArtifact(text, ref) : empty("原件没有正文。");
      ui["artifact-body"].replaceChildren(content, metadata);
    }
  } catch (error) {
    if (active(request) && sameSelection(snapshot)) {
      ui["artifact-body"].replaceChildren(element("p", "notice error", "读取原件失败 · " + error.message));
    }
  }
}

async function showReceived(snapshot, filters = {}) {
  if (!sameSelection(snapshot)) return;
  if (!isLatest(snapshot)) {
    snapshot = await loadProject(snapshot.project.id);
    if (!sameSelection(snapshot)) return;
  }
  const request = beginRequest();
  clearArtifact();
  ui["received-body"].replaceChildren(element("p", "notice", "正在读取当前晚到结果…"));
  state.receivedPending = true;
  ui.received.hidden = false;
  ui.received.focus();
  try {
    const result = await readJson(projectUrl(snapshot.project.id, "/received", filters), request);
    if (!active(request) || !sameSelection(snapshot)) return;
    state.receivedPending = false;
    if (result.project?.id !== snapshot.project.id || !Array.isArray(result.results) ||
        result.results.some(item => Object.entries(filters).some(([name, value]) => item[name] !== value))) {
      throw new Error("晚到结果响应不属于所选范围");
    }
    const items = result.results.map(item => {
      const entry = card(item.spec + " · " + item.ac + " · 测试 " + eventLabel(item.event), [
        ["原迭代", iterationLabel(item.iteration)], ["录入时间", item.recorded_at],
        ["候选事件", eventLabel(item.candidate)], ["用例事件", eventLabel(item.case)],
        ["提交 SHA", item.sha], ["检查类型", testMode(item)], ["实际结果", testOutcome(item)],
        ["退回", returnStages[item.return_to] ?? item.return_to],
      ]);
      appendEvidence(entry, item.refs, snapshot, "本项目收录的原件");
      return entry;
    });
    const scope = filters.spec
      ? filters.spec + " · 候选 " + eventLabel(filters.candidate) + " · 用例 " + eventLabel(filters.case)
      : "本项目已收录的结果，按原迭代、候选和用例展示。";
    ui["received-body"].replaceChildren(element("p", "muted", scope),
      ...(items.length ? items : [empty("该范围暂无晚到结果")]));
  } catch (error) {
    if (active(request) && sameSelection(snapshot)) {
      state.receivedPending = false;
      ui["received-body"].replaceChildren(element("p", "notice error", "读取晚到结果失败 · " + error.message));
    }
  }
}

ui.refresh.addEventListener("click", () => {
  if (!state.projectId) return;
  const snapshot = state.snapshot;
  loadProject(state.projectId, snapshot && isLatest(snapshot) ? null : state.requested);
});
ui["received-link"].addEventListener("click", event => {
  event.preventDefault();
  showReceived(state.snapshot);
});
ui["close-received"].addEventListener("click", () => {
  cancelRequest();
  clearReceived();
  clearArtifact();
  ui["received-link"].focus();
});
ui["close-artifact"].addEventListener("click", closeArtifact);
ui.artifact.addEventListener("cancel", event => {
  event.preventDefault();
  closeArtifact();
});
ui.artifact.addEventListener("keydown", wrapArtifactFocus);
ui["close-detail"].addEventListener("click", closeDrawer);
ui["output-documents"].addEventListener("click", openDocuments);
for (const control of ui["drawer-views"].children) {
  control.addEventListener("click", () => {
    state.drawerView = control.dataset.drawerView;
    cancelRequest();
    clearArtifact();
    renderDetail();
  });
}
document.addEventListener("keydown", event => {
  if (event.key !== "Escape" || ui.artifact.open) return;
  if (!ui["search-results"].hidden && ui.search.parentElement.contains(document.activeElement)) {
    ui.search.focus();
    ui["search-results"].hidden = true;
  } else if (!ui["detail-drawer"].hidden) closeDrawer();
  else if (ui["canvas-size"].value !== "normal") {
    resizeCanvas("normal");
    ui["canvas-size"].focus({preventScroll: true});
  } else return;
  event.preventDefault();
});

async function start() {
  mountStages();
  mountCanvasNavigation();
  const request = beginRequest();
  try {
    const response = await readJson("/api/projects", request);
    if (!active(request)) return;
    if (!Array.isArray(response.projects)) throw new Error("项目列表响应无效");
    state.projects = response.projects;
    renderProjectList();
    const target = new URLSearchParams(location.search);
    const project = state.projects.find(({id}) => id === target.get("project")) || state.projects[0];
    if (project) {
      const snapshot = await loadProject(project.id);
      const spec = target.get("spec");
      const iteration = snapshot?.iterations.filter((item) => item.spec === spec).at(-1);
      if (iteration && iteration.id !== snapshot.selected) await loadProject(project.id, iteration.id);
    }
    else setStatus("暂无登记项目");
  } catch (error) {
    if (active(request)) setStatus("读取项目列表失败 · " + error.message, true);
  }
}

start();
