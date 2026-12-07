"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {watchDesktop} = require("../standalone_workbench/desktop-watch.cjs");

const edge = (id, child, path = "/root/worker", kind = "started") =>
  ({type: "subAgentActivity", id, kind, agentThreadId: child, agentPath: path, output: "private result"});
const turn = (id, status, items = []) => ({id, status, startedAt: 1234, completedAt: null, items, prompt: "private prompt"});
const native = (id, turns, hostId = "local") => ({structuredContent: {thread: {id, hostId, title: "private title"}, turns}});
const exact = (overrides = {}) => ({
  key: "key", parent: "parent", parent_turn: "parent-turn", path: "/root/worker",
  item: "item", child: "child", turn: "child-turn", ...overrides,
});
const sparse = (overrides = {}) => exact({item: null, child: null, turn: null, ...overrides});

test("reads only locally authorized threads, shares reads, and emits only fields on the allowlist", async () => {
  const packets = [], calls = [];
  let clock = 1700000000000;
  const result = await watchDesktop({
    once: true, now: () => clock,
    exchange: (op, packet) => {
      if (op === "targets") return {version: "version-a", bindings: [exact(), exact(), exact({
        key: "second", path: "/root/worker-two", item: "item-2", child: "child", turn: "other-child-turn",
      })]};
      packets.push(packet);
      return {accepted: 2};
    },
    readThread: (args) => {
      calls.push(args);
      clock += 300;
      if (args.threadId === "parent") return native("parent", [turn("parent-turn", "inProgress", [
        edge("item", "child"), edge("interaction", "child", "/root/worker", "interacted"),
        edge("item-2", "child", "/root/worker-two"),
        edge("out-of-rule", "unrelated", "/root/other"),
        edge("queued", "waiting", "/root/worker", "queued"),
        {type: "commandExecution", output: "private command"},
      ]), turn("old", "completed", [edge("unrelated-old", "unrelated")])]);
      const value = native("child", [turn("other-child-turn", "inProgress"), turn("child-turn", "inProgress",
        [edge("child-edge", "grandchild")]), turn("unused-child-turn", "completed")]);
      return {content: [{type: "text", text: JSON.stringify(value.structuredContent)}]};
    },
  });
  assert.deepEqual(result, {reason: "once", samples: 1});
  assert.deepEqual(calls.map(({threadId}) => threadId), ["parent", "child"]);
  assert.ok(calls.every(({hostId, turnLimit, includeOutputs, maxOutputCharsPerItem}) =>
    hostId === "local" && turnLimit === 4 && includeOutputs === false && maxOutputCharsPerItem === 1));
  assert.equal(packets[0].at, 1700000000600);
  assert.equal(packets[0].version, "version-a");
  assert.deepEqual(packets[0].threads.parent, [{
    id: "parent-turn", status: "inProgress", startedAt: 1234, completedAt: null,
    activities: [{id: "item", kind: "started", child: "child", path: "/root/worker"},
      {id: "interaction", kind: "interacted", child: "child", path: "/root/worker"},
      {id: "item-2", kind: "started", child: "child", path: "/root/worker-two"}],
  }]);
  assert.deepEqual(packets[0].threads.child.map(({id, activities}) => [id, activities]),
    [["other-child-turn", []], ["child-turn", []]]);
  assert.doesNotMatch(JSON.stringify(packets), /private|unrelated|unused-child-turn|grandchild/);
});

test("a sparse baseline may read early turns without treating them as a completed dispatch", async () => {
  let clock = 7000;
  const packets = [], sleeps = [];
  const result = await watchDesktop({
    now: () => clock, sleep: (ms) => { sleeps.push(ms); clock += ms; },
    exchange: (op, packet) => {
      if (op === "targets") return {version: "version-a", bindings: [packets.length
        ? exact({item: "new-item", turn: "new-turn"}) : sparse()]};
      packets.push(packet);
      return {accepted: 1, done: packets.length === 2};
    },
    readThread: ({threadId}) => {
      if (threadId === "parent") return native("parent", [turn("parent-turn", "inProgress",
        [edge("old-item", "child"), ...(packets.length ? [edge("new-item", "child")] : [])])]);
      return native("child", packets.length
        ? [turn("new-turn", "cancelled"), turn("old-turn", "completed")] : [turn("old-turn", "completed")]);
    },
  });
  assert.deepEqual(result, {reason: "complete", samples: 2});
  assert.deepEqual(sleeps, [6000]);
  assert.deepEqual(packets.map(({at, threads}) => [at, threads.child.map(({id}) => id)]),
    [[7000, ["old-turn"]], [13000, ["new-turn"]]]);
});

test("a terminal turn outside the first observation window is sampled again until the backend confirms", async () => {
  let clock = 1700000000000;
  const receipts = [], packets = [];
  const ended = 1700000003;
  const result = await watchDesktop({
    now: () => clock, sleep: (ms) => { clock += ms; },
    exchange: (op, packet) => {
      if (op === "targets") return {version: "version-a", bindings: [exact({verified: 1})]};
      packets.push(packet);
      const observed = packet.threads.child[0];
      assert.equal(observed.status, "completed");
      const accepted = observed.completedAt <= packet.at / 1000 + 2 ? 1 : 0;
      const receipt = {accepted, done: accepted === 1};
      receipts.push(receipt);
      return receipt;
    },
    readThread: ({threadId}) => threadId === "parent"
      ? native("parent", [turn("parent-turn", "inProgress", [edge("item", "child")])])
      : native("child", [{...turn("child-turn", "completed"), startedAt: ended - 4, completedAt: ended}]),
  });
  assert.deepEqual(packets.map(({at}) => at), [1700000000000, 1700000006000]);
  assert.deepEqual(receipts, [{accepted: 0, done: false}, {accepted: 1, done: true}]);
  assert.deepEqual(result, {reason: "complete", samples: 2});
});

test("empty work and repeated wrong-source reads end only on an explicit stop when the backend has not confirmed", async () => {
  let clock = 1700000000000;
  const packets = [];
  const result = await watchDesktop({
    now: () => clock, sleep: (ms) => { clock += ms; }, shouldStop: () => packets.length === 3,
    exchange: (op, packet) => {
      if (op === "targets") return {version: "version-a", bindings: packets.length ? [exact({verified: 1})] : []};
      packets.push(packet);
      return {accepted: 0, done: false};
    },
    readThread: ({threadId}) => native(threadId, [turn("parent-turn", "completed", [edge("item", "child")])], "remote"),
  });
  assert.deepEqual(packets.map(({threads}) => threads), [{}, {parent: [], child: []}, {parent: [], child: []}]);
  assert.deepEqual(result, {reason: "stopped", samples: 3});
});

test("ambiguous dispatch emits only the allowed parent edge records and probes no children", async () => {
  const calls = [], packets = [];
  await watchDesktop({
    once: true,
    exchange: (op, packet) => op === "targets" ? {bindings: [sparse()]} : packets.push(packet),
    readThread: ({threadId}) => {
      calls.push(threadId);
      return native("parent", [turn("parent-turn", "inProgress", [edge("first", "child-1"), edge("second", "child-2")])]);
    },
  });
  assert.deepEqual(calls, ["parent"]);
  assert.deepEqual(Object.keys(packets[0].threads), ["parent"]);
  assert.equal(packets[0].threads.parent[0].activities.length, 2);
});

test("a verified exact binding may outlive parent pagination only after a successful local read", async () => {
  for (const [proof, parent, permitted] of [
    [1, native("parent", [turn("later-turn", "completed")]), true],
    [0, native("parent", [turn("later-turn", "completed")]), false],
    [1, native("parent", [turn("later-turn", "completed")], "remote"), false],
    [1, native("somebody-else", [turn("later-turn", "completed")]), false],
    [1, native("parent", [turn("parent-turn", "completed", [edge("different-item", "child")])]), false],
  ]) {
    const calls = [], packets = [];
    await watchDesktop({
      once: true,
      exchange: (op, packet) => op === "targets" ? {bindings: [exact({verified: proof})]} : packets.push(packet),
      readThread: ({threadId}) => {
        calls.push(threadId);
        return threadId === "parent" ? parent : native("child", [turn("child-turn", "inProgress")]);
      },
    });
    assert.deepEqual(calls, permitted ? ["parent", "child"] : ["parent"]);
    assert.equal(packets[0].threads.child.length, permitted ? 1 : 0);
  }
});

test("the concurrency limit spans a deduplicated parent and child batch", async () => {
  const plan = Array.from({length: 6}, (_, i) => exact({
    key: String(i), parent: "parent-" + i, child: "child-" + i,
  }));
  let active = 0, max = 0;
  await watchDesktop({
    once: true, concurrency: 2,
    exchange: (op) => op === "targets" ? {bindings: plan} : null,
    readThread: async ({threadId}) => {
      max = Math.max(max, ++active);
      await new Promise((resolve) => setTimeout(resolve, 4));
      active--;
      const id = threadId.split("-")[1];
      return native(threadId, threadId.startsWith("parent")
        ? [turn("parent-turn", "inProgress", [edge("item", "child-" + id)])] : [turn("child-turn", "inProgress")]);
    },
  });
  assert.equal(max, 2);
});

test("an oversized parent can use scoped native receipts; live child evidence is still required", async () => {
  let published, lookups = 0;
  await watchDesktop({
    once: true,
    exchange: (op, packet) => op === "targets" ? {bindings: [sparse()], version: "version-a"} : (published = packet),
    readThread: ({threadId}) => threadId === "parent"
      ? {isError: true, content: [{type: "text", text: "Thread history exceeds the read size limit."}]}
      : native("child", [turn("child-turn", "inProgress")]),
    readParents: (parents, version) => {
      assert.deepEqual(parents, ["parent"]);
      assert.equal(version, "version-a");
      lookups++;
      return {parent: [{id: "parent-turn", status: "unknown",
        activities: [{kind: "started", id: "item", child: "child", path: "/root/worker"}]}]};
    },
  });
  assert.equal(lookups, 1);
  assert.deepEqual(published.threads.parent[0].activities, [{id: "item", kind: "started", child: "child", path: "/root/worker"}]);
  assert.equal(published.threads.child[0].status, "inProgress");
});

test("bounded hangs stop without a sample, and access errors publish empty threads", async () => {
  const hung = await watchDesktop({
    timeoutMs: 35, readThread: () => new Promise(() => {}),
    exchange: (op) => {
      assert.equal(op, "targets");
      return {bindings: [exact()]};
    },
  });
  assert.deepEqual(hung, {reason: "timeout", samples: 0});
  const packets = [];
  const denied = await watchDesktop({
    readThread: () => { throw new Error("permission denied and private diagnostic"); },
    exchange: (op, packet) => op === "targets" ? {bindings: [exact()]} : packets.push(packet),
    once: true,
  });
  assert.deepEqual(denied, {reason: "once", samples: 1});
  assert.deepEqual(packets[0].threads, {parent: [], child: []});
});

test("a stop before publish keeps the sample out of exchange", async () => {
  let calls = 0;
  const stopped = await watchDesktop({
    shouldStop: () => ++calls === 2,
    readThread: () => native("parent", []),
    exchange: (op) => {
      assert.equal(op, "targets");
      return {bindings: [sparse()]};
    },
  });
  assert.deepEqual(stopped, {reason: "stopped", samples: 0});
});

test("a proven current receipt polls its exact child, reuses targets and drops a stalled witness", async () => {
  let clock = 1700000000000, targetReads = 0;
  const selected = {version: "v", bindings: [exact({verified: 1, proven: true})]};
  const packets = [], hostCalls = [];
  const result = await watchDesktop({
    now: () => clock, sleep: (ms) => { clock += ms; },
    exchange: (op, packet) => {
      if (op === "targets") { targetReads++; return selected; }
      packets.push(packet);
      return {done: packets.length === 2, next: selected};
    },
    readThread: (args) => {
      hostCalls.push([args.threadId, args.turnLimit]);
      if (!packets.length) clock += 46000;
      return native("child", [turn("child-turn", "inProgress")]);
    },
  });
  assert.deepEqual(result, {reason: "complete", samples: 2});
  assert.equal(targetReads, 1);
  assert.deepEqual(hostCalls, [["child", 1], ["child", 1]]);
  assert.deepEqual(packets[0].threads.child, []);
  assert.equal(packets[1].threads.child[0].id, "child-turn");
});
