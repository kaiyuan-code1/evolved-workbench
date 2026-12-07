"use strict";

const activityKinds = new Set(["started", "interacted"]);
const timedOut = Symbol("watch deadline");
const oversized = Symbol("native turn exceeds the API response limit");
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const identifier = (value) => typeof value === "string" && value.length > 0;

function targets(reply) {
  if (!Array.isArray(reply?.bindings)) throw new TypeError("targets reply must contain bindings");
  const byKey = new Map(), conflicts = new Set();
  for (const row of reply.bindings) {
    if (!row || !["key", "parent", "parent_turn", "path"].every((key) => identifier(row[key]))) continue;
    const parts = [row.item, row.child, row.turn];
    const sparse = parts.every((part) => part === null);
    if (!sparse && !parts.every(identifier)) continue;
    const binding = {key: row.key, parent: row.parent, parentTurn: row.parent_turn, path: row.path,
      item: row.item, child: row.child, turn: row.turn, sparse, verified: !sparse && row.verified === 1,
      proven: !sparse && row.proven === true && row.verified === 1};
    const earlier = byKey.get(row.key);
    if (earlier && JSON.stringify(earlier) !== JSON.stringify(binding)) conflicts.add(row.key);
    byKey.set(row.key, binding);
  }
  return [...byKey.values()].filter(({key}) => !conflicts.has(key));
}

function unwrap(result) {
  if (!result || result.isError) return null;
  if (result.structuredContent) return result.structuredContent;
  if (result.thread && Array.isArray(result.turns)) return result;
  if (result.content?.length !== 1 || result.content[0].type !== "text") return null;
  return JSON.parse(result.content[0].text);
}

async function readLocal(readThread, threadId, limit = 4) {
  try {
    const reply = await readThread({
      hostId: "local", threadId, turnLimit: limit, includeOutputs: false, maxOutputCharsPerItem: 1,
    });
    if (reply?.isError && reply.content?.some((item) =>
      item.type === "text" && /exceeds the read size limit/i.test(item.text))) {
      return limit > 1 ? readLocal(readThread, threadId, 1) : oversized;
    }
    const result = unwrap(reply);
    if (result?.thread?.hostId !== "local" || result.thread.id !== threadId || !Array.isArray(result.turns)) return null;
    return result.turns.filter((turn) => identifier(turn?.id) && identifier(turn.status)).slice(0, 4);
  } catch {
    return null;
  }
}

async function readBatch(ids, read, concurrency, results) {
  const pending = [...new Set(ids)].filter((id) => !results.has(id));
  let index = 0;
  await Promise.all(Array.from({length: Math.min(concurrency, pending.length)}, async () => {
    while (index < pending.length) {
      const id = pending[index++];
      results.set(id, await read(id));
    }
  }));
}

function cleanTurn(turn, paths) {
  const activities = [];
  for (const item of paths && Array.isArray(turn.items) ? turn.items : []) {
    if (item?.type !== "subAgentActivity" || !paths.has(item.agentPath) || !activityKinds.has(item.kind)
        || !identifier(item.id) || !identifier(item.agentThreadId)) continue;
    activities.push({id: item.id, kind: item.kind, child: item.agentThreadId, path: item.agentPath});
  }
  return {
    id: turn.id, status: turn.status,
    startedAt: Number.isFinite(turn.startedAt) ? turn.startedAt : null,
    completedAt: Number.isFinite(turn.completedAt) ? turn.completedAt : null,
    activities,
  };
}

function want(selections, thread, turn, path) {
  if (!selections.has(thread)) selections.set(thread, {all: false, turns: new Map()});
  const entry = selections.get(thread);
  if (turn === null) entry.all = true;
  else {
    if (!entry.turns.has(turn)) entry.turns.set(turn, new Set());
    if (path !== undefined) entry.turns.get(turn).add(path);
  }
}

function resolveChild(binding, turns) {
  if (!turns) return null;
  const matches = turns.filter(({id}) => id === binding.parentTurn);
  if (!matches.length && binding.verified && binding.child !== binding.parent) return binding.child;
  if (matches.length !== 1) return null;
  const {activities} = cleanTurn(matches[0], new Set([binding.path]));
  const candidates = binding.sparse ? activities : activities.filter(({id}) => id === binding.item);
  const children = new Set(candidates.map(({child}) => child));
  if (children.size !== 1 || children.has(binding.parent)) return null;
  if (!binding.sparse && !children.has(binding.child)) return null;
  return children.values().next().value;
}

async function sample(bindings, read, concurrency, readParents) {
  const selections = new Map(), results = new Map(), children = new Set();
  const laneCounts = new Map();
  for (const binding of bindings) {
    const lane = JSON.stringify([binding.parent, binding.parentTurn, binding.path]);
    laneCounts.set(lane, (laneCounts.get(lane) || 0) + 1);
    if (!binding.proven) want(selections, binding.parent, binding.parentTurn, binding.path);
  }
  await readBatch([...selections.keys()], read, concurrency, results);
  const largeParents = [...results].filter(([, value]) => value === oversized).map(([id]) => id);
  if (largeParents.length) {
    const receipts = readParents ? await readParents(largeParents) : {};
    for (const id of largeParents) {
      const local = Array.isArray(receipts?.[id]) ? receipts[id] : [];
      // Reuse the same field allowlist and parent/child edge checks as the live host.
      results.set(id, local.map((turn) => ({...turn, items: turn.activities.map((edge) => ({
        type: "subAgentActivity", id: edge.id, kind: edge.kind, agentPath: edge.path, agentThreadId: edge.child,
      }))})));
    }
  }
  for (const binding of bindings) {
    const lane = JSON.stringify([binding.parent, binding.parentTurn, binding.path]);
    if (binding.sparse && laneCounts.get(lane) !== 1) continue;
    const child = binding.proven && binding.child !== binding.parent ? binding.child : resolveChild(binding, results.get(binding.parent));
    if (!child) {
      if (!binding.sparse) want(selections, binding.child, binding.turn);
      continue;
    }
    children.add(child);
    want(selections, child, binding.turn);
  }
  await readBatch([...children], async (id) => {
    const selection = selections.get(id);
    if (selection.all || selection.turns.size !== 1 || !bindings.some((binding) => binding.proven && binding.child === id)) return read(id);
    const latest = await read(id, 1);
    if (!latest || latest === oversized || latest.some((row) => selection.turns.has(row.id))) return latest;
    return read(id);
  }, concurrency, results);
  return Object.fromEntries([...selections].map(([thread, {all, turns}]) => [
    thread, (Array.isArray(results.get(thread)) ? results.get(thread) : []).filter(({id}) => all || turns.has(id))
      .map((row) => cleanTurn(row, turns.get(row.id))),
  ]));
}

async function watchDesktop({readThread, exchange, readParents, sleep = wait, now = Date.now, shouldStop = () => false,
  once = false, intervalMs = 6000, timeoutMs = null, concurrency = 4} = {}) {
  if (typeof readThread !== "function" || typeof exchange !== "function" || typeof sleep !== "function"
      || typeof now !== "function" || typeof shouldStop !== "function") throw new TypeError("watchDesktop requires trusted adapters");
  if (!Number.isSafeInteger(intervalMs) || intervalMs < 1 || (timeoutMs !== null
      && (!Number.isSafeInteger(timeoutMs) || timeoutMs < 1 || timeoutMs > 2147483647)) || !Number.isSafeInteger(concurrency)
      || concurrency < 1 || concurrency > 8) throw new RangeError("invalid watcher interval, timeout or concurrency");
  const deadline = timeoutMs === null ? Infinity : now() + timeoutMs;
  let samples = 0, nextTargets;
  const result = (reason) => ({reason, samples});

  async function bounded(operation) {
    if (deadline === Infinity) return operation();
    const remaining = deadline - now();
    if (remaining <= 0) return timedOut;
    let timer;
    try {
      return await Promise.race([
        Promise.resolve().then(operation),
        new Promise((resolve) => { timer = setTimeout(() => resolve(timedOut), remaining); }),
      ]);
    } finally {
      clearTimeout(timer);
    }
  }

  while (true) {
    const started = now();
    const stop = await bounded(shouldStop);
    if (stop === timedOut) return result("timeout");
    if (stop) return result("stopped");
    const reply = nextTargets || await bounded(() => exchange("targets"));
    if (reply === timedOut) return result("timeout");
    const bindings = targets(reply);
    const observedFrom = new Map();
    const read = (id, limit) => {
      observedFrom.set(id, now());
      return bounded(() => readLocal(readThread, id, limit)).then((value) => value === timedOut ? null : value);
    };
    const threads = await bounded(() => sample(bindings, read, concurrency,
      readParents && ((ids) => {
        const start = now();
        for (const id of ids) observedFrom.set(id, start);
        return readParents(ids, reply.version);
      })));
    if (threads === timedOut) return result("timeout");
    const beforeWrite = await bounded(shouldStop);
    if (beforeWrite === timedOut) return result("timeout");
    if (beforeWrite) return result("stopped");
    const at = now();
    for (const [id, firstRead] of observedFrom) {
      if (at - firstRead >= 45000) threads[id] = [];
    }
    const packet = {at, threads, observed_at_by_thread: Object.fromEntries(observedFrom), with_targets: !once};
    if (identifier(reply.version)) packet.version = reply.version;
    const receipt = await bounded(() => exchange("sample", packet));
    if (receipt === timedOut) return result("timeout");
    samples++;
    nextTargets = receipt?.next;
    if (once) return result("once");
    if (receipt?.done === true && receipt.reason !== "version_changed") return result("complete");
    const pause = Math.min(intervalMs - (now() - started), deadline - now());
    if (pause > 0 && await bounded(() => sleep(pause)) === timedOut) return result("timeout");
  }
}

function workbenchObserver({tools, program, store, project, spec}) {
  if (![program, store, project, spec].every(identifier) || typeof tools?.mcp__codex_app__read_thread !== "function")
    throw new TypeError("本机采集器需要明确的程序、账本、项目、Spec 与获授权的宿主读取入口");
  const literal = (value) => "'" + value.replaceAll("'", "''") + "'";
  // Windows PowerShell may encode its pipeline as ASCII. Transmit one quoted ASCII JSON value.
  const wire = (value) => JSON.stringify(value).replace(/[^\x20-\x7e]/g,
    (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
  async function exchange(operation, value) {
    if (!["enroll", "sample", "targets", "parents"].includes(operation)) throw new TypeError("未知观察操作");
    const command = (value ? literal(wire(value)) + " | " : "")
      + "python -B -X utf8 -m standalone_workbench.desktop_activity " + operation
      + " --store " + literal(store) + " --project " + literal(project) + " --spec " + literal(spec);
    let run = await tools.exec_command({cmd: command, workdir: program, max_output_tokens: 12000});
    let output = run.output;
    while (run.session_id && run.exit_code == null) {
      run = await tools.write_stdin({session_id: run.session_id, chars: "", yield_time_ms: 1000, max_output_tokens: 12000});
      output += run.output;
    }
    if (run.exit_code !== 0) throw new Error(output.trim().slice(-500) || "工作台未能确认本次采集");
    return JSON.parse(output);
  }
  const readThread = (args) => tools.mcp__codex_app__read_thread(args);
  const readParents = (parents, version) => exchange("parents", {parents, version});
  const watch = (options = {}) => watchDesktop({...options, readThread, exchange, readParents});
  async function prepare(plan) {
    const ticket = await exchange("enroll", {...plan, dispatch: plan.dispatch || "auto"});
    await watch({once: true});
    const registered = await exchange("targets");
    const row = registered.bindings.find((binding) => binding.key === ticket.key);
    if (!row?.armed || row.path !== ticket.path) throw new Error("宿主尚未确认此任务的派发基线");
    return {key: ticket.key, path: ticket.path, task_name: ticket.path.split("/").pop()};
  }
  return {prepare, watch};
}

module.exports = {watchDesktop, workbenchObserver};
