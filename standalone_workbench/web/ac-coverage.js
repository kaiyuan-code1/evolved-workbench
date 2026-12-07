const statusLabels = {
  passed: "已通过", not_run: "无实测", not_ready: "前置未满足",
  pending: "待对账", stale: "实测已过期", environment_blocked: "环境阻塞",
  assertion_failed: "断言失败", failed: "未通过", unknown: "状态未知",
  unreadable: "暂时无法核对", not_applicable: "不适用",
};

function identity({project, spec, revision}) {
  return JSON.stringify([project, spec, revision]);
}

function rollup(ids, acs, rows = null) {
  const counts = {normal: 0, exception: 0, passed: 0, running: 0, untested: 0, attention: 0, checking: 0};
  for (const id of ids) {
    const ac = acs.get(id);
    counts[ac.branch === "exception" ? "exception" : "normal"]++;
    if (rows) {
      const light = rows.get(id)?.light;
      if (light === "gold") counts.passed++;
      else if (light === "silver") counts.running++;
      else if (light === "red") counts.attention++;
      else counts.checking++;
    } else if (ac.state === null) counts.checking++;
    else if (ac.state === "passed") counts.passed++;
    else if (["not_run", "not_ready"].includes(ac.state)) counts.untested++;
    else if (ac.state !== "not_applicable") counts.attention++;
  }
  return counts;
}

function extraCounts({untested, attention, checking, running}, live) {
  return [
    running && `${running} 条执行中`,
    untested && `${untested} 条无实测`,
    attention && `${attention} 条${live ? "失败或阻塞" : "需关注"}`,
    checking && `${checking} 条${live ? "待核对" : "核对中"}`,
  ].filter(Boolean);
}

function isAttention(ac) {
  return ac.state !== null && !["passed", "not_applicable"].includes(ac.state);
}

export function createCoverageView({
  $, read, element, href, onSelect, onCatalog, onReview = () => {}, onFilter = () => {},
}) {
  let active = null;
  const selected = new Map();
  const search = $("coverage-search");
  const filter = $("coverage-filter");
  const tree = $("coverage-tree");
  const controls = $("coverage-controls");
  const status = $("coverage-status");

  function isLive() {
    return Boolean(active?.rows);
  }

  function statusFor(ac, labels = statusLabels) {
    if (isLive()) return active.rows.get(ac.id)?.label || "待核对";
    return active?.data?.planningLabel || (ac.state === null ? "核对中" : labels[ac.state] || "状态未知");
  }

  function needsAttention(ac) {
    if (isLive()) return !["gold", "silver"].includes(active.rows.get(ac.id)?.light);
    return !active.data.planningLabel && isAttention(ac);
  }

  function renderSummaries() {
    const {acs, groups, data} = active;
    const live = isLive();
    const counts = rollup(acs.keys(), acs, active.rows);
    const empty = groups.filter(({ids}) => !ids.size).length;
    const planning = !live && data.planningLabel;
    $("coverage-counts").textContent = [
      `${groups.filter((group) => !group.parent).length} 个功能块`, `${acs.size} 条 AC`,
      `${counts.normal} 正常 / ${counts.exception} 异常`, ...(planning ? [] : [`${counts.passed}/${acs.size} 实测通过`]),
      ...(empty ? [`${empty} 个功能无验收标准`] : []),
      ...(planning ? [] : extraCounts(counts, live)),
    ].join(" · ");
    const reviewGroups = [];
    for (const group of groups) {
      const unit = rollup(group.ids, acs, active.rows);
      const normalOnly = unit.normal > 0 && unit.exception === 0;
      group.normalOnly = normalOnly;
      reviewGroups.push({id: group.id, title: group.title, total: group.ids.size, normalOnly,
        untested: planning ? 0 : unit.untested, attention: planning ? 0 : unit.attention,
        pending: live ? unit.checking : 0, live,
        onlyDirectAC: group.ids.size === 1 ? group.leaves[0]?.ac.id : null});
      group.scenarios.textContent = group.ids.size
        ? `${unit.normal} 正常 · ${unit.exception} 异常` : "无验收标准";
      group.scenarios.dataset.tone = !group.ids.size ? "attention" : "neutral";
      group.status.textContent = group.ids.size
        ? planning || [`${unit.passed}/${group.ids.size} 通过`, ...extraCounts(unit, live)].join(" · ") : "";
      group.status.hidden = !group.ids.size;
      group.status.dataset.tone = !planning && (unit.attention || unit.untested || (live && unit.checking)) ? "attention" : "neutral";
      group.note.textContent = normalOnly ? "仅列正常" : "";
      group.note.hidden = !group.note.textContent;
      for (const leaf of group.leaves) {
        const passed = live ? active.rows.get(leaf.ac.id)?.light === "gold" : leaf.ac.state === "passed";
        leaf.status.textContent = statusFor(leaf.ac);
        leaf.status.dataset.tone = passed ? "passed" : needsAttention(leaf.ac) ? "attention" : "neutral";
      }
    }
    return reviewGroups;
  }

  function refresh() {
    if (!active?.data) return;
    const reviewGroups = renderSummaries();
    applyFilter();
    onReview(active.data, reviewGroups);
  }

  function setActivity(data, snapshot) {
    if (!data || active?.data !== data) return;
    if ([...(snapshot?.rows.values() || [])].some(({light, agents}) => light !== "dim" || agents.length)
        || [...(snapshot?.visibleRows.values() || [])].some(({light}) => light !== "dim")) {
      active.activityObserved = true;
    }
    const rows = snapshot && (!data.planningLabel || active.activityObserved) ? snapshot.visibleRows : null;
    if (active.rows === rows) return;
    active.rows = rows;
    const groups = renderSummaries();
    applyFilter({openMatches: false, notify: filter.value === "test-attention"});
    return groups;
  }

  function applyFilter({openMatches = true, notify = true} = {}) {
    if (!active?.data) return;
    const {groups, acs} = active;
    const query = search.value.trim().toLocaleLowerCase();
    const mode = filter.value;
    const filtering = Boolean(query || mode !== "all");
    const branchFilter = mode === "no-ac" || mode === "normal-only";
    const matchingFeatures = new Set();
    const matchingACs = new Set();
    const visibleFeatures = new Set();
    const visibleLinks = new Map();
    let shownBranches = 0;

    function visit(group, matchedAncestor, includedAncestor) {
      const titleMatch = matchedAncestor || !query || group.search.includes(query);
      const ownMatch = (mode === "no-ac" && !group.ids.size) || (mode === "normal-only" && group.normalOnly);
      const included = includedAncestor || ownMatch;
      const childVisible = group.children.map((child) => visit(child, titleMatch, included)).some(Boolean);
      let leafVisible = false;
      for (const leaf of group.leaves) {
        const visible = (titleMatch || leaf.search.includes(query))
          && (!branchFilter || included)
          && (mode !== "test-attention" || needsAttention(leaf.ac));
        leaf.container.hidden = !visible;
        if (visible) {
          matchingACs.add(leaf.ac.id);
          if (!visibleLinks.has(group.id)) visibleLinks.set(group.id, new Set());
          visibleLinks.get(group.id).add(leaf.ac.id);
          leafVisible = true;
        }
      }
      const visible = childVisible || leafVisible || (titleMatch && mode === "all") || (titleMatch && included && branchFilter);
      group.container.hidden = !visible;
      if (visible) visibleFeatures.add(group.id);
      if (visible && (branchFilter ? ownMatch : !group.parent)) matchingFeatures.add(group.id);
      if (!group.parent && visible) shownBranches++;
      if (openMatches && filtering && visible) group.details.open = true;
      return visible;
    }

    if (filtering && !active.expansion) {
      active.expansion = new Set(groups.filter(({details}) => details.open).map(({id}) => id));
    }
    for (const group of groups.filter((item) => !item.parent)) visit(group, false, false);
    if (!filtering && active.expansion) {
      for (const group of groups) group.details.open = active.expansion.has(group.id);
      active.expansion = null;
    }
    const counts = rollup(acs.keys(), acs);
    const matching = !filtering ? "" : !shownBranches ? "当前没有匹配项"
      : `${matchingFeatures.size} 个${branchFilter ? "匹配功能" : "功能分支"} · ${matchingACs.size} 条匹配 AC`;
    const checking = !isLive() && counts.checking ? `正在核对 ${counts.checking} 条跨样例实测` : "";
    status.textContent = [matching, checking].filter(Boolean).join(" · ");
    $("coverage-review-note").hidden = mode !== "normal-only";
    if (notify) onFilter(active.data, {filtering, visibleFeatures, visibleLinks, acCount: matchingACs.size});
  }

  function selectPath() {
    if (!active?.data) return;
    const selection = selected.get(identity(active.data.scope));
    const owner = active.groups.find(({id, leaves}) => id === selection?.featureId && (!selection.ac || leaves.some(({ac}) => ac.id === selection.ac)))
      || active.groups.find(({leaves}) => leaves.some(({ac}) => ac.id === selection?.ac));
    const groups = new Map(active.groups.map((group) => [group.id, group]));
    const ancestors = new Set();
    for (let group = owner; group; group = groups.get(group.parent)) ancestors.add(group.id);
    for (const group of active.groups) {
      group.details.dataset.selected = String(ancestors.has(group.id));
      if (ancestors.has(group.id)) {
        group.details.open = true;
        active.expansion?.add(group.id);
      }
      for (const leaf of group.leaves) {
        if (group === owner && selection?.ac === leaf.ac.id) leaf.link.setAttribute("aria-current", "true");
        else leaf.link.removeAttribute("aria-current");
      }
    }
  }

  function addLeaf(children, ac, scope, featureId) {
    const container = element("li", null, "coverage-leaf");
    const link = element("a", null, "coverage-ac-link");
    link.href = href({...scope, ac: ac.id}, featureId);
    link.append(element("span", ac.id, "coverage-ac-id"), element("span", ac.title));
    link.addEventListener("click", (event) => {
      if (event.button || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      event.preventDefault();
      selected.set(identity(scope), {ac: ac.id, featureId});
      selectPath();
      onSelect({...scope, ac: ac.id}, featureId);
    });
    const branch = element("span", ac.branch === "exception" ? "异常" : "正常", "coverage-branch");
    const status = element("span", null, "coverage-ac-state");
    container.append(link, branch, status);
    children.append(container);
    return {container, link, ac, status, search: `${ac.id} ${ac.title}`.toLocaleLowerCase()};
  }

  function build(data) {
    const {project, spec} = data.scope;
    const scope = {project, spec, revision: data.scope.revision};
    const acs = new Map(data.acs.map((row) => [row.id, row]));
    const features = new Map(data.features.map((row) => [row.id, {...row, children: [], direct: []}]));
    for (const feature of features.values()) features.get(feature.parent)?.children.push(feature);
    for (const ac of acs.values()) {
      for (const id of new Set(ac.features)) features.get(id)?.direct.push(ac);
    }
    const groups = [];
    function addGroup(parent, feature) {
      const container = element("li", null, "coverage-feature");
      const details = element("details");
      const summary = element("summary", null, "coverage-feature-row");
      const title = element("span", feature.title, "coverage-feature-title");
      const scenarios = element("span", null, "coverage-scenarios");
      const note = element("span", null, "coverage-branch-note");
      const status = element("span", null, "coverage-feature-state");
      summary.append(title, scenarios, note, status);
      const children = element("ul", null, "coverage-children");
      details.append(summary, children);
      container.append(details);
      parent.append(container);
      const group = {id: feature.id, title: feature.title, parent: feature.parent, container, details, scenarios, status, note, summary,
        search: `${feature.id} ${feature.title}`.toLocaleLowerCase()};
      groups.push(group);
      group.leaves = feature.direct.map((ac) => addLeaf(children, ac, scope, feature.id));
      group.children = feature.children.map((child) => addGroup(children, child));
      group.ids = new Set([...feature.direct.map(({id}) => id), ...group.children.flatMap(({ids}) => [...ids])]);
      if (!group.ids.size && !group.children.length) children.append(element("li", "该功能尚未关联验收标准。", "coverage-empty"));
      return group;
    }
    const roots = [...features.values()].filter(({parent}) => !features.has(parent));
    tree.replaceChildren();
    for (const feature of roots) addGroup(tree, feature);
    Object.assign(active, {data, groups, acs, expansion: null, rows: null, activityObserved: false});
    $("coverage-scope").textContent = `需求覆盖 · ${spec}`;
    $("coverage-title").textContent = data.requirements.title;
    controls.hidden = false;
    onCatalog(scope, data.acs);
    selectPath();
    refresh();
  }

  async function show(scope, focus = false) {
    const key = identity(scope);
    if (active?.key === key && active.data && !active.dirty) {
      selectPath();
      refresh();
      if (focus) $("coverage-title").focus();
      return;
    }
    active?.controller.abort();
    const controller = new AbortController();
    const run = {key, controller};
    active = run;
    search.value = "";
    filter.value = "all";
    $("coverage-scope").textContent = scope.spec;
    $("coverage-title").textContent = "需求覆盖总览";
    $("coverage-counts").textContent = "";
    status.textContent = "正在读取需求结构…";
    controls.hidden = true;
    $("coverage-review-note").hidden = true;
    tree.replaceChildren();
    if (focus) $("coverage-title").focus();
    try {
      const data = await read("/api/coverage", scope, controller.signal);
      if (active !== run || controller.signal.aborted) return;
      build(data);
      const pending = data.acs.filter((ac) => ac.state === null);
      for (const ac of pending) resolveSample(run, data, ac);
    } catch (error) {
      if (active === run && !controller.signal.aborted) {
        status.textContent = `需求结构读取失败。 ${error.message}`;
      }
    }
  }

  async function resolveSample(run, data, ac) {
    try {
      const {project, spec, cut} = data.scope;
      const reply = await read("/api/trace", {project, spec, ac: ac.id, limit: 1}, run.controller.signal);
      if (active !== run || run.controller.signal.aborted) return;
      const scope = reply.scope;
      const same = scope.project === project && scope.spec === spec && scope.ac === ac.id && scope.cut === cut
        && reply.versions?.selected?.requirements?.version === data.requirements.version;
      ac.state = same ? reply.graph.state : "unreadable";
    } catch {
      if (active !== run || run.controller.signal.aborted) return;
      ac.state = "unreadable";
    }
    refresh();
  }

  search.addEventListener("input", applyFilter);
  filter.addEventListener("change", applyFilter);
  $("expand-coverage").addEventListener("click", () => {
    if (!active?.groups) return;
    const visible = active.groups.filter(({container}) => !container.hidden);
    const open = visible.some(({details}) => !details.open);
    for (const group of visible) group.details.open = open;
    $("expand-coverage").textContent = open ? "收起全部" : "展开全部";
  });

  function remember(scope, featureId) {
    const key = identity(scope);
    if (featureId || selected.get(key)?.ac !== scope.ac) selected.set(key, {ac: scope.ac, featureId});
  }

  function observeCut(scope) {
    if (!scope.historical && active?.key === identity(scope) && active.data?.scope.cut !== scope.cut) {
      active.dirty = true;
    }
  }

  function clearFilters() {
    search.value = "";
    filter.value = "all";
    applyFilter();
  }

  function revealFeature(id, {focus = true, clear = true} = {}) {
    if (!active?.groups) return;
    const group = active.groups.find((candidate) => candidate.id === id);
    if (!group) return;
    if (clear) clearFilters();
    selected.set(active.key, {featureId: id});
    selectPath();
    for (let current = group; current; current = active.groups.find((candidate) => candidate.id === current.parent)) {
      current.details.open = true;
    }
    if (focus) group.summary.focus();
  }

  function revealAC(ac, featureId, {clear = true} = {}) {
    if (!active?.data) return;
    if (clear) clearFilters();
    remember({...active.data.scope, ac}, featureId);
    selectPath();
  }

  function forgetSelection() {
    if (active?.key) selected.delete(active.key);
    selectPath();
  }
  function clearSelection() {
    forgetSelection();
    clearFilters();
  }

  return {show, remember, observeCut, revealFeature, revealAC, clearSelection, forgetSelection, resetFilters: clearFilters,
    setActivity, statusFor, isLive};
}
