const interval = 2000;
const timeout = 6000;
const summaryInterval = 6000;
const summaryTimeout = 9000;
const traceTimeout = 40000;
const traceRecheck = 15000;
const traceRetry = 8000;
const traceLifetime = 45000;
const traceConcurrency = 2;
const lightValues = new Set(["red", "silver", "gold", "dim"]);
const unavailable = () => { throw new Error("活动投影不完整"); };
const staticLights = {
  passed: ["gold", "同版独立验收已通过"],
  failed: ["red", "同版实测未通过"],
  assertion_failed: ["red", "同版实测断言失败"],
  blocked: ["red", "同版推进受阻"],
  environment_blocked: ["red", "同版实测受环境阻塞"],
};

function timestamp(value) {
  if (typeof value === "number") return value < 1e12 ? value * 1000 : value;
  return typeof value === "string" ? Date.parse(value) : NaN;
}

function sourceInfo(source, rows) {
  let state = ["unbound", "healthy", "unavailable"].includes(source?.state) ? source.state : "unavailable";
  const observedAt = timestamp(source?.observed_at);
  const freshUntil = timestamp(source?.fresh_until);
  const advertised = new Set([...rows.values()].flatMap((row) => row.agents.map(({id}) => id)));
  const activeIds = new Set();
  const now = Date.now();
  let nextExpiry = Infinity;
  if (state !== "unbound") for (const id of advertised) {
    const deadline = source?.agent_fresh_until ? timestamp(source.agent_fresh_until[id]) : freshUntil;
    if (deadline > now) {
      activeIds.add(id);
      nextExpiry = Math.min(nextExpiry, deadline);
    }
  }
  const expired = state !== "unbound" && activeIds.size < advertised.size;
  if (expired) state = "unavailable";
  return {state, observedAt, expired, activeIds, nextExpiry};
}

function currentRows(run, phase) {
  if (phase !== "ready") return run.staticRows;
  return new Map([...run.rows].map(([id, row]) => {
    const agents = row.agents.filter((agent) => run.source.activeIds.has(agent.id));
    const detail = row.light === "silver" && !agents.length
      ? {light: "dim", label: "宿主活动待确认", reason: row.reason, agents}
      : {...row, agents};
    return [id, detail];
  }));
}

function samePeople(previous, current) {
  return previous?.size === current.size && [...current].every((id) => previous.has(id));
}

function decode(reply, scope, ids, since, lastCut) {
  const answer = reply?.scope;
  if (answer?.project !== scope.project || answer?.spec !== scope.spec || answer?.version !== scope.version)
    throw new Error("活动来源与当前需求版本不同");
  if (answer.event !== scope.event || !Number.isSafeInteger(answer.cut) || answer.cut < lastCut)
    throw new Error("活动截点与当前需求不同");
  if (typeof reply.cursor !== "string" || !reply.cursor || typeof reply.changed !== "boolean") unavailable();
  if (!reply.changed) {
    if (!since || reply.cursor !== since) unavailable();
    return null;
  }
  if (!Array.isArray(reply.acs) || reply.acs.length !== ids.size) unavailable();
  const rows = new Map();
  for (const row of reply.acs) {
    if (!ids.has(row?.id) || rows.has(row.id) || !lightValues.has(row.light)
        || typeof row.label !== "string" || !row.label || !Array.isArray(row.agents)) unavailable();
    const agents = new Map();
    for (const agent of row.agents) {
      if (!agent || !["id", "name", "role", "task", "action"].every((key) => typeof agent[key] === "string")
          || !agent.id) unavailable();
      if (!agents.has(agent.id)) agents.set(agent.id, agent);
    }
    rows.set(row.id, {
      light: row.light,
      label: row.label,
      reason: typeof row.reason === "string" ? row.reason : "",
      agents: [...agents.values()],
    });
  }
  return rows;
}

async function readStaticTrace(scope, cut, ac, signal) {
  const query = new URLSearchParams({project: scope.project, spec: scope.spec, ac, limit: "1"});
  try {
    const response = await fetch("/api/trace?" + query, {signal, cache: "no-store"});
    if (!response.ok) return null;
    const trace = await response.json();
    const selected = trace.versions?.selected?.requirements;
    if (trace.scope?.project !== scope.project || trace.scope.spec !== scope.spec || trace.scope.ac !== ac
        || trace.scope.cut !== cut || trace.scope.historical !== false
        || selected?.project !== scope.project || selected.spec !== scope.spec
        || selected.event !== scope.event || selected.version !== scope.version || signal.aborted) return null;
    return trace.graph?.state;
  } catch {
    return null;
  }
}

export function createActivityFeed(onUpdate) {
  let current;

  function clearStatic(run) {
    run.summaryRequest?.abort();
    run.summaryRequest = null;
    run.nextSummaryAt = 0;
    for (const check of run.exact.values()) check.controller?.abort();
    run.exact.clear();
    run.staticCut = null;
    run.summaryRows = new Map();
    run.summaryAt = null;
    run.staticRows = new Map();
    run.staticAt = null;
  }

  function cancel(run) {
    if (!run) return;
    clearTimeout(run.timer);
    clearTimeout(run.expiry);
    run.controller?.abort();
    run.controller = null;
    clearStatic(run);
  }

  function publish(run, phase, reason = "", force = false) {
    if (!force && run.phase === phase && run.reason === reason && phase !== "ready") return;
    run.phase = phase;
    run.reason = reason;
    onUpdate({phase, reason, lastAt: run.lastAt, rows: run.rows,
      visibleRows: currentRows(run, phase), source: run.source, staticAt: run.staticAt});
  }

  function stale(run, reason) {
    run.cursor = null;
    clearTimeout(run.expiry);
    publish(run, "stale", reason);
    if (!document.hidden && navigator.onLine) {
      updateStaticRows(run);
      queueExact(run);
      void checkSummary(run);
    }
  }

  function staticRow(run, id, state) {
    if (!Object.hasOwn(staticLights, state)) return null;
    const [light, label] = staticLights[state];
    // A coverage or trace summary alone cannot resolve a later activity failure.
    if (light === "gold" && run.rows.get(id)?.light === "red") return null;
    return {light, label, reason: "", agents: []};
  }

  function updateStaticRows(run) {
    if (current !== run || run.phase !== "stale") return;
    const now = Date.now();
    const next = new Map(run.summaryRows);
    let checkedAt = run.summaryAt;
    for (const [id, check] of run.exact) {
      if (check.row && now < check.checkedAt + traceLifetime) {
        next.set(id, check.row);
        checkedAt = Math.max(checkedAt || 0, check.checkedAt);
      }
    }
    const changed = next.size !== run.staticRows.size
      || [...next].some(([id, row]) => run.staticRows.get(id)?.label !== row.label);
    run.staticRows = next;
    run.staticAt = checkedAt;
    if (changed) publish(run, "stale", run.reason, true);
  }

  function queueExact(run) {
    if (current !== run || run.phase !== "stale" || run.staticCut === null
        || document.hidden || !navigator.onLine) return;
    let busy = [...run.exact.values()].filter((check) => check.controller).length;
    for (const [id, check] of run.exact) {
      if (busy >= traceConcurrency) break;
      if (check.controller || check.nextAt > Date.now()) continue;
      busy++;
      void checkExact(run, id, check);
    }
  }

  async function checkExact(run, id, check) {
    const request = new AbortController();
    check.controller = request;
    const deadline = setTimeout(() => request.abort(), traceTimeout);
    const cut = run.staticCut;
    let state;
    try {
      state = await readStaticTrace(run.scope, cut, id, request.signal);
    } finally {
      clearTimeout(deadline);
    }
    if (current !== run || run.phase !== "stale" || run.staticCut !== cut
        || run.exact.get(id) !== check || check.controller !== request) return;
    check.controller = null;
    check.row = staticRow(run, id, state);
    check.checkedAt = Date.now();
    check.nextAt = check.checkedAt + (check.row ? traceRecheck : traceRetry);
    updateStaticRows(run);
    queueExact(run);
  }

  async function checkSummary(run) {
    if (current !== run || run.phase !== "stale" || run.summaryRequest || run.nextSummaryAt > Date.now()) return;
    const request = new AbortController();
    run.summaryRequest = request;
    run.nextSummaryAt = Date.now() + summaryInterval;
    const deadline = setTimeout(() => request.abort(), summaryTimeout);
    const owns = () => current === run && run.phase === "stale" && run.summaryRequest === request;
    try {
      const query = new URLSearchParams({project: run.scope.project, spec: run.scope.spec});
      const response = await fetch("/api/coverage?" + query, {signal: request.signal, cache: "no-store"});
      if (!response.ok) throw new Error("验收摘要暂不可读");
      const reply = await response.json();
      if (reply.scope?.project !== run.scope.project || reply.scope?.spec !== run.scope.spec
          || reply.requirements?.version !== run.scope.version || reply.requirements.event !== run.scope.event
          || !Number.isSafeInteger(reply.scope.cut) || reply.scope.cut < run.lastCut
          || request.signal.aborted) throw new Error("验收摘要范围不同");
      if (!Array.isArray(reply.acs) || reply.acs.length !== run.ids.size) unavailable();
      const seen = new Set(), needsTrace = new Set(), next = new Map();
      for (const row of reply.acs) {
        if (!run.ids.has(row?.id) || seen.has(row.id)) unavailable();
        seen.add(row.id);
        if (row.state === null) needsTrace.add(row.id);
        else {
          const result = staticRow(run, row.id, row.state);
          if (result) next.set(row.id, result);
        }
      }
      if (!owns()) return;
      for (const [id, check] of run.exact) {
        if (run.staticCut !== reply.scope.cut || !needsTrace.has(id)) {
          check.controller?.abort();
          run.exact.delete(id);
        }
      }
      run.staticCut = reply.scope.cut;
      run.lastCut = reply.scope.cut;
      run.summaryRows = next;
      run.summaryAt = Date.now();
      // Each null criterion is monitored independently from the summary and its peers.
      for (const id of needsTrace) {
        if (!run.exact.has(id)) run.exact.set(id, {controller: null, row: null, checkedAt: null, nextAt: 0});
      }
      updateStaticRows(run);
      queueExact(run);
    } catch {
      if (owns()) {
        run.summaryRows = new Map();
        run.summaryAt = null;
        updateStaticRows(run);
      }
    } finally {
      clearTimeout(deadline);
      if (run.summaryRequest === request) run.summaryRequest = null;
    }
  }

  function setSource(run, source) {
    clearTimeout(run.expiry);
    run.source = source;
    if (!Number.isFinite(source.nextExpiry)) return;
    run.expiry = setTimeout(() => {
      if (current !== run || run.phase !== "ready") return;
      setSource(run, sourceInfo(run.rawSource, run.rows));
      run.cursor = null;
      publish(run, "ready");
    }, Math.min(2147483647, Math.max(0, source.nextExpiry - Date.now())));
  }

  async function poll(run) {
    if (current !== run || run.controller || document.hidden) return;
    if (!navigator.onLine) {
      stale(run, "本机连接中断");
      return;
    }
    const controller = new AbortController();
    run.controller = controller;
    const since = run.cursor;
    const query = new URLSearchParams({project: run.scope.project, spec: run.scope.spec});
    if (since) query.set("since", since);
    const deadline = setTimeout(() => controller.abort(), timeout);
    const ownsRequest = () => current === run && run.controller === controller;
    try {
      const response = await fetch("/api/activity?" + query, {signal: controller.signal, cache: "no-store"});
      if (!response.ok) throw new Error("本机活动暂不可读");
      const reply = await response.json();
      if (!ownsRequest()) return;
      if (controller.signal.aborted) throw new Error("读取本机活动超时");
      const rows = decode(reply, run.scope, run.ids, since, run.lastCut);
      const rawSource = reply.source ?? run.rawSource;
      const source = sourceInfo(rawSource, rows || run.rows);
      if (source.activeIds.size && Number.isFinite(source.observedAt) && source.observedAt < run.maxObservedAt)
        throw new Error("宿主活动观察早于已核对记录");
      run.lastAt = Date.now();
      run.cursor = reply.cursor;
      run.lastCut = reply.scope.cut;
      if (Number.isFinite(source.observedAt)) run.maxObservedAt = Math.max(run.maxObservedAt, source.observedAt);
      const previousSource = run.source;
      setSource(run, source);
      run.rawSource = rawSource;
      if (run.phase === "stale") clearStatic(run);
      if (rows) {
        run.rows = rows;
        publish(run, "ready");
      } else if (source.state !== previousSource?.state || source.expired !== previousSource?.expired
          || !samePeople(previousSource?.activeIds, source.activeIds)) {
        publish(run, "ready");
      }
    } catch (error) {
      if (ownsRequest()) {
        const message = error instanceof TypeError || error instanceof SyntaxError ? "本机活动暂不可读" : error.message;
        stale(run, controller.signal.aborted ? "读取本机活动超时" : message);
      }
    } finally {
      clearTimeout(deadline);
      if (ownsRequest()) {
        run.controller = null;
        run.timer = setTimeout(() => poll(run), interval);
      }
    }
  }

  function setScope(data) {
    const scope = data && {...data.scope, event: data.requirements.event, version: data.requirements.version};
    const key = scope ? JSON.stringify([scope.project, scope.spec, scope.event, scope.version]) : null;
    if (key === (current?.key ?? null)) return;
    cancel(current);
    current = null;
    if (!key) {
      onUpdate(null);
      return;
    }
    current = {key, scope, ids: new Set(data.acs.map(({id}) => id)), rows: new Map(), staticRows: new Map(),
      summaryRows: new Map(), staticCut: null, exact: new Map(), nextSummaryAt: 0,
      lastAt: null, cursor: null, source: null, lastCut: scope.cut, maxObservedAt: 0};
    publish(current, "loading");
    void poll(current);
  }

  window.addEventListener("offline", () => {
    if (!current) return;
    cancel(current);
    publish(current, "stale", "本机连接中断", true);
    current.cursor = null;
  });
  window.addEventListener("online", () => { if (current) void poll(current); });
  document.addEventListener("visibilitychange", () => {
    if (!current) return;
    if (document.hidden) {
      cancel(current);
      if (current.lastAt) {
        publish(current, "stale", "返回页面后重新核对", true);
        current.cursor = null;
      }
    } else {
      void poll(current);
    }
  });
  return {setScope};
}

export function activePeople(rows) {
  const people = new Map();
  for (const [ac, row] of rows) {
    for (const agent of row.agents) {
      if (!people.has(agent.id)) people.set(agent.id, {agent, work: []});
      people.get(agent.id).work.push({ac, task: agent.task, action: agent.action});
    }
  }
  return people;
}
