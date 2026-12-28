// What the main window says when Looper is not connected.
// Runs the real App.tsx with small stand-ins for React's hooks and the voice
// client, so clicks can be driven without a browser.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const Module = require('node:module');

const filename = path.resolve(__dirname, '../../src/App.tsx');
const FAIL = 'OPENAI_API_KEY is missing in .env.local';

async function openApp() {
  const { build } = await import('rolldown');
  const { output } = await build({
    input: filename,
    external: (id) => id !== filename,
    output: { format: 'cjs' },
    write: false,
  });
  const slots = [];
  let next = 0;
  const useState = (initial) => {
    const i = next++;
    if (!(i in slots)) slots[i] = initial;
    return [slots[i], (v) => { slots[i] = typeof v === 'function' ? v(slots[i]) : v; }];
  };
  const useRef = (initial) => useState({ current: initial })[0];
  const jsx = (type, props) => ({ type, props });
  const sent = [];
  let callbacks;
  class LooperRealtimeClient {
    constructor(cb) { callbacks = cb; }
    async connect() {}
    sendText(text) { sent.push(text); }
  }
  const stubs = (id) => {
    if (id === 'react') return { useState, useRef };
    if (id === 'react/jsx-runtime') return { jsx, jsxs: jsx, Fragment: 'fragment' };
    if (id.includes('realtime')) return { LooperRealtimeClient, newEntry: (role, text) => ({ role, text }) };
    return new Proxy({}, { get: (_t, name) => String(name) }); // icons and child components
  };
  const mod = new Module(filename, module);
  new Function('require', 'module', 'exports', output[0].code)(stubs, mod, mod.exports);
  const App = mod.exports.default || mod.exports;

  const nodes = () => {
    next = 0;
    const all = [];
    const walk = (n) => {
      if (Array.isArray(n)) n.forEach(walk);
      else if (n != null && typeof n !== 'boolean') { all.push(n); walk(n.props?.children); }
    };
    walk(App());
    return all;
  };
  return {
    sent,
    callbacks: () => callbacks,
    text: () => nodes().filter((n) => typeof n === 'string').join(''),
    input: () => nodes().find((n) => n.type === 'input'),
    click: (label) => nodes().find((n) => n.props?.['aria-label'] === label).props.onClick(),
  };
}

test('a typed message is kept, with a reason, until Looper is connected', async () => {
  const app = await openApp();
  app.click('Type to Looper');
  app.input().props.onChange({ target: { value: 'any cafes open?' } });
  app.click('Send typed prompt');
  assert.equal(app.input()?.props.value, 'any cafes open?');
  assert.match(app.text(), /Connect first: press the microphone button/);

  await app.click('Connect voice');
  app.callbacks().onConnectionState('connecting');
  app.input().props.onKeyDown({ key: 'Enter' });
  assert.equal(app.input()?.props.value, 'any cafes open?');
  assert.match(app.text(), /still connecting/);
  assert.deepEqual(app.sent, []);

  app.callbacks().onConnectionState('connected');
  assert.doesNotMatch(app.text(), /still connecting|Connect first/);
  app.click('Send typed prompt');
  assert.deepEqual(app.sent, ['any cafes open?']);
  assert.equal(app.input(), undefined);
});

test('a failed connection shows its reason without opening the Live Log', async () => {
  const app = await openApp();
  await app.click('Connect voice');
  app.callbacks().onConnectionState('connecting');
  app.callbacks().onConnectionState('error');
  app.callbacks().onStatus(FAIL);
  assert.doesNotMatch(app.text(), /Live Log/);
  assert.ok(app.text().includes(FAIL), app.text());
  // Trying again clears it.
  app.callbacks().onConnectionState('connecting');
  assert.ok(!app.text().includes(FAIL));
});
