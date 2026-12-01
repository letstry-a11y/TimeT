const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(path.join(__dirname, "../src/lib/changeMonitor.ts"), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: {
  target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS,
} });

function harness() {
  const window = new EventTarget();
  const document = new EventTarget();
  const navigator = { onLine: true };
  document.hidden = false;
  let seq = 0;
  const timers = new Map();
  window.setTimeout = (run, ms) => { const id = ++seq; timers.set(id, { run, ms }); return id; };
  window.clearTimeout = id => { timers.delete(id); };
  const context = { exports: {}, window, document, navigator, AbortController };
  vm.runInNewContext(outputText, context);
  const requests = [];
  const monitor = new context.exports.AccountMonitor(signal => new Promise((resolve, reject) => {
    requests.push({ signal, resolve, reject });
  }));
  const tick = () => {
    assert.equal(timers.size, 1);
    const [id, timer] = [...timers][0];
    timers.delete(id);
    timer.run();
    return timer.ms;
  };
  const fire = (target, name) => target.dispatchEvent(new Event(name));
  return { window, document, navigator, monitor, requests, tick, timers, fire };
}

const flush = () => new Promise(resolve => setImmediate(resolve));
const snap = (time, knowledge = 0, generation = "generation-one") =>
  ({ generation, versions: { time, goals: 0, knowledge, conversation: 0, reviews: 0 } });

test("one foreground probe, per-topic invalidation, restart, and no requests on hidden tabs", async () => {
  const h = harness();
  let time = 0, knowledge = 0;
  const a = { topics: ["time"], changed: () => { time++; } };
  const b = { topics: ["knowledge"], changed: () => { knowledge++; } };
  h.monitor.add(a);
  h.monitor.add(b);
  assert.equal(h.requests.length, 1);
  h.requests[0].resolve(snap(0)); await flush();
  assert.deepEqual([time, knowledge], [0, 0]);

  assert.equal(h.tick(), 15000);
  h.fire(h.window, "focus");
  assert.equal(h.requests.length, 2);
  h.requests[1].resolve(snap(0)); await flush();
  assert.deepEqual([time, knowledge], [0, 0]);

  h.fire(h.window, "focus");
  h.requests[2].resolve(snap(1)); await flush();
  assert.deepEqual([time, knowledge], [1, 0]);
  h.tick();
  h.document.hidden = true;
  h.fire(h.document, "visibilitychange");
  h.requests[3].resolve(snap(1, 1)); await flush();
  assert.equal(h.timers.size, 0);
  assert.equal(knowledge, 0);
  h.document.hidden = false;
  h.fire(h.document, "visibilitychange");
  h.requests[4].resolve(snap(1, 1)); await flush();
  assert.equal(knowledge, 1);

  h.fire(h.window, "focus");
  h.requests[5].resolve(snap(0, 0, "generation-two")); await flush();
  assert.deepEqual([time, knowledge], [2, 2]);
  assert.equal(h.monitor.remove(a), false);
  assert.equal(h.monitor.remove(b), true);
  assert.equal(h.timers.size, 0);
});

test("offline recovery, bounded backoff, and no notification from a previous login", async () => {
  const h = harness();
  let calls = 0;
  const a = { topics: ["time"], changed: () => { calls++; } };
  h.monitor.add(a);
  h.requests[0].resolve(snap(0)); await flush();
  h.tick();
  h.requests[1].reject(Error("temporarily offline")); await flush();
  assert.equal(h.tick(), 30000);
  h.requests[2].reject(Error("temporarily offline")); await flush();
  assert.equal(h.tick(), 60000);
  h.navigator.onLine = false;
  h.fire(h.window, "offline");
  h.requests[3].reject(Error("offline")); await flush();
  assert.equal(h.timers.size, 0);
  h.navigator.onLine = true;
  h.fire(h.window, "online");
  h.requests[4].resolve(snap(5)); await flush();
  assert.equal(calls, 1);
  h.tick();
  assert.equal(h.monitor.remove(a), true);
  assert.equal(h.requests[5].signal.aborted, true);
  h.requests[5].resolve(snap(8)); await flush();
  assert.equal(calls, 1);
  assert.equal(h.timers.size, 0);
});
