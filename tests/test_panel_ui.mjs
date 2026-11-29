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
