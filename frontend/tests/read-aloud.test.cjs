const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(path.join(__dirname, "../src/components/journal/ReadAloud.tsx"), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: {
  target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX,
} });
const local = (lang, preferred = false) => ({ lang, localService: true, default: preferred });

function harness(voices = [local("en-US"), local("zh-CN")]) {
  const window = new EventTarget(), document = new EventTarget();
  const accounts = new Set(), spoken = [], timers = new Map();
  let row, timer = 0, cancels = 0;
  window.speechSynthesis = { getVoices: () => voices, speak: u => spoken.push(u), cancel: () => { cancels++; } };
  window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
  window.setTimeout = fn => { timers.set(++timer, fn); return timer; };
  window.clearTimeout = id => timers.delete(id);
  const modules = {
    "lucide-react": { Volume2: "Volume", Square: "Stop" },
    react: {
      useState(initial) {
        const target = row, n = target.values.length;
        target.values.push(typeof initial === "function" ? initial() : initial);
        return [target.values[n], value => { target.values[n] = value; }];
      },
      useEffect(fn) { row.cleanup = fn(); },
    },
    "react/jsx-runtime": require("react/jsx-runtime"),
    "@/store/auth": { useAuthStore: { subscribe(fn) { accounts.add(fn); return () => accounts.delete(fn); } } },
  };
  const context = { window, document, exports: {}, require: id => modules[id] };
  vm.runInNewContext(outputText, context);
  function button(text, zh = true) {
    row = { values: [] };
    const mounted = row;
    const element = context.exports.ReadAloud({ text, zh, kind: "reply" });
    return { click: element.props.children[0].props.onClick, state: () => mounted.values[1], unmount: mounted.cleanup };
  }
  return { window, document, spoken, timers, accounts, button, cancels: () => cancels, stop: context.exports.stopReadAloud };
}

test("speaks only after a tap, replaces or stops the current item, and ignores stale speech events", () => {
  const h = harness(), a = h.button("一段心得"), b = h.button("An English answer.");
  assert.equal(h.spoken.length, 0);
  assert.equal(h.accounts.size, 0);
  a.click();
  const staleEnd = h.spoken[0].onend;
  assert.equal(h.spoken[0].lang, "zh-CN");
  b.click();
  staleEnd();
  assert.equal(a.state(), "idle");
  assert.equal(b.state(), "reading");
  assert.equal(h.spoken[1].lang, "en-US");
  a.unmount();
  assert.equal(b.state(), "reading");
  b.click();
  assert.equal(h.cancels(), 2);
  assert.equal(b.state(), "idle");
  assert.equal(h.accounts.size, 0);
  assert.equal(h.timers.size, 0);
});

test("background, navigation, unmount and session changes stop playback without resuming it", () => {
  for (const event of ["visibilitychange", "pagehide", "unmount", "close", "account", "session"]) {
    const h = harness(), a = h.button("A private note.");
    a.click();
    const prev = { sessionRevision: 1, user: { id: "a" } };
    for (const fn of h.accounts) fn({ ...prev, accessToken: "refreshed" }, prev);
    assert.equal(a.state(), "reading");
    if (event === "visibilitychange") {
      h.document.hidden = true; h.document.dispatchEvent(new Event(event));
      h.document.hidden = false; h.document.dispatchEvent(new Event(event));
    } else if (event === "pagehide") h.window.dispatchEvent(new Event(event));
    else if (event === "unmount") a.unmount();
    else if (event === "close") h.stop();
    else for (const fn of h.accounts) fn(event === "account" ? { ...prev, user: { id: "b" } } : { ...prev, sessionRevision: 2 }, prev);
    assert.equal(a.state(), "idle", event);
    assert.equal(h.cancels(), 1, event);
    assert.equal(h.accounts.size, 0, event);
    assert.equal(h.spoken.length, 1, event);
  }
});

test("requires a local voice in the detected language and reports unavailable or silent engines", () => {
  const voices = [{ lang: "zh-CN", localService: false, default: true }, local("en-GB")];
  const h = harness(voices), a = h.button("今天的复盘", false);
  a.click(); assert.equal(a.state(), "missing-zh"); assert.equal(h.spoken.length, 0);
  voices.push(local("zh-CN"));
  a.click(); assert.equal(h.spoken[0].voice, voices[2]);
  const [timeout] = h.timers.values();
  timeout(); assert.equal(a.state(), "failed"); assert.equal(h.accounts.size, 0);
  a.click(); h.spoken[1].onerror(); assert.equal(a.state(), "failed");
  delete h.window.speechSynthesis;
  a.click(); assert.equal(a.state(), "unsupported");
});

test("reads a long note in order without dropping Unicode characters, then returns to idle", () => {
  const h = harness(), text = "读书时记下的内容 📚。".repeat(5000), a = h.button(text);
  a.click();
  for (const utterance of h.spoken) {
    assert.ok(utterance.text.length < 400);
    utterance.onstart(); utterance.onend();
  }
  assert.equal(h.spoken.map(u => u.text).join(""), text);
  assert.equal(h.cancels(), 0);
  assert.equal(a.state(), "idle");
  assert.equal(h.timers.size, 0);
});
