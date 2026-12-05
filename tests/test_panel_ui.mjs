import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';

const source = readFileSync(new URL('../dist/app.js', import.meta.url), 'utf8');
const context = vm.createContext({});
vm.runInContext(source.slice(source.indexOf('function warpStatusKey('), source.indexOf('function renderWarp(')), context);
const state = (enabled, connected, checked_at = 100) => ({
  installed: true, registered: true, config: { enabled }, runtime: { connected, checked_at }
});

function sessionHarness(responses) {
  const calls = [];
  const nodes = new Map();
  const dialog = { open: true, description: 'Unsubmitted description', close() { this.open = false; } };
  const context = vm.createContext({
    FormData, lang: 'ru', csrf: 'stale-token', me: {},
    $: selector => {
      if (!nodes.has(selector)) nodes.set(selector, { hidden: false, textContent: '' });
      return nodes.get(selector);
    },
    $$: () => [dialog],
    fetch: async (url, options) => {
      calls.push({url, options});
      const next = responses.shift();
      assert.ok(next, 'Unexpected additional request');
      if (next instanceof Error) throw next;
      return { ok: next.status < 400, status: next.status, json: async () => next.body };
    }
  });
  vm.runInContext(source.slice(source.indexOf('let sessionRefresh='), source.indexOf('function showLogin(')), context);
  return { context, calls, nodes, dialog };
}

test('a stale CSRF token is refreshed and the rejected operation is retried once', async () => {
  const test = sessionHarness([
    { status: 403, body: { code: 'csrf_invalid' } },
    { status: 200, body: { authenticated: true, csrf: 'fresh-token' } },
    { status: 201, body: { created: 1 } }
  ]);
  const options = { method: 'POST', body: '{"description":"draft"}' };
  assert.equal((await test.context.api('clients', options)).created, 1);
  assert.deepEqual(test.calls.map(call => call.url), ['/api/clients', '/api/me', '/api/clients']);
  assert.equal(test.calls[2].options.headers['X-CSRF-Token'], 'fresh-token');
  assert.equal(test.calls[2].options.body, options.body);
  assert.equal(test.dialog.open, true);
});

test('an expired session opens sign-in and keeps the unsent form in memory', async () => {
  const test = sessionHarness([
    { status: 403, body: { code: 'csrf_invalid' } },
    { status: 200, body: { authenticated: false, csrf: 'anonymous-token' } }
  ]);
  await assert.rejects(test.context.api('clients', {method: 'POST', body: '{}'}), /Войдите снова/);
  assert.equal(test.calls.length, 2);
  assert.equal(test.nodes.get('#loginScreen').hidden, false);
  assert.equal(test.nodes.get('#appShell').hidden, true);
  assert.equal(test.dialog.open, false);
  assert.equal(test.dialog.description, 'Unsubmitted description');
  assert.equal(vm.runInContext('resumeDialogs[0]', test.context), test.dialog);
});

test('other forbidden responses and network errors never replay a write', async () => {
  for (const response of [
    { status: 403, body: { error: 'Incorrect current password' } },
    { status: 500, body: { error: 'Internal error' } },
    new Error('Connection interrupted')
  ]) {
    const test = sessionHarness([response]);
    await assert.rejects(test.context.api('clients', { method: 'POST', body: '{}' }));
    assert.equal(test.calls.length, 1);
  }
});

test('repeated token rejection cannot cause an endless retry', async () => {
  const test = sessionHarness([
    { status: 403, body: { code: 'csrf_invalid' } },
    { status: 200, body: { authenticated: true, csrf: 'fresh-token' } },
    { status: 403, body: { code: 'csrf_invalid', error: 'Session expired' } }
  ]);
  await assert.rejects(test.context.api('clients', { method: 'POST', body: '{}' }));
  assert.equal(test.calls.length, 3);
});

test('disabled WARP is red even when the underlying client is connected', () => {
  const key = context.warpStatusKey(state(false, true), 101);
  assert.equal(key, 'warpOff');
  assert.equal(context.warpBadgeClass(key), 'pill status-disabled');
});

test('only enabled, recently checked and connected WARP is green', () => {
  assert.equal(context.warpStatusKey(state(true, true), 101), 'warpOnline');
  assert.equal(context.warpBadgeClass('warpOnline'), 'pill status-online');
  assert.equal(context.warpStatusKey(state(true, false), 101), 'warpBlocked');
  assert.equal(context.warpStatusKey(state(true, true), 190), 'warpStale');
  assert.equal(context.warpStatusKey(state(true, true, 0), 101), 'warpStale');
  assert.equal(context.warpBadgeClass('warpStale'), 'pill status-offline');
});

test('installation and registration are distinguished from a disabled client', () => {
  assert.equal(context.warpStatusKey({ ...state(false, true), installed: false }, 101), 'warpNotInstalled');
  assert.equal(context.warpStatusKey({ ...state(false, true), registered: false }, 101), 'warpUnregistered');
});

test('last seen uses persistent history and keeps unknown clients distinct', () => {
  const context = vm.createContext({
    lang: 'ru',
    clientState: client => client.status,
    t: key => ({online:'В сети',justNow:'только что',minAgo:'мин. назад',hourAgo:'ч. назад',dayAgo:'дн. назад'})[key]
  });
  vm.runInContext(source.slice(source.indexOf('function lastSeenTimestamp('), source.indexOf('function lastSeenDetails(')), context);
  assert.equal(context.lastSeenLabel({last_seen:0,handshake:0,status:'offline'},1000),'Нет данных');
  assert.equal(context.lastSeenLabel({last_seen:400,handshake:0,status:'offline'},1000),'10 минут назад');
  assert.equal(context.lastSeenLabel({last_seen:400,handshake:1000,status:'online'},1000),'Сейчас');
  assert.equal(context.lastSeenTimestamp({handshake:400}),400);
});

test('compact status badges and the dedicated activity column are rendered separately', () => {
  const context = vm.createContext({
    lang: 'en', clientState: client => client.status,
    t: key => ({online:'Online',offline:'Offline',disabled:'Access denied',dayAgo:'d ago'})[key],
    esc: value => String(value),
    date: () => 'Dec 5, 2026, 12:00'
  });
  vm.runInContext(source.slice(source.indexOf('function lastSeenTimestamp('), source.indexOf('function compareClients(')), context);
  const stamp = Math.floor(Date.now()/1000)-86400;
  assert.match(context.clientStatusCell({status:'online',last_seen:stamp}), /status-online/);
  assert.doesNotMatch(context.clientStatusCell({status:'online',last_seen:stamp}), /Last seen/);
  const offline = context.clientStatusCell({status:'offline',last_seen:stamp});
  assert.match(offline, /Offline/);
  assert.doesNotMatch(offline, /activity-time/);
  const history=context.lastSeenDetails({status:'offline',last_seen:stamp});
  assert.match(history, /1 day ago/);
  assert.match(history, /activity-date/);
  assert.match(history, /datetime="/);
  assert.match(context.lastSeenDetails({status:'online',last_seen:stamp}), /activity-current/);
  assert.match(context.clientStatusCell({status:'disabled',last_seen:stamp}), /Access denied/);
});

test('activity changes to a calendar date only after 30 days', () => {
  const context = vm.createContext({
    lang: 'ru',clientState: client => client.status,
    t: key => key,esc: value => String(value),date: () => 'full date'
  });
  vm.runInContext(source.slice(source.indexOf('function lastSeenTimestamp('), source.indexOf('function compareClients(')), context);
  const stamp=Date.UTC(2026,0,1,12,35)/1000;
  const client={status:'offline',last_seen:stamp};
  for (const days of [1,29,30])
    assert.match(context.lastSeenLabel(client,stamp+days*86400), /назад$/);
  const calendar=new Intl.DateTimeFormat('ru',{day:'2-digit',month:'2-digit',year:'numeric'}).format(stamp*1000);
  for (const seconds of [30*86400+1,31*86400,33*86400,366*86400]) {
    assert.equal(context.lastSeenLabel(client,stamp+seconds), calendar);
    const markup=context.lastSeenDetails(client,stamp+seconds);
    assert.equal(markup.split(calendar).length-1,1);
    assert.match(markup, /class="activity-date">\d{2}:\d{2}</);
  }
  assert.equal(context.lastSeenLabel({...client,status:'online'},stamp+366*86400),'Сейчас');
});
