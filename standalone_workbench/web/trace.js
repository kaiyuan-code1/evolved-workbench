import {renderAnswer} from "./trace-summary.js";
import {createCoverageView} from "./ac-coverage.js";

const $ = (id) => document.getElementById(id);
const scopeKeys = ["project", "spec", "ac"];
const filterKeys = ["stage", "role", "actor", "task"];
const urlKeys = [...scopeKeys, ...filterKeys, "at", "limit"];
const collections = new Map();
let catalogNotice = "正在读取项目和迭代…";

function selectCollection(query) {
  const identity = JSON.stringify([query.project, query.spec]);
  $("collection").value = collections.has(identity) ? identity : "";
}

const stages = [
  {label: "需求与来源", kinds: ["source", "requirements", "ac"]},
  {label: "路由与设计", kinds: ["route", "design", "decision"]},
  {label: "实现与候选", kinds: ["task_plan", "task", "task_done", "implementation", "candidate", "source_candidate", "candidate_projection"]},
  {label: "独立验证", kinds: ["case", "test", "verification", "root_evidence", "sample"]},
  {label: "交付", kinds: ["handoff", "delivery", "production", "retrospective"]},
];
const stageLabels = {
  requirements: "需求", design: "设计", implementation: "实现", verification: "验证",
  delivery: "交付", review: "评审", recovery: "恢复", dispatch: "派发",
  retrospective: "复盘", process: "请求过程",
};
const processLabels = {
  requirements: "需求登记", route: "路由", design: "设计登记", review: "独立评审",
  task_plan: "任务计划", task_done: "任务交付", candidate: "候选登记", case: "独立用例",
  test: "实测", handoff: "交接", delivery: "交付", checkpoint: "恢复检查点",
  host_capture: "宿主观察", root_evidence: "根验收证据", reserve: "请求意图",
  claim: "请求认领", launch: "请求启动", finish: "请求结束",
};
const states = {
  accepted: "已采纳", approved: "已批准", passed: "已通过", failed: "已失败",
  assertion_failed: "断言失败", environment_blocked: "环境阻塞", not_ready: "尚未具备实测条件",
  not_run: "未运行", pending: "待对账", related_unknown: "关联操作未知", stale: "已过期",
  unknown: "未知", not_applicable: "不适用", blocked: "阻塞", missing: "缺少记录",
  missing_rationale: "理由缺失", dependency_unverified: "前置未核验",
  sample_source_unavailable: "样例证据源不可读", legacy_history_unavailable: "旧账本缺少请求历史",
  technical_complete: "技术完成", completed: "已完成", current: "当前", historical: "历史",
  recorded: "已登记", reviewed: "已评审", reserve: "意图已录", claim: "已认领", launch: "已启动",
};
const valueLabels = {
  ac: "验收标准", actor: "执行人", assertion_executed: "断言已执行", base: "基准提交",
  branch: "分支", candidate: "候选事件", case: "用例事件", case_id: "用例编号",
  commit: "提交", design: "设计事件", environment: "执行环境", event: "事件",
  given: "前提", label: "名称", location: "位置", locations: "实现位置",
  locator: "定位", mechanism: "机制", mode: "执行模式", observed: "实际观察",
  outcome: "结果", passed: "通过", path: "路径", phase: "执行阶段", project: "项目",
  rationale: "理由", reason: "原因", recovery: "恢复", related_acs: "关联验收标准",
  requirements: "需求事件", result: "结果", return_to: "回退阶段", sha: "Git SHA",
  sha256: "SHA-256", spec: "Spec", source: "来源", source_candidate: "源码候选",
  state: "状态", target: "交付目标", technical_handoff: "技术交接", test: "测试事件",
  then: "预期结果", tradeoff: "取舍", verification: "验证", version: "版本",
  when: "操作", writes: "实际改动", user_approval: "用户批准",
};
const state = {
  generation: 0, catalogGeneration: 0, query: {}, data: null, request: null, artifact: null,
  versionItems: [], process: [], processAfter: null, versionAfter: null,
};

function element(tag, text = null, className = "") {
  const node = document.createElement(tag);
  if (text !== null) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function paramsText(path, query) {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== "") params.set(name, String(value));
  }
  return params.size ? `${path}?${params}` : path;
}

async function read(path, query = {}, signal = undefined) {
  const response = await fetch(paramsText(path, query), {signal});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `读取失败（HTTP ${response.status}）`);
  return data;
}

const factsReady = read("/assets/trace-facts.json").catch(() => null);

const coverageView = createCoverageView({$, element, read, href: (query) => paramsText("/trace", query),
  onSelect(query) {
    $("ac").value = query.ac;
    $("filter-form").reset();
    loadTrace(query, true, true);
  },
  onCatalog(scope, acs) {
    if ($("project").value === scope.project && $("spec").value === scope.spec) {
      optionList($("acs"), acs.map(({id, title}) => [id, title]));
    }
  },
});

function optionList(container, rows) {
  container.replaceChildren(...rows.map(([value, title]) => {
    const option = element("option", title);
    option.value = value;
    return option;
  }));
}

function notice(text) {
  $("notice").hidden = !text;
  $("notice").textContent = text;
}

function selectedFields(keys) {
  const query = {};
  for (const key of keys) {
    const value = $(key).value.trim();
    if (value) query[key] = value;
  }
  return query;
}

function scalar(value, name) {
  if (value === null) return "未记录";
  if (value === true) return "是";
  if (value === false) return "否";
  if (name === "state") return states[value] || value;
  if (name === "branch") return ({main: "正常", exception: "异常"})[value] || value;
  return String(value);
}

function valueView(value, name = "") {
  if (Array.isArray(value)) {
    if (!value.length) return element("span", "无");
    const list = element("ul", null, "value-list");
    for (const item of value) {
      const row = element("li");
      row.append(valueView(item, name));
      list.append(row);
    }
    return list;
  }
  if (value && typeof value === "object") {
    const list = element("dl", null, "values");
    for (const [key, item] of Object.entries(value)) {
      const field = element("dd");
      field.append(valueView(item, key));
      list.append(element("dt", valueLabels[key] || key), field);
    }
    return list;
  }
  return element("span", scalar(value, name));
}

function statusBadge(status) {
  const badge = element("span", states[status] || status, "badge");
  if (status) badge.dataset.state = status;
  return badge;
}

function gapText(gap) {
  if (typeof gap === "string") return states[gap] || gap;
  const status = gap.state || gap.code;
  return [states[status] || status, gap.reason || gap.message].filter(Boolean).join(" · ");
}

function gapList(gaps) {
  const list = element("ul", null, "gaps");
  for (const gap of gaps || []) {
    const description = gapText(gap);
    if (description) list.append(element("li", description));
  }
  return list;
}

function referenceURL(ref, project) {
  if (!/^[0-9a-f]{64}$/.test(ref.sha256)) return null;
  const sample = ref.sample;
  if (sample) {
    if (!["layout", "orders"].includes(sample) || !ref.root_evidence || !state.data) return null;
    const scope = state.data.scope;
    return paramsText("/api/trace/sample-artifact", {
      project: scope.project, spec: scope.spec, root_evidence: ref.root_evidence, sample, sha256: ref.sha256,
    });
  }
  const scope = ref.project || project;
  if (!/^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$/.test(scope)) return null;
  return paramsText(`/api/project/${encodeURIComponent(scope)}/artifact/${ref.sha256}`, {
    iteration: ref.iteration,
  });
}

async function inspectArtifact(url, ref, label) {
  state.artifact?.abort();
  const request = new AbortController();
  state.artifact = request;
  const dialog = $("artifact");
  const body = $("artifact-body");
  $("artifact-title").textContent = label;
  body.replaceChildren(element("p", "正在读取原件…"));
  if (!dialog.open) dialog.showModal();
  try {
    const artifact = await read(url, {}, request.signal);
    if (artifact.encoding !== "base64" || artifact.sha256 !== ref.sha256
        || (ref.project && artifact.project !== ref.project)) {
      throw new Error("原件摘要与当前引用不一致。");
    }
    const bytes = Uint8Array.from(atob(artifact.content), (character) => character.charCodeAt(0));
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    const actual = [...digest].map((byte) => byte.toString(16).padStart(2, "0")).join("");
    if (request.signal.aborted) return;
    if (actual !== ref.sha256) throw new Error("原件字节与当前摘要不一致。");
    const pngSignature = [137, 80, 78, 71, 13, 10, 26, 10];
    const isPNG = pngSignature.every((byte, index) => bytes[index] === byte);
    const isJPEG = bytes[0] === 255 && bytes[1] === 216 && bytes[2] === 255;
    body.replaceChildren(element("code", artifact.sha256));
    if (isPNG || isJPEG) {
      const image = element("img");
      image.src = `data:image/${isPNG ? "png" : "jpeg"};base64,${artifact.content}`;
      image.alt = label;
      body.append(image);
    } else {
      const preview = new TextDecoder().decode(bytes.slice(0, 38_000));
      body.append(element("pre", preview));
      if (bytes.length > 38_000) body.append(element("p", "已显示原件开头。"));
    }
    const original = element("a", "打开原始回读");
    original.href = url;
    body.append(original);
  } catch (error) {
    if (!request.signal.aborted) body.replaceChildren(element("p", error.message));
  }
}

function referenceList(refs, project) {
  const list = element("ul", null, "refs");
  for (const ref of refs || []) {
    const label = ref.label || ref.path || [ref.ac, ref.kind].filter(Boolean).join(" · ") || "原件";
    const row = element("li");
    row.append(evidenceButton(ref, project, label) || element("span", label));
    if (ref.sha256) row.append(element("code", ref.sha256, "ref-sha"));
    list.append(row);
  }
  return list;
}

function evidenceButton(ref, project, label) {
  const url = referenceURL(ref, project);
  if (!url) return null;
  const button = element("button", label, "artifact-link");
  button.type = "button";
  button.addEventListener("click", () => inspectArtifact(url, ref, label));
  return button;
}

function identity(value) {
  return value && typeof value === "object"
    ? String(value.id || value.node || "") : String(value ?? "");
}

function renderCard(node, index, edges, nodeIndex) {
  const card = element("article", null, "node");
  card.id = `node-${index}`;
  card.tabIndex = -1;
  const header = element("header");
  header.append(element("h4", node.title || node.kind));
  if (node.state) header.append(statusBadge(node.state));
  card.append(header);
  const parts = [node.owner, node.event == null ? null : `事件 #${node.event}`].filter(Boolean);
  if (node.project && node.project !== state.data.scope.project) parts.unshift([node.project, node.spec].filter(Boolean).join(" / "));
  if (parts.length) card.append(element("p", parts.join(" · "), "meta"));
  if (node.version) card.append(element("code", node.version, "version-id"));
  if (node.text) card.append(element("p", node.text, "node-text"));
  if (node.rationale) {
    const rationale = element("p", null, "rationale");
    rationale.append(element("strong", "理由"), document.createTextNode(node.rationale));
    card.append(rationale);
  }
  const details = element("details");
  details.append(element("summary", "查看证据"));
  if (node.values && Object.keys(node.values).length) details.append(valueView(node.values));
  if (node.refs?.length) details.append(referenceList(node.refs, node.project || state.data.scope.project));
  const related = element("ul", null, "relations");
  for (const edge of edges) {
    const target = nodeIndex.get(identity(edge.to));
    if (target === undefined || target === index) continue;
    const row = element("li");
    const button = element("button", `${edge.relation || "关联"} · ${state.data.graph.nodes[target].title}`, "artifact-link");
    button.type = "button";
    button.addEventListener("click", () => $(`node-${target}`).focus());
    row.append(button);
    related.append(row);
  }
  if (related.childElementCount) details.append(related);
  if (details.childElementCount > 1) card.append(details);
  if (node.gaps?.length) card.append(gapList(node.gaps));
  return card;
}

function renderGraph(graph) {
  const levels = [...stages, {label: "关联证据", kinds: []}];
  const lists = levels.map(() => []);
  const links = new Map();
  const indices = new Map();
  graph.nodes.forEach((node, index) => indices.set(String(node.id), index));
  for (const edge of graph.edges || []) {
    const source = identity(edge.from);
    if (!links.has(source)) links.set(source, []);
    links.get(source).push(edge);
  }
  graph.nodes.forEach((node, index) => {
    const level = levels.findIndex(({kinds}) => kinds.includes(node.kind));
    lists[level < 0 ? lists.length - 1 : level].push(renderCard(node, index, links.get(String(node.id)) || [], indices));
  });
  $("graph").replaceChildren(...levels.flatMap(({label}, index) => {
    if (!lists[index].length) return [];
    const level = element("li", null, "lane");
    level.append(element("h3", label, "lane-title"), ...lists[index]);
    return [level];
  }));
}

function renderProcess() {
  if (!$("process-panel").open) return;
  $("process-list").replaceChildren(...state.process.map((record) => {
    const row = element("li", null, "process-item");
    const heading = element("header");
    const label = record.title || processLabels[record.kind] || record.kind || stageLabels[record.stage];
    heading.append(element("strong", label));
    if (record.state) {
      const status = statusBadge(record.state);
      if (record.kind === "finish") {
        if (record.state === "passed") status.textContent = "请求返回成功";
        if (record.state === "failed") status.textContent = "请求返回失败";
      }
      heading.append(status);
    }
    row.append(heading);
    const meta = [record.event == null ? null : `事件 #${record.event}`, record.project, record.spec,
      record.actor, record.role, record.task, record.ac,
      record.occurred_at && `发生于 ${record.occurred_at}`,
      record.recorded_at && `入账于 ${record.recorded_at}`,
      record.request_id && `请求 ${record.request_id}`, record.result_code].filter(Boolean);
    if (meta.length) row.append(element("p", meta.join(" · "), "meta"));
    if (record.text || record.reason) row.append(element("p", record.text || record.reason));
    if (record.version) row.append(element("code", record.version, "version-id"));
    if (record.refs?.length) row.append(referenceList(record.refs, record.project || state.data.scope.project));
    return row;
  }));
  $("process-empty").hidden = state.process.length > 0;
  $("process-empty").textContent = state.process.length ? "" : "当前范围没有匹配的过程记录。";
  $("more-process").hidden = !state.processAfter;
}

function renderVersions() {
  const rows = new Map([["", "查看当前"]]);
  for (const item of state.versionItems) {
    if (item.at === null || item.at === undefined) continue;
    const label = item.label || `截点 ${item.at}`;
    rows.set(String(item.at), item.current ? `当前截点 · ${label}` : label);
  }
  const selected = String(state.query.at ?? "");
  if (!rows.has(selected)) rows.set(selected, `所选截点 ${selected}`);
  optionList($("version"), [...rows]);
  $("version").value = selected;
  $("more-versions").hidden = !state.versionAfter;
}

function render(data, facts) {
  const scope = data.scope;
  const ac = data.graph.nodes.find(({kind}) => kind === "ac");
  const scopeLabel = [scope.project, scope.spec, scope.ac].join(" / ");
  const branch = ({main: "正常分支", exception: "异常分支"})[ac?.values?.branch];
  $("scope-label").textContent = [scopeLabel, branch].filter(Boolean).join(" · ");
  $("trace-title").textContent = ac?.title || scope.ac;
  const readPoints = [scope.historical ? "历史截点" : "当前读取"];
  if (scope.cut != null) readPoints.push(`工作台截点 ${scope.cut}`);
  if (scope.sample_clip?.cut != null) readPoints.push(`样例截点 ${scope.sample_clip.cut}`);
  $("read-point").textContent = readPoints.join(" · ");
  $("version-selection").textContent = data.versions?.selected?.label || "";
  const exact = scope.at ?? state.query.at;
  $("selected-url").hidden = exact == null || exact === "";
  if (!$("selected-url").hidden) $("selected-url").href = paramsText("/trace", {...state.query, at: exact});
  const gaps = gapList(data.coverage?.gaps);
  $("coverage").replaceChildren(gaps);
  $("coverage").hidden = !gaps.childElementCount;
  renderVersions();
  renderAnswer(data, facts, {$, element, badge: statusBadge, evidence: evidenceButton, gapText});
  $("graph").replaceChildren();
  if ($("graph-panel").open) renderGraph(data.graph);
  renderProcess();
  $("trace-view").hidden = false;
}

async function loadTrace(query, updateURL = true, focusAnswer = false) {
  state.request?.abort();
  state.artifact?.abort();
  if ($("artifact").open) $("artifact").close();
  const generation = ++state.generation;
  if (scopeKeys.some((key) => state.query[key] !== query[key])) {
    for (const id of ["criterion-panel", "decision-panel", "version-panel", "graph-panel", "process-panel"]) $(id).open = false;
  }
  state.query = query;
  state.data = null;
  $("trace-view").hidden = true;
  const scoped = Boolean(query.project && query.spec);
  const overview = scoped && !query.ac;
  const overviewScope = scoped ? {project: query.project, spec: query.spec} : {};
  $("coverage-overview").hidden = !overview;
  $("overview-link").hidden = !scoped || overview;
  const feature = new URLSearchParams(location.hash.slice(1)).get("feature");
  $("overview-link").href = paramsText("/", {...overviewScope, ac: query.ac, feature});
  if (updateURL) {
    const url = paramsText("/trace", query);
    if (url !== location.pathname + location.search) history.pushState(null, "", url);
  }
  if (overview) {
    notice("");
    coverageView.show(overviewScope, focusAnswer);
    return;
  }
  if (!scoped) {
    notice(catalogNotice);
    return;
  }
  coverageView.remember(query);
  const request = new AbortController();
  state.request = request;
  notice("正在读取追溯记录…");
  try {
    const [data, facts] = await Promise.all([read("/api/trace", query, request.signal), factsReady]);
    if (generation !== state.generation) return;
    state.data = data;
    state.versionItems = data.versions?.items || [];
    state.versionAfter = data.versions?.after;
    state.process = data.process || [];
    state.processAfter = data.paging?.after;
    coverageView.observeCut(data.scope);
    render(data, facts);
    notice("");
    if (focusAnswer) $("trace-title").focus({preventScroll: true});
  } catch (error) {
    if (generation === state.generation && !request.signal.aborted) notice(error.message);
  }
}

async function loadMore(kind) {
  const versions = kind === "versions";
  const button = $(versions ? "more-versions" : "more-process");
  const after = versions ? state.versionAfter : state.processAfter;
  if (!after) return;
  const generation = state.generation;
  button.disabled = true;
  try {
    const data = await read("/api/trace", {...state.query, [versions ? "versions_after" : "after"]: after},
      state.request.signal);
    if (generation !== state.generation) return;
    if (versions) {
      state.versionAfter = data.versions?.after;
      state.versionItems.push(...(data.versions?.items || []));
      renderVersions();
    } else {
      state.processAfter = data.paging?.after;
      state.process.push(...(data.process || []));
      renderProcess();
    }
  } catch (error) {
    if (generation === state.generation) notice(error.message);
  } finally {
    button.disabled = false;
  }
}

async function catalog() {
  const generation = ++state.catalogGeneration;
  const {project, spec} = selectedFields(scopeKeys);
  $("specs").replaceChildren();
  $("acs").replaceChildren();
  if (!project) return;
  try {
    const tree = await read(`/api/project/${encodeURIComponent(project)}`);
    if (generation !== state.catalogGeneration) return;
    const specs = new Map(tree.iterations.map((item) => [item.spec, item.label]));
    optionList($("specs"), [...specs]);
    if (!spec) return;
    const acs = new Map();
    for (const node of tree.nodes) {
      if (node.spec !== spec) continue;
      for (const ac of node.acs) acs.set(ac.id, ac.title);
    }
    optionList($("acs"), [...acs]);
  } catch {
    // Direct scoped links still use the trace dispatcher if the legacy catalog is unavailable.
  }
}

function restoreURL() {
  const params = new URLSearchParams(location.search);
  const query = Object.fromEntries(urlKeys.filter((key) => params.has(key)).map((key) => [key, params.get(key)]));
  for (const key of [...scopeKeys, ...filterKeys]) $(key).value = query[key] || "";
  selectCollection(query);
  $("scope-custom").open = !query.project || !query.spec;
  if (query.stage && !$("stage").value) {
    const option = element("option", query.stage);
    option.value = query.stage;
    $("stage").append(option);
    $("stage").value = query.stage;
  }
  if ($("scope-custom").open) catalog();
  loadTrace(query, false);
}

for (const [name, label] of Object.entries(stageLabels)) {
  const option = element("option", label);
  option.value = name;
  $("stage").append(option);
}
$("scope-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const query = selectedFields(scopeKeys);
  selectCollection(query);
  $("scope-custom").open = false;
  $("filter-form").reset();
  loadTrace(query, true, true);
});
$("scope-custom").addEventListener("toggle", () => {
  if ($("scope-custom").open) catalog();
});
$("collection").addEventListener("change", () => {
  const scope = collections.get($("collection").value);
  if (!scope) return;
  const query = {...scope};
  for (const key of scopeKeys) $(key).value = query[key] || "";
  $("scope-custom").open = false;
  $("filter-form").reset();
  loadTrace(query, true, true);
});
$("graph-panel").addEventListener("toggle", () => {
  if ($("graph-panel").open && state.data && !$("graph").childElementCount) renderGraph(state.data.graph);
});
$("process-panel").addEventListener("toggle", renderProcess);
for (const name of ["project", "spec"]) {
  $(name).addEventListener("change", () => {
    if (name === "project") $("spec").value = "";
    $("ac").value = "";
    catalog();
  });
}
$("filter-form").addEventListener("submit", (event) => {
  event.preventDefault();
  loadTrace({...selectedFields([...scopeKeys, ...filterKeys]), at: state.query.at, limit: state.query.limit});
});
$("reset-filters").addEventListener("click", () => {
  $("filter-form").reset();
  loadTrace({...selectedFields(scopeKeys), at: state.query.at, limit: state.query.limit});
});
$("version").addEventListener("change", (event) => {
  loadTrace({...state.query, at: event.target.value || undefined});
});
$("more-process").addEventListener("click", () => loadMore("process"));
$("more-versions").addEventListener("click", () => loadMore("versions"));
$("close-artifact").addEventListener("click", () => $("artifact").close());
$("artifact").addEventListener("close", () => state.artifact?.abort());
window.addEventListener("popstate", restoreURL);
read("/api/projects").then(async ({projects}) => {
  optionList($("projects"), projects.map((project) => [project.id, project.display_name || project.name]));
  const catalogs = await Promise.allSettled(projects.map(project =>
    read("/api/project/" + encodeURIComponent(project.id))));
  const choices = [["", "选择范围"]];
  for (const [index, result] of catalogs.entries()) {
    if (result.status !== "fulfilled") continue;
    const project = projects[index];
    const specs = new Map(result.value.iterations.map(item => [item.spec, item.label]));
    for (const [spec, label] of specs) {
      const identity = JSON.stringify([project.id, spec]);
      collections.set(identity, {project: project.id, spec});
      choices.push([identity, (project.display_name || project.name) + " · " + spec + " · " + label]);
    }
  }
  optionList($("collection"), choices);
  selectCollection(selectedFields(scopeKeys));
  if (!projects.length) catalogNotice = "尚无项目可追溯。请先通过 CLI 或 MCP 登记项目和需求。";
  else if (collections.size) catalogNotice = "请选择项目与迭代，查看功能和验收标准。";
  else if (catalogs.some(result => result.status === "rejected")) catalogNotice = "项目的迭代目录读取失败，可以按项目与 Spec 直接查询。";
  else catalogNotice = "项目已登记，尚无需求迭代。请先通过 CLI 或 MCP 登记需求。";
  if (!state.query.project || !state.query.spec) notice(catalogNotice);
}).catch(() => {
  catalogNotice = "项目目录读取失败，可以按项目与 Spec 直接查询。";
  if (!state.query.project || !state.query.spec) notice(catalogNotice);
});
restoreURL();
