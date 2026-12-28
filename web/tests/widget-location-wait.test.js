// The search clock must not run while the browser's location question is open.
// Run: node web/tests/widget-location-wait.test.js (also run by jarvis-sync.test.js, so CI covers it)
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../looper-widget.js'), 'utf8');

function element() {
  return { style: {}, children: [], value: '', appendChild(child) { this.children.push(child); }, focus() {} };
}
const text = node => (node.textContent || '') + node.children.map(text).join('');
const flush = () => new Promise(resolve => setImmediate(resolve));

// Load a fresh widget with a hand-driven clock, then send one search.
function start({ getCurrentPosition, fetch }) {
  const elements = {};
  for (const id of ['looper-toggle', 'looper-panel', 'looper-close', 'looper-chat', 'looper-input', 'looper-send']) elements[id] = element();
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  const urls = [];
  vm.runInNewContext(source, {
    document: { createElement: element, createTextNode: t => ({ textContent: t, children: [] }), body: element(), getElementById: id => elements[id] },
    window: {}, navigator: { geolocation: { getCurrentPosition } }, AbortController, URLSearchParams, URL,
    setTimeout: (fn, ms) => { timers.set(nextId, { fn, at: now + ms }); return nextId++; },
    clearTimeout: id => timers.delete(id),
    fetch: url => { urls.push(String(url)); return fetch(); },
  });
  elements['looper-input'].value = 'cafe';
  elements['looper-send'].onclick();
  return {
    urls,
    input: elements['looper-input'],
    chat: () => text(elements['looper-chat']),
    async tick(ms) {
      await flush();
      now += ms;
      for (const [id, t] of [...timers]) if (t.at <= now) { timers.delete(id); t.fn(); }
      await flush();
    },
  };
}

const answers = async () => ({ ok: true, json: async () => ({ message: 'Found it', results: [] }) });

async function run(ok) {
  let allow;
  let w = start({ getCurrentPosition: yes => { allow = yes; }, fetch: answers });
  await w.tick(20000);
  ok('widget: 20 s on the location question is not a connection error', !/trouble connecting/.test(w.chat()), w.chat());
  allow({ coords: { latitude: -33.89, longitude: 151.27 } });
  await w.tick(0);
  ok('widget: answering late still searches with the location', w.urls.length === 1 && /lat=-33.89&lng=151.27/.test(w.urls[0]) && /Found it/.test(w.chat()), JSON.stringify(w.urls));

  w = start({ getCurrentPosition: yes => { allow = yes; }, fetch: answers });
  await w.tick(30000);
  ok('widget: an unanswered question ends in a search without location', w.urls.length === 1 && !/lat=/.test(w.urls[0]) && /Found it/.test(w.chat()) && !w.input.disabled, JSON.stringify(w.urls));
  allow({ coords: { latitude: 1, longitude: 1 } });
  await w.tick(0);
  ok('widget: a very late answer does not search again', w.urls.length === 1, JSON.stringify(w.urls));

  w = start({ getCurrentPosition: () => { throw new Error('blocked'); }, fetch: answers });
  await w.tick(0);
  ok('widget: a location error still searches', w.urls.length === 1 && !w.input.disabled, JSON.stringify(w.urls));

  w = start({ getCurrentPosition: (_yes, no) => no(), fetch: () => new Promise(() => {}) });
  await w.tick(15000);
  ok('widget: a stalled search still stops after 15 s', /trouble connecting/.test(w.chat()) && !w.input.disabled, w.chat());
}

module.exports = { run };

if (require.main === module) {
  let failed = 0;
  run((name, cond, detail) => {
    if (cond) console.log(`ok   - ${name}`);
    else { failed++; console.error(`FAIL - ${name}${detail ? `\n  ${detail}` : ''}`); }
  }).then(() => process.exit(failed ? 1 : 0), e => { console.error(e); process.exit(1); });
}
