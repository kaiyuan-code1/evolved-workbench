import {createCoverageView} from "./ac-coverage.js";
import {createCoverageMap} from "./coverage-map.js";
import {renderCoverageEvidence} from "./coverage-evidence.js";
import {activePeople, createActivityFeed} from "./coverage-activity.js";

const $ = (id) => document.getElementById(id);
const criterionFields = [["前提", "given"], ["操作", "when"], ["通过条件", "then"]];
const stateLabel = {
  not_ready: "前置条件尚未满足", not_run: "尚无实测", passed: "实测通过", stale: "实测已过期",
  pending: "待对账", assertion_failed: "断言失败", environment_blocked: "环境阻塞",
  unreadable: "暂时无法核对", blocked: "推进受阻", failed: "实测未通过", not_applicable: "不适用",
};
let snapshot = null;
let context = null;
let picked = null;
let featureFocus = null;
let rootFocus = false;
let matches = null;
let checksOpen = false;
let projectContextOpen = false;
let routeNotice = "";
let entry = readEntry();
let cancelEvidence;
let activity = null;
let agentsOpen = false;
let selectedAgent = null;
const narrowScreen = matchMedia("(max-width: 700px)");
const defaultPresentation = () => narrowScreen.matches ? "outline" : "map";
let presentation = entry.view || defaultPresentation();
let chosenPresentation = Boolean(entry.view);
let mode = "coverage";

function element(tag, value = null, classes = "") {
  const item = document.createElement(tag);
  if (value !== null) item.textContent = value;
  if (classes) item.className = classes;
  return item;
}

function enableActivity() {
  return mode === "coverage" && Boolean(context) && !narrowScreen.matches;
}

function syncActivityScope() {
  const enabled = enableActivity();
  if (!enabled) {
    agentsOpen = false;
    selectedAgent = null;
  }
  $("map-agents-toggle").hidden = !enabled;
  $("map-activity-legend").hidden = !enabled;
  $("map-activity-status").hidden = !enabled;
  activityFeed.setScope(enabled ? context.data : null);
  updateCoverageSummaries();
  renderAgents();
}

function activityStatus() {
  if (!activity || activity.phase === "loading") return "正在核对本机活动";
  if (activity.phase === "stale") return "活动待确认";
  if (activity.source?.state === "unbound") return "尚无宿主绑定";
  const hasAgents = [...activity.visibleRows.values()].some(({agents}) => agents.length);
  if (activity.source?.state !== "healthy") return hasAgents ? "部分宿主活动待确认" : "宿主活动待确认";
  return hasAgents ? "本机活动已核对" : "宿主已连接 · 暂无执行";
}

function appendObservation(container, caption, timestamp) {
  if (!Number.isFinite(timestamp)) return;
  const at = new Date(timestamp);
  if (!Number.isFinite(at.getTime())) return;
  const time = element("time", at.toLocaleTimeString("zh-CN", {hour12: false}));
  time.dateTime = at.toISOString();
  const recent = element("p", caption + " ", "activity-note");
  recent.append(time);
  container.append(recent);
}

function activityNotice(container) {
  const caption = activity?.source?.expired && activity.phase === "ready" ? "宿主观察已过期"
    : activity?.reason || activityStatus();
  container.append(element("p", caption, "activity-note"));
  if (activity?.phase !== "ready") appendObservation(container, "最近同版活动读取", activity?.lastAt);
  else appendObservation(container, "最后宿主观察", activity.source?.observedAt);
}

function updateActivitySection(container, elements) {
  const focus = container.contains(document.activeElement) ? document.activeElement.dataset.activityFocus : null;
  container.replaceChildren(...elements);
  if (!focus) return;
  const next = [...container.querySelectorAll("[data-activity-focus]")].find((node) => node.dataset.activityFocus === focus);
  next?.focus({preventScroll: true});
}

function agentButton(agent, onClick) {
  const button = element("button", null, "activity-person");
  button.type = "button";
  button.dataset.activityFocus = agent.id;
  button.append(element("strong", agent.name || agent.id), element("span", agent.role, "activity-role"),
    element("small", agent.id));
  button.addEventListener("click", onClick);
  return button;
}

function renderAgents() {
  const panel = $("map-agents-panel");
  panel.hidden = !(agentsOpen && enableActivity());
  $("map-agents-toggle").setAttribute("aria-expanded", String(!panel.hidden));
  if (panel.hidden) {
    $("map-agents-body").replaceChildren();
    return;
  }
  const {data} = context;
  const content = document.createDocumentFragment();
  content.append(element("p", `${data.scope.project} / ${data.scope.spec}`, "activity-scope"));
  if (activity?.phase !== "ready" || activity.source?.state !== "healthy") activityNotice(content);
  if (activity?.phase === "ready") {
    const people = activePeople(activity.visibleRows);
    const person = people.get(selectedAgent);
    if (selectedAgent) {
      const back = element("button", "全部执行者", "quiet-button");
      back.type = "button";
      back.addEventListener("click", () => {
        selectedAgent = null;
        renderAgents();
        $("map-agents-title").focus({preventScroll: true});
      });
      content.append(back);
    }
    if (person) {
      const who = element("p", [person.agent.name || person.agent.id, person.agent.role].filter(Boolean).join(" · "), "activity-person-name");
      content.append(who, element("p", person.agent.id, "activity-note"));
      const list = element("ul", null, "activity-rows");
      for (const {ac, task, action} of person.work) {
        const item = data.acs.find(({id}) => id === ac);
        if (!item) continue;
        const row = element("li");
        const button = element("button", `${ac} · ${item.title}`, "activity-ac");
        button.type = "button";
        button.dataset.activityFocus = ac;
        button.addEventListener("click", () => {
          agentsOpen = false;
          openAC(ac, picked?.feature || featureFocus, {clear: false});
        });
        row.append(button, element("p", [task, action].filter(Boolean).join(" · "), "activity-note"));
        list.append(row);
      }
      content.append(list);
    } else if (selectedAgent) {
      content.append(element("p", "此执行实例暂无已确认活动。", "activity-note"));
    } else if (!people.size) {
      if (activity.source?.state === "healthy")
        content.append(element("p", "当前范围暂无已确认的执行活动。", "activity-note"));
    } else {
      const list = element("ul", null, "activity-rows");
      for (const {agent, work} of people.values()) {
        const row = element("li");
        row.append(agentButton(agent, () => openAgent(agent.id)),
          element("p", work.map(({ac}) => ac).join(" · "), "activity-note"));
        list.append(row);
      }
      content.append(list);
    }
  }
  updateActivitySection($("map-agents-body"), [content]);
}

function openAgent(id) {
  selectedAgent = id;
  agentsOpen = true;
  renderAgents();
  $("map-agents-title").focus({preventScroll: true});
}

function renderACActivity() {
  const panel = $("review-ac-activity");
  if (!panel || !picked) return;
  panel.hidden = !enableActivity();
  if (panel.hidden) return;
  const content = document.createDocumentFragment();
  content.append(element("h5", "当前执行", "activity-title"));
  const row = activity?.visibleRows.get(picked.ac);
  if (activity?.phase !== "ready" || activity.source?.state !== "healthy") activityNotice(content);
  if (row) {
    const label = element("p", row.label, "activity-ac-status");
    label.dataset.activityLight = row.light;
    content.append(label);
    if (row.reason) content.append(element("p", row.reason, "activity-note"));
    const list = element("ul", null, "activity-rows");
    for (const agent of row.agents) {
      const item = element("li");
      item.append(agentButton(agent, () => openAgent(agent.id)),
        element("p", [agent.task, agent.action].filter(Boolean).join(" · "), "activity-note"));
      list.append(item);
    }
    if (list.childElementCount) content.append(list);
    else if (activity?.source?.state === "healthy" && activity.phase === "ready") {
      content.append(element("p", "当前暂无已确认执行者。", "activity-note"));
    }
    if (activity?.phase === "stale") appendObservation(content, "同版验收核对", activity.staticAt);
  } else {
    const last = activity?.rows.get(picked.ac);
    if (last?.light === "gold" || last?.light === "red")
      content.append(element("p", `上次同版活动读取：${last.label}`, "activity-note"));
  }
  updateActivitySection(panel, [content]);
}

function updateActivity(snapshot) {
  activity = snapshot;
  graph.setActivity(snapshot);
  const status = $("map-activity-status");
  const caption = activityStatus();
  if (status.textContent !== caption) status.textContent = caption;
  status.title = snapshot?.reason || caption;
  status.dataset.phase = snapshot?.phase || "inactive";
  status.dataset.source = snapshot?.source?.state || "unknown";
  updateCoverageSummaries();
  renderAgents();
  renderACActivity();
}

function reviewStatus(item) {
  return `${item.branch === "exception" ? "异常场景" : "正常场景"} · ${coverage.statusFor(item, stateLabel)}`;
}

function updateInspectorSummary() {
  const meta = $("review-side-body").querySelector(".review-ac-meta");
  if (!picked || !meta) return;
  const item = context.data.acs.find(({id}) => id === picked.ac);
  if (!item) return;
  meta.textContent = reviewStatus(item);
  const note = $("review-evidence-context");
  if (note) note.hidden = !coverage.isLive() || activity?.visibleRows.get(item.id)?.light !== "red";
}

function updateCoverageSummaries() {
  if (!context) return;
  const currentActivity = enableActivity() ? activity : null;
  const groups = coverage.setActivity(context.data, currentActivity);
  if (groups) {
    context.groups = groups;
    showRouteNotice();
  }
  $("coverage-phase").textContent = currentActivity && coverage.isLive() && currentActivity.phase !== "loading"
    ? currentActivity.phase === "stale" ? "活动待核对" : "实现与验证"
    : context.data.phase.label;
  updateInspectorSummary();
  const showingChecks = presentation === "map" ? checksOpen : !picked && !featureFocus && !rootFocus;
  if (!groups || !showingChecks) return;
  const body = $("review-side-body");
  const target = body.contains(document.activeElement) && document.activeElement.dataset.checkTarget;
  renderChecks();
  if (target) {
    const button = [...body.querySelectorAll("[data-check-target]")].find((item) => item.dataset.checkTarget === target);
    (button || $("review-side-title")).focus({preventScroll: true});
  }
}

function traceHref({project, spec, ac}, feature) {
  const route = "/trace?" + new URLSearchParams({project, spec, ac});
  return feature ? route + "#" + new URLSearchParams({feature}) : route;
}

function readEntry() {
  const params = new URLSearchParams(location.search);
  const fragment = new URLSearchParams(location.hash.slice(1));
  const view = fragment.get("view");
  return {
    project: params.get("project"), spec: params.get("spec"), ac: params.get("ac"), feature: params.get("feature"),
    view: view === "outline" || view === "map" ? view : null,
    root: fragment.get("focus") === "root",
  };
}

function syncLocation() {
  if (!context || entry || mode !== "coverage") return;
  const {project, spec} = context.data.scope;
  const params = new URLSearchParams({project, spec});
  const feature = picked?.feature || featureFocus;
  if (picked) params.set("ac", picked.ac);
  if (feature) params.set("feature", feature);
  const fragment = new URLSearchParams();
  if (rootFocus) fragment.set("focus", "root");
  if (chosenPresentation) fragment.set("view", presentation);
  const target = `${location.pathname}?${params}${fragment.size ? "#" + fragment : ""}`;
  if (target !== location.pathname + location.search + location.hash) history.replaceState(history.state, "", target);
}

function showRouteNotice() {
  $("coverage-route-notice")?.remove();
  if (!routeNotice) return;
  const status = $("coverage-status");
  const message = element("span", (status.textContent ? " · " : "") + routeNotice);
  message.id = "coverage-route-notice";
  status.append(message);
}

function describePhase(current, acs, coverage) {
  const detail = current.iteration_detail;
  if (coverage.some(({state}) => ["passed", "failed", "stale", "pending", "assertion_failed", "environment_blocked"].includes(state))) {
    return {label: "实现与验证"};
  }
  const reviews = detail.reviews.filter(({stage}) => stage === "requirements");
  if (!reviews.length) return {label: "待需求评审", planning: "待评审"};
  if (!reviews.some(({conclusion}) => conclusion === "passed") || acs.some(({state}) => state === "pending_review")) {
    return {label: "需求评审中", planning: "待需求评审完成"};
  }
  if (!acs.some(({design}) => design?.event)) return {label: "需求已评审 · 待设计", planning: "待设计"};
  if (!acs.some(({candidate, test}) => candidate || test)) {
    const reviewed = detail.reviews.some(({stage, conclusion}) => stage === "design" && conclusion === "passed");
    return {label: reviewed ? "设计已评审 · 尚未送测" : "设计已登记 · 尚未送测", planning: "尚未送测"};
  }
  return {label: "实现与验证"};
}

async function read(url, query, signal) {
  const current = snapshot;
  const {revision, ...fields} = query;
  const request = await fetch(url + "?" + new URLSearchParams(fields), {signal});
  const data = await request.json();
  if (!request.ok) throw new Error(data.error || "读取失败");
  if (url !== "/api/coverage") return data;
  const detail = current.iteration_detail;
  if (data.scope.project !== fields.project || data.scope.spec !== fields.spec
      || data.requirements.event !== detail.requirements || data.requirements.version !== detail.version) {
    throw new Error("覆盖页读取所选 Spec 的最新需求。历史需求可切换到项目画布核对。");
  }
  data.scope.revision = revision;
  const currentNodes = current.nodes.filter(({requirements}) => requirements === detail.requirements);
  const acs = currentNodes.flatMap(({acs}) => acs);
  data.criteria = new Map(acs.map((ac) => [ac.id, ac]));
  data.phase = describePhase(current, acs, data.acs);
  if (data.phase.planning && data.acs.every(({state}) => ["not_ready", "not_run"].includes(state))) {
    data.planningLabel = data.phase.planning;
  }
  return data;
}

function findings(groups) {
  const result = [];
  for (const group of groups) {
    if (!group.total) result.push({group, kind: "no-ac", label: "无验收标准", reason: "这个功能及其子功能没有已登记的 AC。"});
    if (group.attention || group.untested || group.pending) {
      const counts = [
        group.untested && `${group.untested} 条无当前实测`,
        group.attention && `${group.attention} 条${group.live ? "失败或阻塞" : "结果需关注"}`,
        group.pending && `${group.pending} 条待核对`,
      ].filter(Boolean);
      result.push({group, kind: "verification", label: "实测需关注", reason: counts.join(" · ")});
    }
    if (group.normalOnly) result.push({group, kind: "normal-only", label: "仅列正常场景",
      reason: "已有正常 AC。请核对本功能是否需要单独定义异常或恢复场景。"});
  }
  const order = ["no-ac", "verification", "normal-only"];
  return result.sort((left, right) => order.indexOf(left.kind) - order.indexOf(right.kind));
}

function matchingFeatures(data, found) {
  const query = $("coverage-search").value.trim().toLocaleLowerCase();
  return data.features.filter((feature) => found.visibleFeatures.has(feature.id)
    && (!found.visibleLinks.has(feature.id) || (query && `${feature.id} ${feature.title}`.toLocaleLowerCase().includes(query))));
}

function renderChecks() {
  cancelEvidence?.();
  const body = $("review-side-body");
  $("review-side-title").textContent = "覆盖检查";
  $("show-review-checks").hidden = true;
  body.replaceChildren();
  if (!context) return;
  const {data, groups} = context;
  if (matches?.data === data && matches.filter.filtering) {
    const found = matches.filter;
    $("review-side-title").textContent = "匹配结果";
    const owners = new Map();
    for (const [parent, ids] of found.visibleLinks) {
      for (const id of ids) if (!owners.has(id)) owners.set(id, parent);
    }
    const list = element("div", null, "feature-index");
    for (const item of data.acs.filter((ac) => owners.has(ac.id))) {
      const button = element("button", item.id + " · " + item.title);
      button.type = "button";
      button.dataset.checkTarget = "ac:" + item.id;
      button.addEventListener("click", () => openAC(item.id, owners.get(item.id), {clear: false}));
      list.append(button);
    }
    for (const f of matchingFeatures(data, found)) {
      const button = element("button", f.title);
      button.type = "button";
      button.dataset.checkTarget = "feature:" + f.id;
      button.addEventListener("click", () => openFeature(f.id));
      list.append(button);
    }
    if (!list.childElementCount) body.append(element("p", "当前范围没有符合条件的功能或验收标准。", "review-empty"));
    body.append(list);
    const clear = element("button", "清除查找与筛选", "quiet-button review-clear");
    clear.type = "button";
    clear.dataset.checkTarget = "clear";
    clear.addEventListener("click", () => resetSelection({focus: true}));
    body.append(clear);
    return;
  }
  appendCoverageBalance(body, data.acs);
  const issues = findings(groups);
  if (!issues.length) {
    const checking = !coverage.isLive() && data.acs.some(({state}) => state === null);
    body.append(element("p", checking ? "实测状态仍在核对。可以先展开功能查看已登记的验收判据。"
      : "当前已登记范围内，没有命中覆盖检查项。", "review-empty"));
  } else {
    const list = element("ul", null, "review-findings");
    for (const {group, kind, label, reason} of issues) {
      const row = element("li");
      const button = element("button", null, "review-finding");
      button.type = "button";
      button.dataset.kind = kind;
      button.dataset.feature = group.id;
      button.dataset.checkTarget = kind + ":" + group.id;
      button.append(element("span", label, "finding-label"), element("strong", group.title), element("span", reason, "finding-reason"));
      button.addEventListener("click", () => {
        coverage.revealFeature(group.id, {focus: presentation === "outline"});
        if (group.onlyDirectAC) openAC(group.onlyDirectAC, group.id);
        else openFeature(group.id);
      });
      row.append(button);
      list.append(row);
    }
    body.append(list);
  }
  if (presentation === "map") {
    body.append(element("h4", "按功能查看", "review-subheading"));
    const nav = element("nav", null, "feature-index");
    nav.setAttribute("aria-label", "按功能查看覆盖");
    const featureIds = new Set(data.features.map((f) => f.id));
    for (const feature of data.features.filter((f) => !featureIds.has(f.parent))) {
      const count = groups.find((g) => g.id === feature.id)?.total ?? 0;
      const button = element("button");
      button.type = "button";
      button.dataset.checkTarget = "feature:" + feature.id;
      button.append(element("span", feature.title), element("small", count + " AC"));
      button.addEventListener("click", () => openFeature(feature.id));
      nav.append(button);
    }
    body.append(nav);
  }
}

function appendCoverageBalance(body, acs) {
  const exceptions = acs.filter((ac) => ac.branch === "exception").length;
  const balance = element("div", null, "coverage-balance");
  const counts = element("p");
  counts.append(element("span", "正常场景"), element("strong", String(acs.length - exceptions)),
    element("span", "异常场景"), element("strong", String(exceptions)));
  const bar = element("div", null, "balance-bar");
  bar.setAttribute("aria-hidden", "true");
  const normal = element("i");
  normal.style.width = (acs.length ? 100 * (acs.length - exceptions) / acs.length : 0) + "%";
  bar.append(normal);
  balance.append(counts, bar);
  body.append(balance);
}

function showMap() {
  if (!context || matches?.data !== context.data || presentation !== "map") return;
  const selection = picked || (featureFocus ? {feature: featureFocus} : rootFocus ? {root: true} : null);
  graph.show(context.data, context.groups, matches.filter, selection);
}

function activeFeature(id) {
  return context?.data.features.find((feature) => feature.id === id);
}

function mapMode() {
  if (picked) return "ac";
  if (featureFocus) return "feature";
  return rootFocus ? "root" : "overview";
}

function updateNavigation() {
  const view = mapMode();
  document.body.dataset.mapMode = view;
  const map = document.body.classList.contains("map-workspace");
  document.body.classList.toggle("context-open", map && projectContextOpen);
  document.body.classList.toggle("map-checks-open", map && checksOpen);
  $("map-context-toggle").setAttribute("aria-controls", narrowScreen.matches
    ? "workbench-sidebar project-context iteration-context" : "project-context iteration-context");
  $("map-context-toggle").setAttribute("aria-expanded", String(map && projectContextOpen));
  $("map-checks-toggle").setAttribute("aria-expanded", String(map && checksOpen));
  $("map-back").disabled = view === "overview";
  $("map-back").textContent = view === "root" ? "返回全树" : "返回上一级";

  const trail = $("map-trail");
  const trailKey = context ? JSON.stringify([context.data.scope, view, picked?.ac, picked?.feature || featureFocus]) : "";
  if (trail.dataset.path === trailKey) return;
  trail.dataset.path = trailKey;
  trail.replaceChildren();
  if (!context) return;
  const home = element("button", "全树", "map-crumb");
  home.type = "button";
  home.id = "map-home";
  if (view === "overview") home.setAttribute("aria-current", "page");
  home.addEventListener("click", () => resetSelection({focus: true}));
  trail.append(home);
  if (view === "overview") return;

  function addCrumb(label, action) {
    const crumb = element(action ? "button" : "span", label, "map-crumb");
    if (action) {
      crumb.type = "button";
      crumb.addEventListener("click", action);
    } else crumb.setAttribute("aria-current", "location");
    trail.append(crumb);
  }

  addCrumb(context.data.requirements.title, view === "root" ? null : openRoot);
  const path = new Map();
  for (let row = activeFeature(picked?.feature || featureFocus); row && !path.has(row.id); row = activeFeature(row.parent)) {
    path.set(row.id, row);
  }
  for (const feature of [...path.values()].reverse()) {
    addCrumb(feature.title, featureFocus === feature.id ? null : () => openFeature(feature.id));
  }
  if (picked) {
    const leaf = context.data.acs.find(({id}) => id === picked.ac);
    if (leaf) addCrumb(leaf.title, null);
  }
}

function refreshWorkspace() {
  syncActivityScope();
  updateNavigation();
  showMap();
  showRouteNotice();
  if (presentation === "map" && checksOpen) renderChecks();
  else if (picked) renderInspector();
  else if (featureFocus) renderFeature();
  else if (rootFocus && presentation === "outline") renderRoot();
  else renderChecks();
  syncLocation();
}

function focusSelection() {
  if (presentation === "outline") {
    $("review-side-title").focus();
    return;
  }
  const view = mapMode();
  const selected = picked || featureFocus;
  requestAnimationFrame(() => {
    if (view !== mapMode() || selected !== (picked || featureFocus) || presentation !== "map") return;
    const target = view === "overview" ? $("map-home")
      : $("coverage-map").querySelector('.map-node[data-role="origin"]') || $("map-back");
    target?.focus({preventScroll: true});
  });
}

function setPresentation(value) {
  presentation = value;
  const map = value === "map";
  document.body.classList.toggle("map-workspace", map && mode === "coverage" && Boolean(snapshot?.iteration_detail));
  $("coverage-map").hidden = !map || !context;
  $("coverage-tree").hidden = map && Boolean(context);
  $("expand-coverage").hidden = map;
  $("coverage-view-switch").hidden = !context;
  $("show-coverage-map").setAttribute("aria-pressed", String(map));
  $("show-coverage-outline").setAttribute("aria-pressed", String(!map));
  $("review-tree-title").textContent = map ? "需求关系图" : "功能与验收";
  refreshWorkspace();
}

function clearFocus() {
  picked = null;
  featureFocus = null;
  rootFocus = false;
}

function resetSelection({focus = false, showChecks = false} = {}) {
  entry = null;
  routeNotice = "";
  clearFocus();
  coverage.clearSelection();
  checksOpen = showChecks;
  refreshWorkspace();
  if (focus) focusSelection();
}

function openRoot({focus = true} = {}) {
  if (!context) return;
  entry = null;
  routeNotice = "";
  clearFocus();
  rootFocus = true;
  checksOpen = false;
  coverage.forgetSelection();
  refreshWorkspace();
  if (focus) focusSelection();
}

function renderRoot() {
  if (!context) return;
  cancelEvidence?.();
  const {data} = context;
  $("review-side-title").textContent = "需求概况";
  $("show-review-checks").hidden = false;
  const body = $("review-side-body");
  body.replaceChildren(element("h4", data.requirements.title, "review-ac-title"));
  for (const feature of data.features.filter(({parent}) => !activeFeature(parent))) {
    const button = element("button", feature.title, "review-related-action");
    button.type = "button";
    button.addEventListener("click", () => openFeature(feature.id));
    body.append(button);
  }
}

function goBack() {
  if (picked?.feature) openFeature(picked.feature);
  else if (featureFocus) {
    const parent = activeFeature(activeFeature(featureFocus)?.parent);
    if (parent) openFeature(parent.id);
    else openRoot();
  } else resetSelection({focus: true});
}

function renderFeature() {
  if (!context || !featureFocus) return;
  const {data} = context;
  const feature = data.features.find((f) => f.id === featureFocus);
  if (!feature) return;
  cancelEvidence?.();
  const body = $("review-side-body");
  $("review-side-title").textContent = "功能覆盖";
  $("show-review-checks").hidden = false;
  body.replaceChildren(element("p", feature.id, "review-feature-context"), element("h4", feature.title, "review-ac-title"));
  const acs = data.acs.filter((ac) => ac.features.includes(feature.id));
  const children = data.features.filter((f) => f.parent === feature.id);
  if (children.length) {
    body.append(element("h5", "子功能", "review-related-heading"));
    for (const child of children) {
      const childLink = element("button", child.title, "review-related-action");
      childLink.type = "button";
      childLink.addEventListener("click", () => openFeature(child.id));
      body.append(childLink);
    }
  }
  if (acs.length) {
    body.append(element("h5", "直接关联的验收标准", "review-related-heading"));
    appendCoverageBalance(body, acs);
    const list = element("ul", null, "review-related");
    for (const ac of acs) {
      const row = element("li");
      const link = element("button", ac.id + " · " + ac.title, "review-related-action");
      link.type = "button";
      link.addEventListener("click", () => openAC(ac.id, feature.id));
      row.append(link);
      list.append(row);
    }
    body.append(list);
  } else {
    body.append(element("p", "此功能尚无直接关联的验收标准。", "review-empty"));
  }
}

function openFeature(feature, {focus = true} = {}) {
  if (!activeFeature(feature)) return;
  if (matches?.filter.filtering && !matches.filter.visibleFeatures.has(feature)) coverage.resetFilters();
  entry = null;
  routeNotice = "";
  clearFocus();
  featureFocus = feature;
  checksOpen = false;
  coverage.revealFeature(feature, {focus: false, clear: false});
  refreshWorkspace();
  if (focus) focusSelection();
}

function openAC(ac, feature, {clear = true, focus = true} = {}) {
  if (!context) return;
  const {data} = context;
  const criterion = data.acs.find(({id}) => id === ac);
  if (!criterion) return;
  const parents = criterion.features.filter((id) => activeFeature(id));
  const owner = parents.includes(feature) ? feature : parents[0];
  if (clear && matches?.filter.filtering) coverage.resetFilters();
  entry = null;
  routeNotice = "";
  clearFocus();
  picked = {ac, feature: owner};
  checksOpen = false;
  coverage.revealAC(ac, owner, {clear: false});
  refreshWorkspace();
  if (focus) focusSelection();
}

function renderInspector() {
  if (!picked || !context) return;
  const {data} = context;
  const {ac, feature} = picked;
  const item = data.acs.find(({id}) => id === ac);
  if (!item) return;
  const criterion = data.criteria.get(ac);
  cancelEvidence?.();
  const body = $("review-side-body");
  $("review-side-title").textContent = "验收判据";
  $("show-review-checks").hidden = false;
  const featureTitle = data.features.find(({id}) => id === feature)?.title;
  body.replaceChildren(
    element("p", featureTitle || data.scope.spec, "review-feature-context"),
    element("h4", `${ac} · ${item.title}`, "review-ac-title"),
    element("p", reviewStatus(item), "review-ac-meta"),
  );
  const parents = item.features.map(activeFeature).filter(Boolean);
  if (parents.length) {
    const parentLinks = element("nav", null, "map-parents");
    const label = parents.length > 1 ? "共同归属" : "所属功能";
    parentLinks.setAttribute("aria-label", label);
    parentLinks.append(element("span", label, "review-feature-context"));
    for (const parent of parents) {
      const button = element("button", parent.title, "review-related-action");
      button.type = "button";
      button.dataset.feature = parent.id;
      if (parent.id === feature) button.dataset.origin = "true";
      button.addEventListener("click", () => openFeature(parent.id));
      parentLinks.append(button);
    }
    body.append(parentLinks);
  }
  const currentActivity = element("section", null, "review-ac-activity");
  currentActivity.id = "review-ac-activity";
  body.append(currentActivity);
  renderACActivity();
  const evidenceContext = element("p", "下方验收证据对应所选截点。当前失败或阻塞见执行状态。", "review-empty");
  evidenceContext.id = "review-evidence-context";
  body.append(evidenceContext);
  updateInspectorSummary();
  const evidence = element("div");
  if (item.state === "passed") body.append(evidence);
  if (criterion) {
    const list = element("dl", null, "review-criteria");
    for (const [label, field] of criterionFields) {
      if (criterion[field]) list.append(element("dt", label), element("dd", criterion[field]));
    }
    body.append(list);
  } else {
    body.append(element("p", "所选版本的判据文本暂不可读。", "review-empty"));
  }
  if (!evidence.isConnected) body.append(evidence);
  cancelEvidence = renderCoverageEvidence({panel: evidence, data, item, element});
  const related = item.branch === "exception"
    ? data.acs.filter(({id}) => item.related_acs.includes(id))
    : data.acs.filter((candidate) => candidate.branch === "exception" && candidate.related_acs.includes(ac));
  if (related.length) {
    body.append(element("h5", item.branch === "exception" ? "关联的正常场景" : "对应的异常场景", "review-related-heading"));
    const links = element("ul", null, "review-related");
    for (const other of related) {
      const row = element("li");
      const button = element("button", `${other.id} · ${other.title}`, "review-related-action");
      button.type = "button";
      button.addEventListener("click", () => openAC(other.id, feature));
      row.append(button);
      links.append(row);
    }
    body.append(links);
  }
  const trace = element("a", "查看完整追溯与原件", "review-trace");
  trace.href = traceHref({...data.scope, ac}, feature);
  body.append(trace);
}

const graph = createCoverageMap({
  $, element, onFeature: openFeature, onRoot: openRoot, onReset: () => resetSelection({focus: true}),
  onAC(ac, feature) {
    openAC(ac, feature, {clear: matches?.filter.filtering && !matches.filter.visibleLinks.get(feature)?.has(ac)});
  },
});
const activityFeed = createActivityFeed(updateActivity);

const coverage = createCoverageView({
  $, element, read, href: traceHref,
  onSelect({project, spec, revision, ac}, feature) {
    const scope = context?.data.scope;
    if (!scope || scope.project !== project || scope.spec !== spec || scope.revision !== revision) return;
    openAC(ac, feature, {clear: false});
  },
  onCatalog() {},
  onFilter(data, filter) {
    const key = JSON.stringify([$("coverage-search").value, $("coverage-filter").value]);
    const changed = matches?.data === data && matches.key !== key;
    matches = {data, filter, key};
    if (context?.data !== data) return;
    if (changed) {
      entry = null;
      routeNotice = "";
      clearFocus();
      checksOpen = filter.filtering;
      coverage.forgetSelection();
      refreshWorkspace();
    } else {
      showMap();
      showRouteNotice();
    }
  },
  onReview(data, groups) {
    if (data.scope.project !== snapshot?.project.id || data.scope.spec !== snapshot?.iteration_detail?.spec
        || data.scope.revision !== String(snapshot?.iteration_detail?.requirements)) return;
    context = {data, groups};
    $("coverage-phase").hidden = false;
    restoreEntry();
    if (picked) {
      const item = data.acs.find(({id}) => id === picked.ac);
      if (!item) picked = null;
      else if (!item.features.includes(picked.feature) || !activeFeature(picked.feature)) {
        picked.feature = item.features.find((id) => activeFeature(id));
      }
    }
    if (featureFocus && !activeFeature(featureFocus)) featureFocus = null;
    setPresentation(presentation);
  },
});

function restoreEntry() {
  if (!entry || !context) return;
  const {data} = context;
  const {project, spec} = data.scope;
  if (entry.project && entry.project !== project) return;
  if (entry.spec && entry.spec !== spec && !entry.resume && snapshot.iterations.some((row) => row.spec === entry.spec)) return;

  const target = entry;
  entry = null;
  routeNotice = "";
  clearFocus();
  checksOpen = false;
  coverage.forgetSelection();
  if (target.resume && target.spec !== spec) return;
  const ac = target.ac && data.acs.find(({id}) => id === target.ac);
  const parent = target.feature && activeFeature(target.feature);
  if ((target.spec && target.spec !== spec) || (target.ac && !ac) || (target.feature && !parent)
      || (ac && parent && !ac.features.includes(parent.id))) {
    routeNotice = "链接指定的节点不属于当前需求。可从全树重新选择。";
    return;
  }
  if (ac) {
    const feature = parent?.id || ac.features.find((id) => activeFeature(id));
    picked = {ac: ac.id, feature};
    coverage.revealAC(ac.id, feature, {clear: false});
  } else if (parent) {
    featureFocus = parent.id;
    coverage.revealFeature(parent.id, {focus: false, clear: false});
  } else rootFocus = target.root;
}

function render() {
  const detail = snapshot?.iteration_detail;
  const showCoverage = mode === "coverage" && Boolean(detail);
  document.body.classList.toggle("map-workspace", showCoverage && presentation === "map");
  $("coverage-switch").hidden = !detail;
  $("coverage-overview").hidden = !showCoverage;
  for (const block of [$("stages"), $("highlight"), document.querySelector(".change-bar"), document.querySelector(".workspace")]) {
    block.hidden = showCoverage;
  }
  $("show-coverage").setAttribute("aria-pressed", String(showCoverage));
  $("show-canvas").setAttribute("aria-pressed", String(!showCoverage));
  if (!showCoverage) {
    syncActivityScope();
    updateNavigation();
    return;
  }
  const scope = {project: snapshot.project.id, spec: detail.spec, revision: String(detail.requirements)};
  if (entry?.project && entry.project !== scope.project) {
    if (!entry.resume) routeNotice = "链接指定的项目暂不可用。可从当前全树重新选择。";
    entry = null;
  }
  coverage.show(scope);
}

export function updateCoverageWorkspace(current) {
  if (current === snapshot) return;
  if (!current && snapshot && !entry && mapMode() !== "overview") entry = {...readEntry(), resume: true};
  const sameSelection = current?.selected === snapshot?.selected && current?.project.id === snapshot?.project.id
    && current?.iteration_detail?.requirements === snapshot?.iteration_detail?.requirements
    && current?.iteration_detail?.version === snapshot?.iteration_detail?.version;
  if (!sameSelection) {
    $("coverage-phase").hidden = true;
    context = null;
    syncActivityScope();
    clearFocus();
    checksOpen = false;
    projectContextOpen = false;
    routeNotice = "";
    matches = null;
  }
  snapshot = current;
  if (!sameSelection) setPresentation(presentation);
  render();
}

$("show-coverage").addEventListener("click", () => {
  mode = "coverage";
  render();
});

$("show-canvas").addEventListener("click", () => {
  mode = "canvas";
  render();
});

$("show-review-checks").addEventListener("click", () => {
  resetSelection({showChecks: true});
  $("review-side-title").focus();
});

$("map-back").addEventListener("click", goBack);
$("map-context-toggle").addEventListener("click", () => {
  projectContextOpen = !projectContextOpen;
  updateNavigation();
});
$("map-checks-toggle").addEventListener("click", () => {
  checksOpen = !checksOpen;
  refreshWorkspace();
});

function closeAgents() {
  agentsOpen = false;
  renderAgents();
  $("map-agents-toggle").focus({preventScroll: true});
}

$("map-agents-toggle").addEventListener("click", () => {
  if (agentsOpen) closeAgents();
  else openAgent(null);
});
$("map-agents-close").addEventListener("click", closeAgents);

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || event.defaultPrevented || mode !== "coverage" || !context
      || document.querySelector("dialog[open]") || !$("coverage-overview").contains(event.target)) return;
  if (agentsOpen) {
    event.preventDefault();
    closeAgents();
    return;
  }
  if (mapMode() === "overview" && !checksOpen && !matches?.filter.filtering) return;
  event.preventDefault();
  goBack();
});

window.addEventListener("popstate", () => {
  entry = readEntry();
  chosenPresentation = Boolean(entry.view);
  presentation = entry.view || defaultPresentation();
  if (!context) return;
  const {project, spec} = context.data.scope;
  if ((entry.project && entry.project !== project) || (entry.spec && entry.spec !== spec)) {
    location.reload();
    return;
  }
  restoreEntry();
  setPresentation(presentation);
});

function changeView(value) {
  setPresentation(value);
}

for (const [id, value] of [["show-coverage-map", "map"], ["show-coverage-outline", "outline"]]) {
  $(id).addEventListener("click", () => {
    chosenPresentation = true;
    changeView(value);
  });
}
narrowScreen.addEventListener("change", () => {
  if (!chosenPresentation) changeView(defaultPresentation());
  else {
    syncActivityScope();
    renderACActivity();
    updateNavigation();
  }
});
$("coverage-search").addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || presentation !== "map" || !matches?.filter.filtering) return;
  const query = event.currentTarget.value.trim().toLocaleLowerCase();
  const feature = matchingFeatures(matches.data, matches.filter).find(({id, title}) => [id, title]
    .some((text) => text.toLocaleLowerCase() === query));
  if (feature) {
    event.preventDefault();
    openFeature(feature.id);
    return;
  }
  const found = [...matches.filter.visibleLinks].find(([, ids]) => ids.size);
  if (found) {
    event.preventDefault();
    openAC([...found[1]][0], found[0], {clear: false});
  } else if (matches.filter.visibleFeatures.size) {
    event.preventDefault();
    openFeature(matches.filter.visibleFeatures.values().next().value);
  }
});
