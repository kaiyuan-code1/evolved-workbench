import assert from "node:assert/strict";
import {setImmediate} from "node:timers/promises";
import test from "node:test";
import {createActivityFeed} from "../standalone_workbench/web/coverage-activity.js";

const scope = {project: "root", spec: "SPEC-050", cut: 173};
const requirements = {event: 5, version: "current"};
const cover = (cut = scope.cut, event = requirements.event) => ({
  scope: {...scope, cut},
  requirements: {...requirements, event},
  acs: [
    {id: "summary", state: "passed"},
    {id: "AC-050-06", state: null},
    {id: "AC-050-17", state: null},
  ],
});
const traced = (ac, cut = scope.cut, event = requirements.event) => ({
  scope: {...scope, ac, cut, historical: false},
  versions: {selected: {requirements: {...scope, ...requirements, event}}},
  graph: {state: "passed"},
});
const ok = (body) => ({ok: true, json: async () => body});
const unavailable = {ok: false};
const deferred = () => {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return {promise, resolve};
};

function browser(t, fetch) {
  t.mock.timers.enable({apis: ["setTimeout", "Date"], now: 1700000000000});
  const globals = {
    window: new EventTarget(),
    document: Object.assign(new EventTarget(), {hidden: false}),
    navigator: {onLine: true},
    fetch,
  };
  const originals = Object.fromEntries(Object.keys(globals).map((key) => [key, Object.getOwnPropertyDescriptor(globalThis, key)]));
  for (const [key, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, key, {value, writable: true, configurable: true});
  }
  t.after(() => {
    for (const [key, original] of Object.entries(originals)) {
      if (original) Object.defineProperty(globalThis, key, original);
      else delete globalThis[key];
    }
  });
  let latest;
  const feed = createActivityFeed((state) => { latest = state; });
  t.after(() => feed.setScope(null));
  return {
    feed,
    lights: () => Object.fromEntries([...latest.visibleRows].map(([id, row]) => [id, row.light])),
    async tick(ms) {
      t.mock.timers.tick(ms);
      await setImmediate();
    },
  };
}

test("one failed exact AC leaves an independently verified peer gold without refetching it on short retries", async (t) => {
  const slow = deferred();
  const calls = [];
  let passedSignal;
  const {feed, lights, tick} = browser(t, (address, {signal}) => {
    const url = new URL(address, "http://127.0.0.1");
    if (url.pathname === "/api/activity") return unavailable;
    if (url.pathname === "/api/coverage") return ok(cover());
    assert.equal(url.pathname, "/api/trace");
    const ac = url.searchParams.get("ac");
    calls.push(ac);
    if (ac === "AC-050-06") return unavailable;
    passedSignal = signal;
    return slow.promise;
  });
  feed.setScope(cover());
  await setImmediate();
  assert.deepEqual(lights(), {summary: "gold"});
  assert.deepEqual(calls, ["AC-050-06", "AC-050-17"]);
  await tick(16000);
  assert.equal(passedSignal.aborted, false);
  slow.resolve(ok(traced("AC-050-17")));
  await setImmediate();
  assert.deepEqual(lights(), {summary: "gold", "AC-050-17": "gold"});
  await tick(6000);
  assert.deepEqual(lights(), {summary: "gold", "AC-050-17": "gold"});
  assert.equal(calls.filter((ac) => ac === "AC-050-17").length, 1);
  assert.ok(calls.filter((ac) => ac === "AC-050-06").length > 1);
});

test("an advanced coverage cut cancels the old exact requests and rejects late replies", async (t) => {
  let cut = scope.cut;
  const requests = [];
  const {feed, lights, tick} = browser(t, (address, {signal}) => {
    const url = new URL(address, "http://127.0.0.1");
    if (url.pathname === "/api/activity") return unavailable;
    if (url.pathname === "/api/coverage") return ok(cover(cut));
    const receiver = deferred();
    requests.push({ac: url.searchParams.get("ac"), cut, signal, ...receiver});
    return receiver.promise;
  });
  feed.setScope(cover());
  await setImmediate();
  const old = requests.find(({ac}) => ac === "AC-050-17");
  cut++;
  await tick(7000);
  assert.ok(old.signal.aborted);
  old.resolve(ok(traced(old.ac, old.cut)));
  await setImmediate();
  assert.deepEqual(lights(), {summary: "gold"});
  const current = requests.find((row) => row.ac === "AC-050-17" && row.cut === cut);
  current.resolve(ok(traced(current.ac, cut)));
  await setImmediate();
  assert.deepEqual(lights(), {summary: "gold", "AC-050-17": "gold"});
});
