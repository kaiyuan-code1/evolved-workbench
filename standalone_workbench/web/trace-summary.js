const bindingKeys = ["requirements", "design", "candidate", "case", "source", "test"];
const referenceKeys = ["project", "spec", "event", "version"];
const unverifiedHeadlines = {
  not_run: "此截点尚无实测结果",
  stale: "现有实测已过期",
  failed: "此版本实测未通过",
  assertion_failed: "此版本有断言失败",
  unknown: "此版本结果仍待确认",
  related_unknown: "关联操作仍待确认",
  blocked: "此版本推进受阻",
  environment_blocked: "实测受环境阻塞",
  pending: "此版本等待对账",
  not_ready: "当前版本尚未具备实测条件",
  not_applicable: "此截点不适用实测",
};

export function matchedFact(data, facts) {
  const {project, spec, ac} = data.scope;
  const fact = facts?.[[project, spec, ac].join("/")];
  const selected = data.versions?.selected;
  if (!selected || !fact || data.graph.state !== "passed") return null;
  const matches = bindingKeys.every((key) => {
    const bound = fact.binding[key];
    const actual = selected[key];
    if (bound == null) return actual == null;
    return actual && referenceKeys.every((field) => bound[field] === actual[field]);
  });
  return matches ? fact : null;
}

function namedDetail(element, label, text) {
  const row = element("div", null, "decision-row");
  row.append(element("h3", label), element("p", text));
  return row;
}

function renderCriterion(ac, scope, element, evidence, panel, content) {
  content.replaceChildren();
  panel.hidden = !ac;
  if (!ac) return;
  const {given, when, then} = ac.values || {};
  for (const [label, text] of [["前提", given], ["执行", when], ["通过条件", then || ac.text]]) {
    if (text) content.append(namedDetail(element, label, text));
  }
  const requirement = ac.refs?.[0];
  const link = requirement && evidence(requirement, scope.project, "查看需求原件");
  if (link) content.append(link);
}

function implementationLocations(graph, element) {
  const list = element("ul", null, "implementation-locations");
  for (const task of graph.nodes.filter(({kind}) => kind === "task" || kind === "implementation")) {
    const locations = task.values?.locations;
    if (!Array.isArray(locations) || !locations.length) continue;
    const row = element("li");
    row.append(element("strong", task.title));
    const files = element("ul");
    for (const {path, locator} of locations) {
      const file = element("li");
      file.append(element("code", path));
      if (locator) file.append(element("span", ` · ${locator}`, "subtle"));
      files.append(file);
    }
    row.append(files);
    list.append(row);
  }
  return list;
}

function renderActivity(panel, activity, element) {
  panel.replaceChildren();
  panel.hidden = !activity;
  if (!activity) return;
  panel.append(element("h2", activity.title), element("p", activity.note, "subtle"));
  const rows = element("ol", null, activity.rows ? "timeline" : "sequence");
  if (activity.rows) {
    const end = Math.max(...activity.rows.map(([, , finish]) => finish));
    for (const [label, start, finish, note] of activity.rows) {
      const row = element("li");
      const track = element("div", null, "track");
      const bar = element("span", null, "track-bar");
      track.setAttribute("aria-hidden", "true");
      bar.style.inlineSize = `${(finish - start) * 100 / end}%`;
      bar.style.marginInlineStart = `${start * 100 / end}%`;
      track.append(bar);
      row.append(element("strong", label), track,
        element("span", `${start}–${finish} 秒 · ${note}`, "subtle track-text"));
      rows.append(row);
    }
  } else {
    for (const [label, text] of activity.steps) {
      const row = element("li");
      row.append(element("strong", label), element("p", text));
      rows.append(row);
    }
  }
  panel.append(rows);
}

export function renderAnswer(data, facts, ui) {
  const {$, element, badge, evidence, gapText} = ui;
  const {graph, scope} = data;
  const node = (kind) => graph.nodes.find((item) => item.kind === kind);
  const ac = node("ac");
  const test = node("test");
  const delivery = node("delivery");
  const design = node("decision") || node("design");
  const implementation = node("implementation") || node("candidate");
  const fact = matchedFact(data, facts);
  const answer = $("answer");
  const status = element("div", null, "answer-state");
  if (graph.state) status.append(badge(graph.state));
  if (scope.historical) status.append(element("span", "历史截点", "badge"));
  const headline = fact?.headline || (graph.state === "passed"
    ? "此版本的验收记录已通过"
    : graph.state === "not_run" && !scope.historical ? "当前版本尚无实测结果"
    : unverifiedHeadlines[graph.state] || "查看此截点的验收状态");
  const observation = fact?.observation || (graph.state === "passed"
    ? "这个版本可回读实测原件，尚未整理中文实测摘要。"
    : "以下依据均来自所选截点。");
  answer.replaceChildren(status, element("h2", headline), element("p", observation, "answer-observation"));
  const gap = fact?.activity?.gap ||
    (data.coverage?.gaps || []).find((item) => item.state === "unknown" || item.code === "unknown");
  if (gap) answer.append(element("p", typeof gap === "string" ? gap : gapText(gap), "answer-gap"));
  if (!fact && graph.state !== "passed" && ac?.text) {
    answer.append(element("p", "验收判据", "answer-criterion-label"), element("p", ac.text, "answer-criterion"));
  }
  const actions = element("div", null, "answer-actions");
  const testSource = test?.refs?.find((ref) => ref.path?.endsWith("/stdout.bin"));
  const testLink = testSource && evidence(testSource, test.project, "查看独立实测原件");
  if (testLink) actions.append(testLink);
  if (delivery?.state === "passed") actions.append(element("span", "交付回执已登记", "subtle"));
  if (actions.childElementCount) answer.append(actions);
  renderActivity($("activity"), fact?.activity, element);
  renderCriterion(ac, scope, element, evidence, $("criterion-panel"), $("criterion-content"));
  const decisionContent = $("decision-content");
  decisionContent.replaceChildren();
  const reasoning = fact?.rationale || design?.rationale;
  const approach = fact?.implementation || implementation?.rationale;
  if (reasoning) decisionContent.append(namedDetail(element, "设计取舍", reasoning));
  if (approach) decisionContent.append(namedDetail(element, "实现方式", approach));
  const locations = implementationLocations(graph, element);
  if (locations.childElementCount) decisionContent.append(element("h3", "实现位置", "locations-title"), locations);
  const designRef = design?.refs?.[0];
  const designLink = designRef && evidence(designRef, design.project, "查看设计原件");
  if (designLink) decisionContent.append(designLink);
  $("decision-panel").hidden = !decisionContent.childElementCount;
}
