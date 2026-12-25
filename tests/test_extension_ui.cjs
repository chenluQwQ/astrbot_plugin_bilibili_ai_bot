// Run with: node --test tests/test_extension_ui.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function loadUI() {
  const nodes = new Map();
  const node = () => ({
    innerHTML: '', dataset: {}, attributes: new Map(),
    classList: { add() {}, remove() {}, toggle() {} },
    setAttribute(key, value) { this.attributes.set(key, value); },
    removeAttribute(key) { this.attributes.delete(key); },
    querySelectorAll() { return []; }, querySelector() { return null; },
    focus() {}, style: { setProperty() {} },
  });
  const document = {
    body: node(), documentElement: node(),
    querySelector(selector) {
      if (!nodes.has(selector)) nodes.set(selector, node());
      return nodes.get(selector);
    },
  };
  const context = vm.createContext({
    document, window: { AstrBotPluginPage: {}, scrollTo() {} },
    location: { search: '', href: 'http://localhost/' },
    URL, URLSearchParams, structuredClone, console, setTimeout, clearTimeout,
    requestAnimationFrame(callback) { callback(); },
  });
  const file = path.join(__dirname, '../pages/bilibot/app.js');
  const source = fs.readFileSync(file, 'utf8')
    .replace(/^import .*;$/m, 'const icon = () => "";')
    .replaceAll('import.meta.url', '"http://localhost/app.js"')
    .replace(/\ninit\(\);\s*$/, '\n');
  vm.runInContext(source, context, { filename: file });
  vm.runInContext(`
    renderSidebar = () => {};
    refreshPageData = async () => {};
    renderCurrentPage = () => { content.innerHTML = 'HOST'; };
    updateSaveDock = () => {};
    closeMobileNav = () => {};
  `, context);
  return { context, nodes, api: vm.runInContext('({state, loadBase, loadExtensionPage, leaveExtension, renderExtensionPage})', context) };
}

test('slow extension discovery does not block the base control panel', async () => {
  const { context, api } = loadUI();
  let resolveExtensions;
  context.extensionDiscoveryResult = new Promise(resolve => { resolveExtensions = resolve; });
  vm.runInContext('apiGet = async (path) => path === "extensions" ? extensionDiscoveryResult : {};', context);
  let timer;
  try {
    await Promise.race([
      api.loadBase(),
      new Promise((_, reject) => { timer = setTimeout(() => reject(new Error('base panel blocked')), 250); }),
    ]);
  } finally {
    clearTimeout(timer);
    resolveExtensions([]);
  }
});

test('a late extension failure cannot replace the host page after leaving', async () => {
  const { context, api, nodes } = loadUI();
  let rejectPage;
  context.pageResult = new Promise((_, reject) => { rejectPage = reject; });
  vm.runInContext('apiGet = () => pageResult;', context);
  Object.assign(api.state, { mode: 'extension', activeExtensionId: 'creator', extensions: [{ id: 'creator' }] });
  const pending = api.loadExtensionPage('creator', 'dashboard', true);
  api.leaveExtension();
  rejectPage(new Error('extension failed'));
  await pending;
  assert.equal(nodes.get('#content').innerHTML, 'HOST');
  assert.equal(api.state.mode, 'host');
  assert.equal(api.state.extensionLoading, false);
  assert.equal(nodes.get('#content').attributes.has('aria-busy'), false);
});

test('extension text is escaped before rendering HTML', () => {
  const { api } = loadUI();
  const html = api.renderExtensionPage({
    schema: 'bilibot-schema-v1',
    components: [{ type: 'creator-page-intro', title: '<img src=x onerror=alert(1)>', description: '<script>alert(1)</script>' }],
  });
  assert.ok(!html.includes('<img src=x'));
  assert.ok(!html.includes('<script>'));
  assert.ok(html.includes('&lt;img'));
});

test('an action finishing after leaving cannot start another extension page load', async () => {
  const { context, api, nodes } = loadUI();
  vm.runInContext('apiGet = () => { throw new Error("unexpected extension request"); };', context);
  nodes.get('#content').innerHTML = 'HOST';
  await api.loadExtensionPage('creator', 'dashboard');
  assert.equal(nodes.get('#content').innerHTML, 'HOST');
  assert.equal(nodes.get('#content').attributes.has('aria-busy'), false);
});

test('learned memes and waiting words are shown, escaped, and say why nothing is learned', () => {
  const { context, api } = loadUI();
  const render = () => vm.runInContext('renderMemes()', context);
  api.state.config = { ENABLE_MEME_LEARNING: true };
  api.state.memes = { blocked: '', last_run: '2026-12-20 03:00', keep_days: 60, pending: [{ word: '<i>生词</i>', seen: '"原话"' }], memes: [
    { word: '<b>梗</b>', meaning: '意思', origin: '出处', seen: '原话', learned_at: '2026-12-20', last_seen: '2026-12-21' },
  ] };
  const html = render();
  assert.match(html, /1 个/);
  assert.match(html, /&lt;b&gt;梗/);
  assert.doesNotMatch(html, /<b>梗|<i>生词/);
  assert.match(html, /今晚要查/);
  api.state.config = {};
  api.state.memes = { blocked: '学梗没开', memes: [] };
  assert.match(render(), /没开/);
  assert.match(render(), /还没学会哪个/);
  api.state.draft = { ENABLE_MEME_LEARNING: true };
  api.state.dirtyKeys = new Set(['ENABLE_MEME_LEARNING']);
  assert.match(render(), /保存后开始学/);
  api.state.dirtyKeys = new Set();
  api.state.memes = { blocked: '联网搜索没配好', memes: [] };
  assert.match(render(), /data-action="open-web-search"/);
  api.state.memes = { error: '<i>x</i>' };
  assert.match(render(), /读取失败：&lt;i&gt;x/);
});

test('recent taste shows scores and words, escaped, and explains empty or failed reads', () => {
  const { context, api } = loadUI();
  const render = () => vm.runInContext('renderRecentTaste()', context);
  api.state.interest = { window_days: 7, watched: 4, scored: 3, partitions: [{ name: '<b>动画</b>', count: 2, average: 8.5 }], ups: [],
    signals: [{ type: '人物', value: '<i>灯塔</i>', tendency: 'like', count: 2 }], settled: [{ type: '主题', value: '海', polarity: 'fatigue', stage: 'stable' }], searched: [{ word: '潮汐', count: 2 }] };
  const html = render();
  assert.match(html, /看了 4 个视频，给 3 个打了分/);
  assert.match(html, /width:85%/);
  assert.match(html, /&lt;b&gt;动画/);
  assert.doesNotMatch(html, /<b>动画|<i>灯塔/);
  assert.match(html, /看腻了 · 主题 · 一直这样/);
  api.state.interest = {};
  assert.match(render(), /还没看过视频/);
  api.state.interest = { error: '<i>x</i>' };
  assert.match(render(), /没读出来：&lt;i&gt;x/);
});

test('overview lists what was done today, newest first, escaped and without deleted posts', () => {
  const { context, api } = loadUI();
  const render = () => vm.runInContext('renderTodayBrief()', context);
  api.state.overviewToday = {};
  assert.match(render(), /今天还没做什么/);
  api.state.overviewToday = {
    videos: [{ time: '10:12', title: '<b>潮汐</b>', score: 8 }],
    bangumi: [{ time: '12:10', title: '番', ep_index: '3', score: 7 }],
    comments: [
      { time: '15:31', kind: 'reply', to_user: '<i>A</i>', text: '删掉的', delete_state: 'succeeded' },
      { time: '16:02', kind: 'reply', to_user: '<i>B</i>', text: '下次一起看', result: 'unknown' },
    ],
    dynamics: [{ time: '16:30', text: '<script>动态' }],
  };
  const html = render();
  assert.doesNotMatch(html, /<b>潮汐|<i>B|<script>|删掉的/);
  assert.match(html, /不确定发没发/);
  const order = ['16:30', '16:02', '12:10', '10:12'].map((time) => html.indexOf(time));
  assert.ok(order.every((at, index) => at > 0 && (index === 0 || at > order[index - 1])));
  api.state.overviewToday = { videos: Array.from({ length: 20 }, (_, i) => ({ time: `10:${10 + i}`, title: 't' })) };
  assert.equal(render().split('<li>').length - 1, 9);
});

test('every kind of activity has its own color in the stylesheet', () => {
  const { context } = loadUI();
  const css = fs.readFileSync(path.join(__dirname, '../pages/bilibot/styles.css'), 'utf8');
  const kinds = vm.runInContext('[...Object.keys(EVENT_STYLES), ...AUTONOMY_CAPABILITIES.map((item) => item.tone), "comment"].join(" ")', context);
  for (const kind of new Set(kinds.split(' '))) assert.ok(css.includes(`.tone-${kind} { --c:`), kind);
  assert.equal(vm.runInContext('toneOf("没见过的")', context), 'tone-proactive');
});
