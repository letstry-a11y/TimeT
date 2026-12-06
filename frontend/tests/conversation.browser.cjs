// Run against the disposable acceptance stack. This suite creates its own account.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const base = new URL(process.env.QA_URL || 'http://127.0.0.1:18086');
assert.ok(['127.0.0.1', 'localhost', '[::1]'].includes(base.hostname));
const url = route => new URL(route, base).href;
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const q = JSON.stringify;
let token;
async function request(route, method = 'GET', data) {
  const form = data instanceof URLSearchParams;
  const response = await fetch(url('/api/v1/' + route), {
    method, redirect: 'error',
    headers: { 'Content-Type': form ? 'application/x-www-form-urlencoded' : 'application/json',
      ...(token ? {Authorization: 'Bearer ' + token} : {}) },
    body: data ? (form ? data : JSON.stringify(data)) : undefined,
  });
  if (!response.ok) throw Error(route + ' HTTP ' + response.status);
  return response.json();
}

async function main() {
  assert.equal((await (await fetch(url('/health'), {redirect: 'error'})).json()).app, 'TimeTracker isolated acceptance');
  const name = 'qa-' + randomUUID().slice(0, 12), email = name + '@example.com', password = randomUUID();
  await request('auth/register', 'POST', {email, username: name, password});
  token = (await request('auth/login', 'POST', new URLSearchParams({username: email, password}))).access_token;
  const vision = await request('visions', 'POST', {title: 'Lifelong learning'});
  const annual = await request('goals', 'POST', {title: 'Study consistently', goal_type: 'yearly', year: 2025, vision_id: vision.id});
  const goal = await request('goals', 'POST', {title: 'Read books consistently', goal_type: 'quarterly', parent_id: annual.id, year: 2025, quarter: 4});
  const source = await request('timelogs', 'POST', {goal_id: goal.id, start_time: '2025-12-01T00:00:00Z', end_time: '2025-12-01T00:45:00Z', note: 'Read a chapter on feedback loops'});
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'timet-chat-test-'));
  const screenshotDir = process.env.QA_SCREENSHOTS;
  const audio = process.env.TEST_SPEECH_WAV;
  const chrome = spawn(process.env.CHROME_BIN || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', [
    '--headless=new', '--remote-debugging-pipe', '--disable-gpu', '--disable-extensions', '--no-first-run',
    '--disable-background-networking', '--user-data-dir=' + profile,
    ...(audio ? ['--use-fake-device-for-media-stream', '--use-fake-ui-for-media-stream'] : []),
    'about:blank',
  ], {stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe']});
  let packet = Buffer.alloc(0), counter = 0;
  const pending = new Map(), errors = [];
  let onPause;
  chrome.stdio[4].on('data', chunk => {
    packet = Buffer.concat([packet, chunk]);
    for (let at; (at = packet.indexOf(0)) >= 0;) {
      const message = JSON.parse(packet.subarray(0, at).toString());
      packet = packet.subarray(at + 1);
      if (message.method === 'Fetch.requestPaused' && onPause) void onPause(message.params);
      if (message.method === 'Runtime.exceptionThrown') errors.push(message.params.exceptionDetails.text);
      const listener = pending.get(message.id);
      if (!listener) continue;
      pending.delete(message.id);
      message.error ? listener.reject(Error(message.error.message)) : listener.resolve(message.result);
    }
  });
  chrome.on('error', e => { for (const call of pending.values()) call.reject(e); });
  chrome.on('exit', () => { for (const call of pending.values()) call.reject(Error('Test browser closed')); });
  const call = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
    const id = ++counter;
    pending.set(id, {resolve, reject});
    chrome.stdio[3].write(JSON.stringify({id, method, params, sessionId}) + '\0');
  });
  const watchdog = setTimeout(() => chrome.kill(), 150000);
  try {
    const {targetId} = await call('Target.createTarget', {url: 'about:blank'});
    const {sessionId} = await call('Target.attachToTarget', {targetId, flatten: true});
    let activeSession = sessionId;
    const c = (m, p) => call(m, p, activeSession);
    const ev = async expression => {
      const result = await c('Runtime.evaluate', {expression, returnByValue: true, awaitPromise: true});
      if (result.exceptionDetails) throw Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
      return result.result.value;
    };
    const wait = async (condition, limit = 15000) => {
      const end = Date.now() + limit;
      while (Date.now() < end) { if (await ev("Boolean(" + condition + ")")) return; await pause(75); }
      throw Error('Timed out waiting for ' + condition + ' ' + await ev("[...document.querySelectorAll('.chat-notice, .chat-voice-status')].map(el=>el.textContent).join(' ')"));
    };
    const goto = route => c('Page.navigate', {url: url(route)});
    const click = async selector => {
      await wait('document.querySelector(' + q(selector) + ')?.getClientRects().length && !document.querySelector(' + q(selector) + ').disabled');
      const at = await ev('(() => { const el=document.querySelector(' + q(selector) + '); el.scrollIntoView({block:"center"}); const r=el.getBoundingClientRect(); return {x:r.left+r.width/2,y:r.top+r.height/2}; })()');
      await c('Input.dispatchMouseEvent', {type:'mousePressed', ...at, button:'left', clickCount:1});
      await c('Input.dispatchMouseEvent', {type:'mouseReleased', ...at, button:'left', clickCount:1});
    };
    const type = async (selector, value) => {
      await wait('document.querySelector(' + q(selector) + ')?.getClientRects().length');
      await ev('document.querySelector(' + q(selector) + ').focus()');
      await c('Input.insertText', {text: value});
    };
    const send = async text => {
      const n = await ev('document.querySelectorAll(".chat-turn").length');
      await type('textarea', text);
      await click('.chat-send');
      await wait('document.querySelectorAll(".chat-turn").length > ' + n);
      assert.equal(await ev('document.querySelector("textarea").value'), '');
    };
    const layout = async (width, height = 812) => {
      await c('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor: 1, mobile: width < 700});
      const overflow = await ev('document.documentElement.scrollWidth > document.documentElement.clientWidth + 1');
      assert.equal(overflow, false, 'Horizontal overflow at ' + width);
    };
    const visibleRecord = async id => {
      await wait('document.getElementById(' + q(id) + ')?.getAttribute("aria-current") === "true"');
      const box = await ev('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => {' +
        'const row=document.getElementById(' + q(id) + '), r=row.getBoundingClientRect();' +
        'const tabs=document.querySelector(".mobile-tabs").getBoundingClientRect(), top=visualViewport.offsetTop;' +
        'const bottom=Math.min(top+visualViewport.height,tabs.top), text=row.querySelector("strong").getBoundingClientRect();' +
        'resolve({top:r.top,bottom:r.bottom,height:r.height,textTop:text.top,viewTop:top,viewBottom:bottom});' +
        '})))');
      const fits = box.height <= box.viewBottom - box.viewTop;
      assert.ok(box.top >= box.viewTop - 1 && (fits ? box.bottom <= box.viewBottom + 1 : box.textTop + 20 <= box.viewBottom),
        'Source row is obscured: ' + JSON.stringify(box));
      return box;
    };
    const screenshot = async name => {
      if (!screenshotDir) return;
      fs.mkdirSync(screenshotDir, {recursive: true});
      fs.writeFileSync(path.join(screenshotDir, name + '.png'), Buffer.from((await c('Page.captureScreenshot')).data, 'base64'));
    };
    await c('Runtime.enable'); await c('Page.enable');
    await layout(390); await goto('/conversation');
    await wait('location.pathname === "/login" && document.querySelector("#email") && !document.querySelector("button[type=submit]").disabled');
    await type('#email', email); await type('#password', password); await click('button[type=submit]');
    await wait('location.pathname === "/conversation" && document.querySelector(".chat-welcome")');
    if (process.env.QA_CODEX_ONLY === '1') {
      await require('./codex-chat.fixture.cjs')({
        c, ev, click, type, goto, wait, layout, screenshot, intercept: handler => { onPause = handler; },
      });
      assert.deepEqual(errors, []);
      return;
    }
    await screenshot('conversation-empty');
    const planDay = '2025-12-02';
    const plan = await request('timelogs/planned', 'POST', {goal_id: goal.id, note: 'Mobile journal acceptance',
      start_time: planDay + 'T06:00:00Z', end_time: planDay + 'T07:15:00Z'});
    const secondGoal = await request('goals', 'POST', {title: 'Practice drawing', goal_type: 'quarterly', parent_id: annual.id, year: 2025, quarter: 4});
    const secondPlan = await request('timelogs/planned', 'POST', {goal_id: secondGoal.id, note: 'Mobile journal acceptance',
      start_time: planDay + 'T08:00:00Z', end_time: planDay + 'T08:30:00Z'});
    await goto('/dashboard?day=2025-12-01');
    await wait('document.getElementById(' + q('entry-' + source.id) + ')');
    await click('.daybook-date summary');
    await click('.day-picker .inline-controls button:last-of-type');
    const planRow = '#entry-' + plan.id;
    const marker = '[data-entry-id="' + plan.id + '"]';
    const planMark = '[data-track="plan"] ' + marker;
    const actualMark = '[data-track="actual"] ' + marker;
    const markColor = selector => ev('getComputedStyle(document.querySelector(' + q(selector + ' span') + ')).backgroundColor');
    await wait('document.querySelector(' + q(planRow) + ')?.dataset.state === "planned"');
    assert.notEqual(await markColor(planMark), await markColor('[data-track="plan"] [data-entry-id="' + secondPlan.id + '"]'));
    assert.equal((await request('journal/day?day=' + planDay)).actual_minutes, 0);
    assert.equal(await ev('!!document.querySelector(' + q(actualMark) + ')'), false);
    await click(planMark);
    await visibleRecord('entry-' + plan.id);
    assert.equal(await ev('location.search'), '?day=' + planDay);
    await c('Page.reload');
    await visibleRecord('entry-' + plan.id);
    await click(planRow + ' button:first-of-type');
    await wait('document.querySelector(' + q(planRow) + ')?.dataset.state === "actual"');
    assert.equal((await request('journal/day?day=' + planDay)).actual_minutes, 75);
    assert.equal(await markColor(actualMark), await markColor(planMark));
    assert.equal(await markColor(actualMark), await ev('getComputedStyle(document.querySelector(' + q(planRow) + '), "::after").backgroundColor'));
    const undo = '[role="status"] + button';
    await click(undo);
    await wait('document.querySelector(' + q(planRow) + ')?.dataset.state === "planned"');
    assert.equal((await request('journal/day?day=' + planDay)).actual_minutes, 0);
    assert.equal(await ev('!!document.querySelector(' + q(actualMark) + ')'), false);
    assert.equal(await ev('!!document.querySelector(' + q(planMark) + ')'), true);
    console.log('PASS chart navigation, shared colors, completion and undo on the same journal entry');
    const activityDay = '2025-04-11', activityId = randomUUID(), lessonId = randomUUID();
    const activity = {category:'daily', start_time:activityDay+'T01:10:00Z', end_time:activityDay+'T01:35:00Z',
      note:'Source visible above mobile tabs'};
    await request('journal/activities/' + activityId, 'PUT', activity);
    await request('knowledge/nodes/' + lessonId, 'PUT', {kind:'insight', title:'Original activity layout',
      source_type:'activity', source_id:activityId});
    for (const userScrolled of [false, true]) {
      await goto('/knowledge?node=' + lessonId);
      const selector = 'a[href*="#entry-' + activityId + '"]';
      await wait('document.querySelector(' + q(selector) + ')');
      const held = new Promise(resolve => { onPause = params => resolve(params.requestId); });
      await c('Fetch.enable', {patterns:[{urlPattern:'*/api/v1/journal/review?*anchor=' + activityDay + '*'}]});
      if (userScrolled) await goto('/dashboard?day=' + activityDay + '#entry-' + activityId);
      else await click(selector);
      await visibleRecord('entry-' + activityId);
      if (userScrolled) {
        await c('Input.dispatchMouseEvent', {type:'mouseWheel', x:170, y:210, deltaX:0, deltaY:-1800});
        await wait('window.scrollY < 2');
      }
      await c('Fetch.continueRequest', {requestId:await held});
      await c('Fetch.disable'); onPause = null;
      await wait('document.querySelector(".spark-week")');
      if (userScrolled) {
        await ev('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))');
        assert.ok(await ev('window.scrollY < 2'), 'Late chart pulled the user back to the entry');
      } else await visibleRecord('entry-' + activityId);
    }
    await goto('/conversation'); await wait('document.querySelector(".chat-welcome")');
    await request('journal/activities/' + activityId, 'PUT', {...activity, note:'较长的原始记录需要保留开头。'.repeat(70)});
    await goto('/dashboard?day=' + activityDay + '#entry-' + activityId);
    await wait('document.querySelector(".spark-week")');
    const tall = await visibleRecord('entry-' + activityId);
    assert.ok(tall.height > tall.viewBottom - tall.viewTop, 'Long-record fixture must exceed the visible viewport');
    console.log('PASS mobile source row and oversized first line on direct and client navigation, delayed chart and manual scrolling');
    await goto('/conversation'); await wait('document.querySelector(".chat-welcome")');
    await send('建立主题 阅读方法');
    await send('在阅读方法下添加书《学习之道》');
    await send('把《学习之道》标为在读');
    assert.equal((await request('knowledge/nodes?kind=book'))[0].book_status, 'reading');

    await layout(390, 568);
    await goto('/tracker?day=2025-12-01#log-' + source.id);
    await visibleRecord('log-' + source.id);
    await click('#log-' + source.id + ' a[href*="source_id"]');
    await wait('document.querySelector(".chat-context") && !document.querySelector(".chat-welcome") && document.querySelectorAll(".chat-turn").length===3');
    await wait('document.querySelector(".chat-context")?.innerText.includes("Read a chapter")');
    const readingLesson = '先合上书，用自己的话复述一遍。';
    await send('我的经验是：' + readingLesson);
    const receiptLink = '.chat-turn:last-of-type .chat-reply a[href^="/knowledge?node="]';
    await wait('document.querySelector(' + q(receiptLink) + ')');
    const savedId = new URL(await ev('document.querySelector(' + q(receiptLink) + ').href')).searchParams.get('node');
    const insight = await request('knowledge/nodes/' + savedId);
    assert.equal(insight.kind, 'insight');
    assert.equal(insight.body, readingLesson);
    assert.equal(insight.source_count, 1);
    const sources = await request('knowledge/nodes/' + insight.id + '/sources');
    assert.deepEqual(sources.map(({source_type, source_id}) => [source_type, source_id]), [['timelog', source.id]]);
    await layout(320); await screenshot('conversation-mobile');
    await goto('/knowledge?node=' + insight.id);
    await wait('document.querySelector(".kn-detail")?.innerText.includes("用自己的话复述")');
    await layout(320, 568);
    await click('a[href*="#log-"]'); await visibleRecord('log-' + source.id);
    await layout(320);
    // A linked insight stays with its goal while searching, opening the source and returning.
    await goto('/goals?year=2025&quarter=4#goal-' + goal.id);
    await wait('document.querySelector(' + q('a[href="/knowledge?goal_id=' + goal.id + '"]') + ')');
    await click('a[href="/knowledge?goal_id=' + goal.id + '"]');
    await wait('document.querySelector(".kn-scope")?.innerText.includes("Read books consistently")');
    await wait('document.querySelector(' + q('[data-entry-id="' + insight.id + '"]') + ')');
    assert.equal(await ev('document.querySelectorAll(".kn-list [data-entry-id]").length'), 1);
    await click('[data-entry-id="' + insight.id + '"]');
    await wait('document.querySelector(".kn-detail .kn-body")');
    assert.equal(new URL(await ev('location.href')).searchParams.get('goal_id'), goal.id);
    await screenshot('goal-insight-mobile');
    await click('.kn-back');
    await wait('!document.querySelector(".kn-detail") && document.querySelector(".kn-scope")');
    await goto('/knowledge?goal_id=' + annual.id);
    await wait('document.querySelector(".kn-scope")?.innerText.includes("Study consistently") && document.querySelector(".kn-list [data-entry-id]")');
    await goto('/knowledge?goal_id=invalid');
    await wait('document.querySelector(".kn-scope") && !document.querySelector(".kn-list")');
    await goto('/conversation'); await wait('document.querySelectorAll(".chat-turn").length===4');
    await type('textarea', '一条未发送的读书笔记');
    await click('.chat-bar a[aria-label]');
    await wait('location.pathname==="/dashboard" && document.querySelector(".daybook-page")');
    await goto('/conversation'); await wait('document.querySelector("textarea")?.value==="一条未发送的读书笔记"');
    assert.equal((await request('conversation/messages')).items.length, 4);
    await layout(1280); await screenshot('conversation-desktop');
    for (const scheme of ['dark', 'light']) {
      await c('Emulation.setEmulatedMedia', {features:[{name:'prefers-color-scheme',value:scheme}]});
      await wait('getComputedStyle(document.documentElement).colorScheme===' + q(scheme));
      assert.equal(await ev('getComputedStyle(document.querySelector("textarea")).backgroundColor'), 'rgba(0, 0, 0, 0)');
      await screenshot('conversation-' + scheme);
    }
    await request('conversation/messages','POST',{client_message_id:randomUUID(),text:'建立主题 工作方法',reply_to_id:null});
    await wait('document.querySelectorAll(".chat-turn").length===5 && document.querySelector(".chat-thread").innerText.includes("工作方法")', 25000);
    assert.equal(await ev('document.querySelector("textarea").value'), '一条未发送的读书笔记');
    console.log('PASS external Agent receipt arrives in the open tab with its unsent draft intact');
    if (audio) {
      // A deterministic MediaStream stands in for the physical microphone. The app's
      // worklet, encoder, authenticated request and Whisper service are all real.
      const sample = fs.readFileSync(audio).toString("base64");
      await ev(`(() => {
        navigator.mediaDevices.getUserMedia=async () => {
          const synthesizer=new AudioContext();
          await synthesizer.resume();
          const bytes=Uint8Array.from(atob(${q(sample)}), s=>s.charCodeAt(0));
          const buffer=await synthesizer.decodeAudioData(bytes.buffer);
          const playback=synthesizer.createBufferSource();
          const capture=synthesizer.createMediaStreamDestination();
          playback.buffer=buffer; playback.connect(capture);playback.start(synthesizer.currentTime+0.15);
          window.fixtureInput={synthesizer,playback,capture};
          return capture.stream;
        };
      })()`);
      // Keep only format/amplitude diagnostics for this synthetic fixture.
      await ev(`(() => {
        const original=XMLHttpRequest.prototype.send;
        XMLHttpRequest.prototype.send=function(body) {
          if (body instanceof Blob && body.type==="audio/wav") {
            body.arrayBuffer().then(b=>{
              const d=new DataView(b);
              let peak=0;for(let i=44;i<b.byteLength;i+=2)peak=Math.max(peak,Math.abs(d.getInt16(i,true)));
              window.fixtureWave={bytes:b.byteLength,rate:d.getUint32(24,true),frames:d.getUint32(40,true)/2,peak};
            });
            this.addEventListener("load",()=>{window.fixtureStatus=this.status; if(this.status>=400)window.fixtureError=this.responseText.slice(0,160);});
          }
          return original.call(this,body);
        }
      })()`);
      await click('.chat-mic'); await wait('document.querySelector(".chat-mic")?.getAttribute("title")?.includes("停止")', 15000);
      await pause(4400); await click('.chat-mic');
      await wait('!document.querySelector(".chat-voice-status")', 75000);
      const diagnostic = await ev('({wave:window.fixtureWave,status:window.fixtureStatus,error:window.fixtureError})');
      assert.equal(diagnostic.status, 200, JSON.stringify(diagnostic));
      const result = await ev('document.querySelector("textarea").value');
      assert.ok(/[书讀读經经]/.test(result.slice('一条未发送的读书笔记'.length)), 'Recognized synthesized reading note');
      assert.equal((await request('conversation/messages')).items.length, 5, 'Dictation only created an editable draft');
      console.log('PASS microphone → private speech engine → editable draft; no automatic save');
    }
    // Discard the synthetic draft, then lose one response AFTER the server has saved it.
    await ev('document.querySelector("textarea").focus(); document.querySelector("textarea").select()');
    await c('Input.insertText', {text:'建立主题 阅读复盘'});
    let dropped = false;
    onPause = async p => {
      if (!dropped && p.request.method === 'POST' && p.responseStatusCode === 200) {
        dropped = true;
        await c('Fetch.failRequest', {requestId:p.requestId, errorReason:'ConnectionReset'});
      } else await c('Fetch.continueRequest', {requestId:p.requestId});
    };
    await c('Fetch.enable', {patterns:[{urlPattern:'*/api/v1/conversation/messages*',requestStage:'Response'}]});
    await click('.chat-send');
    await wait('document.querySelector(".chat-notice") || document.querySelectorAll(".chat-turn").length===6');
    await c('Fetch.disable'); onPause = null;
    assert.ok(dropped);
    if (await ev('!!document.querySelector("textarea").value')) await click('.chat-send');
    await wait('document.querySelectorAll(".chat-turn").length===6 && document.querySelector("textarea").value===""');
    assert.equal((await request('knowledge/nodes?kind=topic&q=' + encodeURIComponent('阅读复盘'))).length, 1);
    console.log('PASS lost receipt replays the same request without duplicating the topic');
    const planned = await request('conversation/messages', 'POST', {
      client_message_id: randomUUID(), text: '计划 2025-12-01 12:00–12:45 阅读', reply_to_id: null,
    });
    const confirmed = await request('conversation/messages', 'POST', {
      client_message_id: randomUUID(), text: '计划已完成，实际12:00–12:35', reply_to_id: planned.id,
    });
    assert.equal(confirmed.reply.status, 'saved');
    const planId = planned.reply.context_source_id;
    assert.equal(confirmed.reply.context_source_id, planId);
    await layout(390);
    for (const [route, anchor] of [['tracker', 'log-'], ['dashboard', 'entry-']]) {
      const id = anchor + planId;
      await goto('/' + route + '?day=2025-12-01#' + id);
      if (route === 'dashboard') await click('#' + id + ' button[aria-expanded="false"]');
      await wait('document.getElementById(' + q(id) + ')?.innerText.includes("原计划 12:00–12:45 (45分钟) · 实际 12:00–12:35 (35分钟)")');
    }
    console.log('PASS tracker and daybook display original 45-minute plan and 35 actual minutes on mobile');
    await goto('/reviews?kind=week&date=2025-12-01');
    await wait('document.querySelector("a[href*=period_basis]")');
    await click('a[href*="period_basis=source"]');
    await wait('document.querySelector(".kn-scope")?.innerText.includes("2025-12-01") && document.querySelector(' + q('[data-entry-id="' + insight.id + '"]') + ')');
    assert.equal(await ev('document.querySelectorAll(".kn-list [data-entry-id]").length'), 1);
    await goto('/reviews?kind=week&date=2025-12-01');
    await wait('document.querySelector("a[href*=compose]")');
    await click('a[href*="compose=review"]');
    await wait('document.querySelector("textarea")?.value.includes("2025-12-01") && document.querySelector(".chat-turn")');
    await click('.chat-send');
    await wait('document.querySelector(".chat-turn:last-of-type .chat-reply p")?.innerText.includes("80 分钟")');
    assert.equal((await request('journal/archives')).length, 0);
    await send('反思：读完后做一次复述。');
    await send('确认归档');
    const versions = await request('journal/archives?kind=week');
    assert.equal(versions.length, 1);
    await click('.chat-turn:last-of-type a[href*="saved="]');
    await wait('document.body.innerText.includes("读完后做一次复述。")');
    await screenshot('archived-review-mobile');
    console.log('PASS review chat previews 80 actual minutes, then archives the user-confirmed reflection');

    await goto('/conversation');
    await wait('document.querySelector(".chat-thread")?.innerText.includes("建立主题 阅读复盘")');
    await send('从2025-12-01的工作记录提炼一条经验');
    await wait('document.querySelector(".chat-turn:last-of-type .chat-reply")?.innerText.includes("2.")');
    const numbered = await ev('document.querySelector(".chat-turn:last-of-type .chat-reply").innerText');
    assert.ok(numbered.includes('12:00–12:35') && numbered.includes('Read a chapter'));
    await send('第二条');
    await wait('document.querySelector(".chat-turn:last-of-type .chat-reply")?.innerText.includes("Read a chapter")');
    const beforeSaving = (await request('knowledge/nodes?kind=insight')).length;
    await send('改成：写完一段就复述一次。');
    assert.equal((await request('knowledge/nodes?kind=insight')).length, beforeSaving);
    await send('保存这条');
    const selected = await request('knowledge/nodes?kind=insight&q=' + encodeURIComponent('写完一段'));
    assert.equal(selected.length, 1);
    assert.equal(selected[0].source_id, source.id);
    console.log('PASS dated conversation → numbered original → approved lesson linked to the selected time');
    await send('之前关于复述有哪些心得？');
    const recalled = '.chat-turn:last-of-type .chat-reply';
    await wait('document.querySelector(' + q(recalled) + ')?.innerText.includes("写完一段就复述一次")');
    await wait('document.querySelector(' + q(recalled + ' a[href*="#log-' + source.id + '"]') + ')');
    await click(recalled + ' a[href="/knowledge?node=' + selected[0].id + '"]');
    await wait('document.querySelector(".kn-detail")?.innerText.includes("写完一段就复述一次")');
    await click('a[href*="#log-' + source.id + '"]');
    await wait('document.getElementById(' + q('log-' + source.id) + ')');
    assert.equal((await request('knowledge/nodes?kind=insight')).length, beforeSaving + 1);
    console.log('PASS recall a saved lesson in chat → reopen its original words → check the original time entry');
    const historical = await request('timelogs', 'POST', {goal_id: goal.id, start_time: '2025-11-29T00:00:00Z',
      end_time: '2025-11-29T00:30:00Z', note: 'Reading: Learning by Doing'});
    await goto('/knowledge?view=books');
    await click('a[href*="compose=reading-history"]');
    await wait('document.querySelector("textarea")?.value.includes("从历史阅读记录找书")');
    await click('.chat-send');
    await wait('document.querySelector(".chat-turn:last-of-type .chat-reply")?.innerText.includes("Learning by Doing")');
    await send('第一本');
    assert.deepEqual(await request('knowledge/nodes?kind=book&q=Learning%20by%20Doing'), []);
    await send('确认加入书架，在读');
    const foundBooks = await request('knowledge/nodes?kind=book&q=Learning%20by%20Doing');
    assert.equal(foundBooks.length, 1);
    assert.equal(foundBooks[0].book_status, 'reading');
    const bookOriginals = await request('knowledge/nodes/' + foundBooks[0].id + '/sources');
    assert.equal(bookOriginals[0].source_id, historical.id);
    console.log('PASS historical title → preview → explicit book status → original reading session');
    await request('goals/' + goal.id, 'PUT', {status: 'completed'});
    await goto('/goals?year=2025');
    await click('#rewards a[href*="compose=rewards"]');
    await wait('document.querySelector("textarea")?.value.includes("2025 年可领取奖励")');
    await click('.chat-send');
    await wait('document.querySelector(".chat-turn:last-of-type .chat-reply")?.innerText.includes("2025 Q4 · Read books consistently")');
    await send('第一项');
    assert.equal((await request('journal/rewards?year=2025')).length, 0);
    await send('奖励：去书店；成果：完成一篇读书笔记。');
    const collected = await request('journal/rewards?year=2025');
    assert.equal(collected.length, 1);
    assert.equal(collected[0].goal_id, goal.id);
    await click('.chat-turn:last-of-type a[href*="#rewards"]');
    await wait('document.querySelector("#rewards .stamp-list")?.innerText.includes("去书店")');
    await goto('/conversation');
    await wait('document.querySelector(".chat-thread")?.innerText.includes("去书店")');
    console.log('PASS mobile goals → conversation → voluntary reward → collected reward on the goal page');
    const privateDraft = '只在第一个测试帐号中起草';
    await type('textarea', privateDraft);
    await wait('document.querySelector("textarea")?.value === ' + q(privateDraft));
    const secondName = 'qa-' + randomUUID().slice(0, 12);
    const secondEmail = secondName + '@example.com', secondPassword = randomUUID();
    await request('auth/register', 'POST', {email: secondEmail, username: secondName, password: secondPassword});
    token = (await request('auth/login', 'POST', new URLSearchParams({username: secondEmail, password: secondPassword}))).access_token;
    await request('conversation/messages', 'POST', {
      client_message_id: randomUUID(), text: '建立主题 第二个帐号的记录', reply_to_id: null,
    });
    const secondTab = await call('Target.createTarget', {url: 'about:blank'});
    activeSession = (await call('Target.attachToTarget', {targetId: secondTab.targetId, flatten: true})).sessionId;
    await goto('/login');
    await wait('document.querySelector("#email") && !document.querySelector("button[type=submit]").disabled');
    await type('#email', secondEmail); await type('#password', secondPassword); await click('button[type=submit]');
    const secondHistory = 'document.querySelectorAll(".chat-turn").length === 1 && document.querySelector(".chat-thread")?.innerText.includes("第二个帐号的记录")';
    await wait(secondHistory);
    activeSession = sessionId;
    await wait(secondHistory);
    assert.equal(await ev('document.querySelector("textarea").value'), '');
    assert.equal(await ev('document.querySelector(".chat-thread").innerText.includes("建立主题 阅读复盘")'), false);
    console.log('PASS login in another tab replaces open conversation history and resets the previous account draft');
    assert.deepEqual(errors, []);
    console.log('PASS real login, book organization, lesson from reading log, source trace, mobile/desktop layout, close/reopen draft');
  } finally {
    clearTimeout(watchdog);
    if (chrome.exitCode === null) chrome.kill();
    await new Promise(resolve => chrome.exitCode !== null || chrome.signalCode ? resolve() : chrome.once('exit', resolve));
    fs.rmSync(profile, {recursive: true, force: true});
  }
}
main().catch(e => {console.error(e.message); process.exitCode = 1;});
