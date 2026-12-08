// Exercise the actual mobile UI while the Mac transport is controlled by this fixture.
const assert = require('node:assert/strict');
const { randomUUID } = require('node:crypto');

module.exports = async function runCodexChat({ c, ev, click, type, goto, wait, layout, intercept, screenshot }) {
  const project = { id: 'local-project', name: '个人时间管理' };
  const threads = [{ id: randomUUID(), name: '日常记录' }, { id: randomUUID(), name: '周复盘' }];
  const today = new Intl.DateTimeFormat('en-CA', {timeZone:'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit'}).format(new Date());
  async function openToday(selector) {
    await click(selector);
    await wait('location.pathname === "/dashboard" && new URL(location.href).searchParams.get("day") === ' + JSON.stringify(today));
    assert.equal(await ev('location.hash'), '');
    await goto('/conversation');
  }
  let online = true, binding = null, loseResponse = false, sending = 0, legacyWrites = 0;
  const messages = new Map();
  const desktop = new Map();
  let failBeforeDispatch = false, finishOffline;
  let archived = false;
  let inboxBlocked = false, proxyUnavailable = false;
  const state = () => ({ enabled: true, online: online && !archived && !inboxBlocked, host_online:online, binding,
    unavailable_reason: inboxBlocked ? 'inbox_unavailable' : null });
  function bind(thread) {
    binding = { id: randomUUID(), project_id: project.id, project_name: project.name, thread_id: thread.id, thread_name: thread.name };
  }
  const interceptFailure = [];
  intercept(async ({ requestId, request }) => {
    try {
      const url = new URL(request.url);
      const method = request.method;
      const route = url.pathname.replace('/api/v1/conversation/codex', '');
      let data, status = 200;
      if (url.pathname === '/api/v1/conversation/messages') {
        if (method === 'POST') legacyWrites++;
        await c('Fetch.continueRequest', {requestId}); return;
      }
      if (route === '/binding' && method === 'GET') data = state();
      else if (route === '/projects') data = { items: [project] };
      else if (route === '/projects/' + project.id + '/threads') data = { items: threads };
      else if (route === '/binding' && method === 'PUT') {
        const sent = JSON.parse(request.postData);
        assert.equal(sent.expected_binding_id, binding?.id ?? null);
        assert.equal(sent.project_id, project.id);
        bind(threads.find(t => t.id === sent.thread_id)); data = state();
      } else if (route === '/preview') {
        const chosen = JSON.parse(request.postData);
        assert.equal(chosen.expected_binding_id, binding.id);
        data = {...binding, thread_id:chosen.thread_id, thread_name:threads.find(t => t.id === chosen.thread_id).name};
      } else if (route === '/history') {
        data = {status:'ready', items:desktop.get(url.searchParams.get('thread_id') || binding.thread_id) || []};
      } else if (route === '/messages' && method === 'GET') {
        data = {items: Array.from(messages.values()).filter(row => row.binding_id === url.searchParams.get('binding_id') && (row.target?.thread_id || binding.thread_id) === (url.searchParams.get('thread_id') || binding.thread_id))};
      } else if (route === '/messages' && method === 'POST') {
        const sent = JSON.parse(request.postData);
        if (sent.binding_id !== binding.id) { status = 409; data = {detail:'stale binding'}; }
        else {
          assert.ok(online && !inboxBlocked, 'A draft was sent while delivery was unavailable');
          const row = { ...sent, status: 'pending', reply: null, error: 'awaiting_desktop', links: [], created_at: new Date().toISOString() };
          messages.set(sent.client_message_id, row);
          if (failBeforeDispatch) {
            // Polling can see this reservation while the backend discovers the Mac is offline.
            await new Promise(resolve => { finishOffline = resolve; });
            failBeforeDispatch = false;
            messages.delete(sent.client_message_id);
            inboxBlocked = true;
            await c('Fetch.fulfillRequest', {requestId, responseCode:503,
              responseHeaders:[{name:'Content-Type',value:'application/json'}],
              body:Buffer.from(JSON.stringify({detail:{code:'inbox_unavailable'}})).toString('base64')});
            return;
          }
          sending++;
          if (proxyUnavailable) {
            proxyUnavailable = false;
            await c('Fetch.fulfillRequest', {requestId, responseCode:503, body:Buffer.from('Proxy unavailable').toString('base64')});
            return;
          }
          if (loseResponse) { loseResponse = false; await c('Fetch.failRequest', {requestId, errorReason:'ConnectionReset'}); return; }
          data = row;
        }
      } else if (route.startsWith('/messages/')) {
        data = messages.get(route.split('/').pop());
        if (!data) { status = 404; data = {detail:'not found'}; }
      } else { throw new Error('Unexpected fixture route ' + route); }
      await c('Fetch.fulfillRequest', {requestId, responseCode:status, responseHeaders:[{name:'Content-Type',value:'application/json'}], body:Buffer.from(JSON.stringify(data)).toString('base64')});
    } catch (e) { interceptFailure.push(String(e)); await c('Fetch.failRequest', {requestId, errorReason:'Failed'}); }
  });
  const check = () => ev('window.dispatchEvent(new Event("focus"))');
  const select = (n, value) => ev('(() => { const el=document.querySelectorAll("dialog select")[' + n + ']; el.value=' + JSON.stringify(value) + '; el.dispatchEvent(new Event("change",{bubbles:true})); })()');
  await c('Fetch.enable', {patterns:[{urlPattern:'*/api/v1/conversation/*'}]});
  try {
    await layout(320, 568); await goto('/conversation');
    await click('.chat-binding-trigger');
    await wait('document.querySelector("dialog select")?.options.length===2');
    await select(0, project.id);
    await wait('document.querySelectorAll("dialog select")[1]?.options.length===3');
    await select(1, threads[0].id); await screenshot('codex-binding-mobile');
    await click('.chat-bind-save');
    await wait('document.querySelector(".chat-binding-name")?.innerText.includes("日常记录")');
    online = false; await check();
    await wait('document.querySelector(".chat-binding-status")?.dataset.online==="false"');
    await type('textarea', '08:00–08:45 阅读');
    assert.ok(await ev('document.querySelector(".chat-send").disabled'));
    await goto('/conversation');
    await wait('document.querySelector("textarea")?.value==="08:00–08:45 阅读" && document.querySelector(".chat-send").disabled');
    online = true; await check(); await wait('!document.querySelector(".chat-send").disabled');
    assert.equal(sending, 0, 'Reconnecting should never submit the offline draft');
    failBeforeDispatch = true; await click('.chat-send');
    await wait('document.querySelector(".chat-turn")?.innerText.includes("08:00–08:45")');
    assert.equal(await ev('document.querySelector("textarea").value'), '08:00–08:45 阅读');
    finishOffline();
    await wait('!document.querySelector(".chat-turn") && document.querySelector(".chat-notice") && !document.querySelector("textarea").readOnly');
    assert.equal(await ev('document.querySelector("textarea").value'), '08:00–08:45 阅读');
    await wait('/Sending unavailable|暂时无法发送/.test(document.querySelector(".chat-binding-status")?.innerText) && document.querySelector(".chat-send").disabled');
    assert.match(await ev('document.querySelector(".chat-notice").innerText'), /not sent|未发送/i);
    assert.match(await ev('document.querySelector(".chat-hint").innerText'), /not writable|不可写/i);
    await goto('/conversation');
    await wait('document.querySelector("textarea")?.value==="08:00–08:45 阅读" && document.querySelector(".chat-send").disabled');
    inboxBlocked = false; await check(); await wait('!document.querySelector(".chat-send").disabled');
    assert.equal(sending, 0);
    loseResponse = true; await click('.chat-send');
    await wait('document.querySelector(".chat-turn")?.innerText.includes("08:00–08:45")');
    await wait('document.querySelector(".chat-turn")?.innerText.includes("Mac")');
    const [row] = messages.values();
    assert.equal(row.binding_id, binding.id);
    row.status = 'completed'; row.reply = '已记录';
    row.links = [{label:'查看今日',href:'/dashboard'}];
    await goto('/conversation');
    await wait('document.querySelector(".chat-reply a") && document.querySelector("textarea").value===""');
    assert.equal(await ev('document.querySelector(".chat-reply a").getAttribute("href")'), row.links[0].href);
    assert.equal(sending, 1, 'Refresh or receipt recovery sent another command');
    await layout(390, 844); await screenshot('codex-receipt-mobile');
    await openToday('.chat-today');
    await type('textarea', '给原聊天的草稿');
    bind(threads[1]); // Another device switched the account binding while this tab was open.
    await click('.chat-send');
    await wait('document.querySelector(".chat-binding-name")?.innerText.includes("周复盘")');
    assert.equal(sending, 1);
    assert.equal(legacyWrites, 0, 'The bound message was also executed by the built-in journal chat');
    assert.equal(await ev('document.querySelector("textarea").value'), '');
    archived = true; await check();
    await wait('document.querySelector(".chat-binding-status")?.dataset.online==="false"');
    await click('.chat-binding-trigger');
    await wait('document.querySelector("dialog select")?.options.length===2');
    await select(0, project.id);
    await wait('document.querySelectorAll("dialog select")[1]?.options.length===3');
    await select(1, threads[0].id); archived = false;
    await click('.chat-bind-save');
    await wait('document.querySelector(".chat-binding-name")?.innerText.includes("日常记录") && document.querySelector("textarea")?.value==="给原聊天的草稿"');
    assert.equal(sending, 1, 'Returning to a chat should only restore the draft');
    proxyUnavailable = true; await click('.chat-send');
    await wait('document.querySelector("textarea")?.readOnly && /same message|同一条消息/.test(document.querySelector(".chat-notice")?.innerText)');
    const latest = Array.from(messages.values()).pop();
    assert.equal(latest.text, '给原聊天的草稿');
    latest.status = 'completed'; latest.reply = 'Recovered the original reply';
    await goto('/conversation');
    await wait('document.body.innerText.includes("Recovered the original reply") && document.querySelector("textarea").value === ""');
    assert.equal(sending, 2, 'An untyped proxy 503 must recover the original turn');
    desktop.set(threads[0].id, [
      {role:'user', text:'补录昨天的阅读', turn_id:'backfill', client_message_id:null},
      {role:'assistant', text:'已记录', turn_id:'backfill', client_message_id:null, links:row.links},
    ]);
    await goto('/conversation');
    await wait('document.querySelector("article:not([id]) .chat-today")');
    await openToday('article:not([id]) .chat-today');
    await type('textarea', 'Main chat draft');
    desktop.set(threads[1].id, [{role:'user', text:'Desktop-only question', turn_id:'original', client_message_id:null}]);
    await click('.chat-binding-trigger');
    await wait('document.querySelector("dialog select")?.options.length===2');
    await select(0, project.id);
    await wait('document.querySelectorAll("dialog select")[1]?.options.length===3');
    await select(1, threads[1].id);
    await click('.chat-open-temporary');
    await wait('document.body.innerText.includes("Desktop-only question") && document.querySelector("textarea")?.value === ""');
    assert.equal(binding.thread_id, threads[0].id);
    await type('textarea', 'Temporary reply');
    await click('.chat-send');
    await wait('document.querySelector(".chat-turn:last-of-type")?.innerText.includes("Temporary reply")');
    assert.equal(Array.from(messages.values()).at(-1).target.thread_id, threads[1].id);
    await goto('/conversation');
    await wait('document.querySelector("textarea")?.value === "Main chat draft"');
    assert.ok(!(await ev('document.body.innerText')).includes('Desktop-only question'));
    assert.deepEqual(interceptFailure, []);
    console.log('PASS mobile Codex picker, pinned destination, offline draft, explicit send, lost receipt recovery, today and backfill receipt navigation, and stale-device conflict');
  } finally { await c('Fetch.disable'); intercept(null); }
};
