// Run after npm run build: node tests/review-deliverables.browser.cjs
// Chrome receives the exported app and synthetic API responses over a debugging pipe.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const out = path.resolve(process.env.FRONTEND_OUT || path.join(__dirname, "../out"));
const origin = "https://review-fixture.invalid";
const screenshotDir = process.env.QA_SCREENSHOTS;
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
let revision = 0;

function review(kind, anchor, saved = false) {
  const startYear = kind === "five_year" ? 2021 : Number(anchor.slice(0, 4));
  const ranges = {
    week: ["2025-05-26", "2025-06-01"], month: ["2025-06-01", "2025-06-30"],
    quarter: ["2025-04-01", "2025-06-30"], year: [`${startYear}-01-01`, `${startYear}-12-31`],
    five_year: ["2021-01-01", "2025-12-31"],
  };
  const [start, end] = ranges[kind];
  const annualCounts = {2022: 0, 2023: 1, 2024: 5, 2025: 73};
  const count = kind === "five_year" ? 313 : kind === "year" ? annualCounts[startYear] : 12;
  const prefix = saved ? "Saved" : kind === "five_year" && revision ? "Updated" : "Delivery";
  const days = (Date.parse(end) - Date.parse(start)) / 86400000;
  return {
    kind, start, end, as_of: end, previous_start: "2016-01-01", previous_end: "2020-12-31",
    partial: false, minutes: 900, previous_minutes: 400, overlap_minutes: 0, days: 5, entries: 15,
    goal_minutes: 900, life_minutes: 0, plans: {pending: 0, completed: 5, skipped: 0},
    trend: [{date: start, minutes: 900}], distribution: [], goals: [], rewards: [], steps: [],
    fingerprint: `${kind}-${start}-${prefix}`, evaluated_at: "2026-01-01T00:00:00Z",
    deliverables: Array.from({length: count}, (_, i) => ({
      id: `${prefix}-${i + 1}`, title: count === 1 ? "X".repeat(200) : `${prefix} ${i + 1}`,
      goal_title: count === 1 ? "Y".repeat(200) : "Technical work",
      day: new Date(Date.parse(start) + Math.floor(days * i / count) * 86400000).toISOString().slice(0, 10),
      kind: "week",
    })),
  };
}

function serve(rawUrl) {
  const url = new URL(rawUrl);
  if (url.origin !== origin) return null;
  const api = "/api/v1/";
  if (url.pathname.startsWith(api)) {
    const route = url.pathname.slice(api.length);
    const snapshot = {id: "saved-1", kind: "five_year", start: "2021-01-01", version: 1, created_at: "2026-01-01"};
    let data = [];
    if (route === "users/me") data = {id: "reader", email: "reader@example.invalid", username: "Reader"};
    if (route === "journal/review") data = {report: review(url.searchParams.get("kind"), url.searchParams.get("anchor")), latest: null};
    if (route === "journal/archives") data = [snapshot];
    if (route === "journal/archives/saved-1") data = {...snapshot, report: review("five_year", snapshot.start, true), reflection: "Frozen", next_step: ""};
    if (route === "changes") data = {generation: "fixture", versions: {time: 0, goals: 0, conversation: 0, knowledge: 0, reviews: revision}};
    return {mime: "application/json", content: Buffer.from(JSON.stringify(data))};
  }
  const relative = decodeURIComponent(url.pathname).slice(1) || "index.html";
  let filename = path.resolve(out, relative);
  if (!filename.startsWith(out + path.sep)) return null;
  if (!path.extname(filename)) filename += ".html";
  if (!fs.existsSync(filename) || !fs.statSync(filename).isFile()) return null;
  const mime = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".txt": "text/x-component"};
  return {mime: mime[path.extname(filename)] || "application/octet-stream", content: fs.readFileSync(filename)};
}

async function main() {
  assert.ok(fs.existsSync(path.join(out, "reviews.html")), "Build the frontend first or set FRONTEND_OUT");
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "timet-review-"));
  const browser = spawn(process.env.CHROME_BIN || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", [
    "--headless=new", "--remote-debugging-pipe", "--disable-gpu", "--no-first-run", "--disable-extensions",
    "--disable-background-networking", "--user-data-dir=" + profile, "about:blank",
  ], {stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"]});
  let sequence = 0, buffer = Buffer.alloc(0), sessionId;
  const pending = new Map();
  function call(method, params = {}, target = sessionId) {
    return new Promise((resolve, reject) => {
      const id = ++sequence;
      pending.set(id, {resolve, reject});
      browser.stdio[3].write(JSON.stringify({id, sessionId: target, method, params}) + "\0");
    });
  }
  browser.stdio[4].on("data", chunk => {
    buffer = Buffer.concat([buffer, chunk]);
    for (let split; (split = buffer.indexOf(0)) >= 0;) {
      const msg = JSON.parse(buffer.subarray(0, split).toString());
      buffer = buffer.subarray(split + 1);
      const request = pending.get(msg.id);
      if (request) {
        pending.delete(msg.id);
        msg.error ? request.reject(Error(msg.error.message)) : request.resolve(msg.result);
      } else if (msg.method === "Fetch.requestPaused") {
        const fixture = serve(msg.params.request.url);
        void call("Fetch.fulfillRequest", {
          requestId: msg.params.requestId, responseCode: fixture ? 200 : 404,
          responseHeaders: [{name: "Content-Type", value: fixture?.mime || "text/plain"}],
          body: fixture?.content.toString("base64") || "",
        }).catch(() => {});
      }
    }
  });
  const stop = error => { for (const request of pending.values()) request.reject(error); };
  browser.on("error", stop);
  const closed = new Promise(resolve => browser.once("close", code => { stop(Error("Chrome exited: " + code)); resolve(); }));
  const timeout = setTimeout(() => browser.kill(), 60000);
  try {
    const tab = await call("Target.createTarget", {url: "about:blank"});
    ({sessionId} = await call("Target.attachToTarget", {targetId: tab.targetId, flatten: true}));
    await call("Fetch.enable", {patterns: [{urlPattern: "*", requestStage: "Request"}]});
    await call("Page.enable");
    const { identifier: fixtureScript } = await call("Page.addScriptToEvaluateOnNewDocument", {source: `
      if (localStorage.getItem("auth-storage") === null) {
        localStorage.setItem("auth-storage", JSON.stringify({
          state: {
            sessionId: "6d94a69e-232a-43b5-9ecb-42423091d8d2",
            accessToken: "fixture-access-token",
            refreshToken: "fixture-refresh-token",
          },
          version: 0,
        }));
      }
      window.inReviewPeriod = (kind, day) => {
        const requested = new URLSearchParams(location.search);
        const reportLink = document.querySelector('.journal-header a[href*="compose=review"]');
        const displayed = reportLink && new URL(reportLink.href).searchParams;
        return location.pathname === "/reviews" && requested.get("kind") === kind &&
          requested.get("date") === day && displayed?.get("kind") === kind && displayed.get("day") === day;
      };
      window.section = () => document.querySelector("section[aria-labelledby] ul.action-list")?.parentElement;
      window.toggle = () => section()?.querySelector("button[aria-expanded]");
      window.titles = () => [...(section()?.querySelectorAll("li strong") || [])].map(x => x.textContent);
      window.goals = () => section()?.nextElementSibling?.querySelector("summary");
    `});
    const evaluate = async expression => {
      const result = await call("Runtime.evaluate", {expression, awaitPromise: true, returnByValue: true});
      if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
      return result.result.value;
    };
    const wait = async expression => {
      for (let i = 0; i < 150; i++) { if (await evaluate(expression)) return; await pause(50); }
      throw Error("Not ready: " + expression + "; " + await evaluate("JSON.stringify({url:location.pathname+location.search, first:window.titles?.()[0],count:window.titles?.().length,focus:document.activeElement?.textContent?.slice(0,40)})"));
    };
    const key = async (key, code, number) => {
      const params = {key, code, windowsVirtualKeyCode: number};
      await call("Input.dispatchKeyEvent", {type: "keyDown", text: key === "Enter" ? "\r" : key, ...params});
      await call("Input.dispatchKeyEvent", {type: "keyUp", ...params});
    };
    const screenshot = async name => {
      if (!screenshotDir) return;
      fs.mkdirSync(screenshotDir, {recursive: true});
      fs.writeFileSync(path.join(screenshotDir, name + ".png"), Buffer.from((await call("Page.captureScreenshot")).data, "base64"));
    };
    await call("Page.bringToFront");
    await call("Emulation.setFocusEmulationEnabled", {enabled: true});
    await call("Emulation.setDeviceMetricsOverride", {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
    await call("Page.navigate", {url: origin + "/reviews?kind=five_year&date=2025-11-30"});
    await wait("titles().length === 5");
    assert.deepEqual(await evaluate("titles()"), ["Delivery 313", "Delivery 312", "Delivery 311", "Delivery 310", "Delivery 309"]);
    assert.match(await evaluate("section().innerText"), /最近 5 项，共 313 项/);
    assert.equal(await evaluate("document.getElementById(toggle().getAttribute('aria-controls')) === section().querySelector('ul')"), true);
    await evaluate("section().scrollIntoView(); toggle().focus({preventScroll:true})");
    const geometry = await evaluate("({fold:Math.round(goals().getBoundingClientRect().bottom - section().getBoundingClientRect().top), width:document.documentElement.scrollWidth, height:toggle().offsetHeight})");
    assert.ok(geometry.fold < 600 && geometry.width === 390 && geometry.height >= 44, JSON.stringify(geometry));
    await screenshot("five-year-collapsed");
    await key("Enter", "Enter", 13);
    await wait("titles().length === 313 && toggle().getAttribute('aria-expanded') === 'true'");
    assert.equal(await evaluate("titles().at(-1)"), "Delivery 1");
    const expandedHeight = await evaluate("Math.round(goals().getBoundingClientRect().bottom - section().getBoundingClientRect().top)");
    assert.ok(expandedHeight > 8000);
    await screenshot("five-year-expanded");
    await key(" ", "Space", 32);
    await wait("titles().length === 5 && document.activeElement === toggle()");
    const ax = (await call("Accessibility.getFullAXTree")).nodes.find(node => node.role?.value === "button" && node.name?.value === "展开全部");
    assert.equal(ax?.properties.find(p => p.name === "expanded")?.value.value, false);

    // Capture the application's Markdown Blob while it is collapsed.
    const markdown = await evaluate(`(async () => {
      let blob;
      const original = URL.createObjectURL;
      URL.createObjectURL = value => { blob = value; return original.call(URL, value); };
      const click = HTMLAnchorElement.prototype.click;
      HTMLAnchorElement.prototype.click = () => {};
      try {
        [...document.querySelectorAll("button")].find(b => b.textContent.includes("Markdown")).click();
        return await blob.text();
      } finally { URL.createObjectURL = original; HTMLAnchorElement.prototype.click = click; }
    })()`);
    assert.equal([...markdown.matchAll(/ · Delivery \d+ · /g)].length, 313);
    assert.ok(markdown.indexOf(" · Delivery 1 · ") < markdown.indexOf(" · Delivery 313 · "));

    await evaluate("toggle().click()");
    await wait("titles().length === 313");
    ++revision;
    await evaluate("window.dispatchEvent(new Event('focus'))");
    await wait("titles()[0] === 'Updated 313' && titles().length === 5");
    await evaluate("toggle().click(); document.querySelector('#archive a[href*=saved]').click()");
    await wait("titles()[0] === 'Saved 313' && titles().length === 5");
    await evaluate("toggle().click(); [...document.querySelectorAll('.period-tabs button')].find(b => b.textContent === '年度' || b.textContent === '年').click()");
    await wait("titles()[0] === 'Delivery 73' && titles().length === 5");
    await evaluate("toggle().click(); document.querySelector('button[aria-label=上一周期]').click()");
    await wait("titles()[0] === 'Delivery 5' && !toggle()");
    assert.match(await evaluate("section().innerText"), /共 5 项/);
    for (const kind of ["week", "month", "quarter"]) {
      await call("Page.navigate", {url: origin + "/reviews?kind=" + kind + "&date=2025-06-01"});
      await wait(`inReviewPeriod(${JSON.stringify(kind)}, '2025-06-01') && titles().length === 12`);
      assert.equal(await evaluate("titles()[0] === 'Delivery 1' && !toggle()"), true);
    }
    await evaluate(`localStorage.setItem('language-storage', JSON.stringify({state:{locale:'en-US'},version:0}))`);
    await call("Page.navigate", {url: origin + "/reviews?kind=year&date=2025-11-30"});
    await wait("inReviewPeriod('year', '2025-11-30') && toggle()?.textContent === 'Show all'");
    assert.match(await evaluate("section().innerText"), /Latest 5 of 73 deliveries/);
    await evaluate("toggle().click()");
    await wait("toggle()?.textContent === 'Show fewer' && titles().length === 73");
    await call("Page.navigate", {url: origin + "/reviews?kind=year&date=2023-06-01"});
    await wait("inReviewPeriod('year', '2023-06-01') && titles().length === 1 && titles()[0].length === 200");
    assert.match(await evaluate("section().innerText"), /1 delivery\./);
    await call("Emulation.setDeviceMetricsOverride", {width: 320, height: 640, deviceScaleFactor: 1, mobile: true});
    assert.equal(await evaluate("section().querySelector('li').scrollWidth <= section().querySelector('li').clientWidth + 1"), true, "Unbroken 200-character title overflows the mobile card");
    await call("Page.navigate", {url: origin + "/reviews?kind=year&date=2022-06-01"});
    await wait("inReviewPeriod('year', '2022-06-01') && document.querySelector('.review-summary') && !section()");
    await call("Page.removeScriptToEvaluateOnNewDocument", {identifier: fixtureScript});
    await evaluate("localStorage.removeItem('auth-storage')");
    const protectedReview = "/reviews?kind=year&date=2023-06-01";
    await call("Page.navigate", {url: origin + protectedReview});
    await wait("location.pathname === '/login' && !!document.querySelector('#email')");
    assert.equal(await evaluate("new URLSearchParams(location.search).get('next')"), protectedReview);
    console.log("PASS 313 deliveries, mobile layout, keyboard, accessible disclosure, complete Markdown, period and archive switches, and signed-out redirect.", {geometry, expandedHeight});
  } finally {
    clearTimeout(timeout); browser.kill(); await closed;
    fs.rmSync(profile, {recursive: true, force: true});
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
