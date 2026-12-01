import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import { fileURLToPath } from "node:url";

import {
  buildPinyinIndex,
  damerauWithinOne,
  highlightText,
  searchItems,
} from "../pages/bilibot/search-engine.js";
import {
  auditIndexCoverage,
  buildSearchIndex,
} from "../pages/bilibot/search-index.js";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(__dirname, "..");
const SCHEMA = JSON.parse(fs.readFileSync(path.join(ROOT, "_conf_schema.json"), "utf8"));
const APP_JS = fs.readFileSync(path.join(ROOT, "pages", "bilibot", "app.js"), "utf8");
const INDEX_HTML = fs.readFileSync(path.join(ROOT, "pages", "bilibot", "index.html"), "utf8");

function extractConst(source, startMarker, endMarker) {
  const start = source.indexOf(startMarker);
  assert.notEqual(start, -1, `Missing marker: ${startMarker}`);
  const end = source.indexOf(endMarker, start);
  assert.notEqual(end, -1, `Missing end marker: ${endMarker}`);
  return source.slice(start, end);
}

function loadAppMetadata() {
  const snippet = [
    extractConst(APP_JS, "const NAV_ITEMS =", "const PAGE_KEYS ="),
    extractConst(APP_JS, "const PAGE_KEYS =", "const SCHEDULE_REGEN_KEYS ="),
    extractConst(APP_JS, "const UI_HIDDEN =", "function isShownKey"),
    extractConst(APP_JS, "const ADVANCED_KEYS =", "// 管理页合并掉的项"),
    extractConst(APP_JS, "const OPTION_LABELS =", "// 管理页里的说明换成人话"),
    extractConst(APP_JS, "const UI_COPY =", "// schema 的 condition"),
    extractConst(APP_JS, "const AUTONOMY_CAPABILITIES =", "function activityLabel"),
    extractConst(APP_JS, "const BASIC_GROUP_ORDER =", "// 基础设置页只放"),
    extractConst(APP_JS, "const ALL_CONFIG_GROUPS =", "const ALL_CONFIG_GROUP_ICONS"),
    "({ NAV_ITEMS, PAGE_KEYS, UI_HIDDEN, ADVANCED_KEYS, OPTION_LABELS, UI_COPY, AUTONOMY_CAPABILITIES, BASIC_GROUP_ORDER, ALL_CONFIG_GROUPS })",
  ].join("\n");
  return vm.runInNewContext(snippet, {});
}

const META = loadAppMetadata();

function makeLiveIndex(overrides = {}) {
  const values = {
    ENABLE_PROACTIVE: true,
    ENABLE_COMPANION_BRIDGE: false,
    LLM_PROVIDER_ID: "default",
    PROXY_URL: "http://secret-user:secret-pass@127.0.0.1:7890",
    IMAGE_GEN_API_KEY: "sk-super-secret-token",
    BILI_SHARE_PRIVATE_STOP_EVENT: "auto",
    ...(overrides.values || {}),
  };
  return buildSearchIndex({
    navItems: META.NAV_ITEMS,
    autonomyCapabilities: META.AUTONOMY_CAPABILITIES,
    pageKeys: META.PAGE_KEYS,
    basicGroupOrder: META.BASIC_GROUP_ORDER,
    allConfigGroups: META.ALL_CONFIG_GROUPS,
    schema: SCHEMA,
    uiHidden: META.UI_HIDDEN,
    uiCopy: META.UI_COPY,
    optionLabels: META.OPTION_LABELS,
    currentValue: (key) => (key in values ? values[key] : SCHEMA[key]?.default),
    dirtyKeys: new Set(overrides.dirtyKeys || []),
    advancedKeys: META.ADVANCED_KEYS,
    extensions: overrides.extensions || [],
    today: overrides.today || { videos: [] },
  });
}

test("Single-source-of-truth coverage: all 9 pages, 8 drawers, and 100% of live schema keys", () => {
  assert.equal(META.NAV_ITEMS.length, 9);
  assert.equal(META.AUTONOMY_CAPABILITIES.length, 8);
  const index = makeLiveIndex();
  const audit = auditIndexCoverage({
    indexItems: index,
    navItems: META.NAV_ITEMS,
    autonomyCapabilities: META.AUTONOMY_CAPABILITIES,
    schema: SCHEMA,
    uiHidden: META.UI_HIDDEN,
  });
  assert.equal(audit.ok, true, JSON.stringify(audit));
  assert.deepEqual([...audit.missingPages], []);
  assert.deepEqual([...audit.missingDrawers], []);
  assert.deepEqual([...audit.missingConfigs], []);
  assert.ok(audit.totalIndexed > 180, `Expected >180 indexed items, got ${audit.totalIndexed}`);
});

test("Layer 1: Exact, prefix, key, and substring matches rank highest", () => {
  const index = makeLiveIndex();

  const stopEventHits = searchItems(index, "BILI_SHARE_PRIVATE_STOP_EVENT");
  assert.equal(stopEventHits[0]?.item.id, "config:BILI_SHARE_PRIVATE_STOP_EVENT");
  assert.equal(stopEventHits[0]?.item.target.page, "interaction");

  const circuitHits = searchItems(index, "LLM_CIRCUIT_FAILURE_THRESHOLD");
  assert.equal(circuitHits[0]?.item.id, "config:LLM_CIRCUIT_FAILURE_THRESHOLD");
  assert.equal(circuitHits[0]?.item.target.page, "basics");

  const drawerHits = searchItems(index, "主动看视频");
  assert.ok(drawerHits.slice(0, 3).some((h) => h.item.id === "drawer:proactive"));
});

test("Layer 2: Beginner Chinese synonyms cover re-evaluation, circuit breaker, and companion bridge features", () => {
  const index = makeLiveIndex({
    today: {
      videos: [{ bvid: "BV1fail00001", failed: true, can_reevaluate: true }],
    },
  });

  // Re-evaluate failed videos & circuit breaker synonyms
  const reevalHits = searchItems(index, "评价失败");
  assert.ok(
    reevalHits.slice(0, 5).some((h) => h.item.id === "action:reevaluate-day-videos"),
    "Expected reevaluate action in top 5 for 评价失败",
  );
  const reevalItem = reevalHits.find((h) => h.item.id === "action:reevaluate-day-videos")?.item;
  assert.equal(reevalItem?.badge, "1 个待重评");

  const circuitSynHits = searchItems(index, "模型容灾");
  assert.ok(
    circuitSynHits.slice(0, 6).some((h) => h.item.key === "LLM_CIRCUIT_FAILURE_THRESHOLD"),
    "Expected circuit threshold config for 模型容灾",
  );

  // Companion ecosystem bridge & private share stop_event synonyms
  const bridgeHits = searchItems(index, "陪伴联动");
  assert.ok(
    bridgeHits.slice(0, 5).some((h) => h.item.key === "ENABLE_COMPANION_BRIDGE"),
    "Expected ENABLE_COMPANION_BRIDGE for 陪伴联动",
  );

  const restHits = searchItems(index, "跟随陪伴作息");
  assert.ok(
    restHits.slice(0, 5).some((h) => h.item.key === "COMPANION_FOLLOW_REST_SCHEDULE"),
    "Expected COMPANION_FOLLOW_REST_SCHEDULE for 跟随陪伴作息",
  );

  const stopHits = searchItems(index, "私聊B站链接不截断");
  assert.ok(
    stopHits.slice(0, 5).some((h) => h.item.key === "BILI_SHARE_PRIVATE_STOP_EVENT"),
    "Expected BILI_SHARE_PRIVATE_STOP_EVENT for 私聊B站链接不截断",
  );

  const memHits = searchItems(index, "同步B站经历到长期记忆");
  assert.ok(
    memHits.slice(0, 5).some((h) => h.item.key === "COMPANION_SYNC_MEMORY"),
    "Expected COMPANION_SYNC_MEMORY for 同步B站经历到长期记忆",
  );

  const naiHits = searchItems(index, "动态配图委托NAI");
  assert.ok(
    naiHits.slice(0, 5).some((h) => h.item.key === "COMPANION_DELEGATE_IMAGE_GEN"),
    "Expected COMPANION_DELEGATE_IMAGE_GEN for 动态配图委托NAI",
  );
});

test("Layer 3: CJK 2-gram soft recall handles paraphrased Chinese queries", () => {
  const index = makeLiveIndex();
  const hits = searchItems(index, "失败视频重评");
  assert.ok(
    hits.slice(0, 5).some((h) => h.item.id === "action:reevaluate-day-videos"),
    "Expected soft bigram match for 失败视频重评",
  );
});

test("Layer 4: Built-in Pinyin engine supports full pinyin, initials, polyphones, and ü/v", () => {
  const py = buildPinyinIndex("重新评价");
  assert.ok(py.fullCompact.includes("chongxinpingjia") || py.altFullCompact.includes("chongxinpingjia"));
  assert.ok(py.initials.includes("cxpj") || py.altInitials.includes("cxpj"));

  const index = makeLiveIndex();
  assert.ok(searchItems(index, "zhudong").slice(0, 8).some((h) => h.item.id === "drawer:proactive"));
  assert.ok(searchItems(index, "zdksp").slice(0, 6).some((h) => h.item.id === "drawer:proactive"));
  assert.ok(searchItems(index, "peiban").slice(0, 6).some((h) => h.item.key === "ENABLE_COMPANION_BRIDGE"));
  assert.ok(searchItems(index, "chongping").slice(0, 6).some((h) => h.item.id === "action:reevaluate-day-videos"));
  assert.ok(searchItems(index, "saoma").slice(0, 6).some((h) => h.item.id === "action:scan-qr" || h.item.id === "page:account"));
  assert.ok(searchItems(index, "fanju").slice(0, 6).some((h) => h.item.id === "drawer:bangumi"));
  assert.ok(searchItems(index, "guolv").length > 0, "Expected v/u normalized pinyin guolv to match 过滤");
});

test("Layer 5: Damerau-Levenshtein <= 1 typo tolerance and key subsequence recall", () => {
  assert.equal(damerauWithinOne("peibna", "peiban"), 1);
  assert.equal(damerauWithinOne("proactiv", "proactive"), 1);
  assert.equal(damerauWithinOne("abc", "xyz"), 2);

  const index = makeLiveIndex();
  const typoHits = searchItems(index, "peibna");
  assert.ok(
    typoHits.slice(0, 8).some((h) => h.item.key === "ENABLE_COMPANION_BRIDGE" || h.item.id === "action:companion-bridge"),
    "Expected typo peibna to recall companion bridge",
  );

  const subseqHits = searchItems(index, "bspse");
  assert.ok(
    subseqHits.slice(0, 10).some((h) => h.item.key === "BILI_SHARE_PRIVATE_STOP_EVENT"),
    "Expected key initials subsequence bspse to recall BILI_SHARE_PRIVATE_STOP_EVENT",
  );
});

test("XSS-safe highlighting and secret value redaction", () => {
  const html = highlightText('<img src=x onerror=alert(1)> 主动看视频', "主动");
  assert.ok(!html.includes("<img"), "Raw HTML tag must be escaped");
  assert.ok(html.includes("&lt;img src=x onerror=alert(1)&gt;"));
  assert.ok(html.includes('<mark class="gs-mark">主动</mark>'));

  const index = makeLiveIndex();
  const proxyItem = index.find((item) => item.key === "PROXY_URL");
  const apiKeyItem = index.find((item) => item.key === "IMAGE_GEN_API_KEY");
  assert.equal(proxyItem?.badge, "已填写");
  assert.equal(apiKeyItem?.badge, "已填写");
  assert.ok(!JSON.stringify(index).includes("secret-pass"));
  assert.ok(!JSON.stringify(index).includes("sk-super-secret-token"));
});

test("Dynamic extension workspaces are indexed automatically", () => {
  const index = makeLiveIndex({
    extensions: [
      {
        id: "creator-studio",
        name: "创作实验室",
        short_name: "Creator",
        description: "独立扩展工作台",
        navigation: [{ page: "dashboard", title: "数据看板", icon: "star" }],
      },
    ],
  });
  const hits = searchItems(index, "创作实验室", { category: "extension" });
  assert.ok(hits.length >= 1);
  assert.equal(hits[0].item.target.type, "extension");
  assert.equal(hits[0].item.target.extensionId, "creator-studio");
});

test("IME re-render fix and Ctrl+K command palette wiring in app.js & index.html", () => {
  // IME fix: compositionstart / compositionend + in-place region updates (no full content.innerHTML wipe)
  assert.ok(APP_JS.includes("compositionstart"));
  assert.ok(APP_JS.includes("compositionend"));
  assert.ok(APP_JS.includes("event.isComposing"));
  assert.ok(APP_JS.includes("#basics-results-region"));
  assert.ok(APP_JS.includes("#allconfig-results-region"));
  assert.ok(!APP_JS.includes("content.innerHTML = renderBasics()"), "Must not replace entire content DOM during basics search");
  assert.ok(!APP_JS.includes("content.innerHTML = renderAllConfig()"), "Must not replace entire content DOM during allconfig search");

  // Palette wiring, conditional spotlight, region re-binding, Esc & standalone guard
  assert.ok(INDEX_HTML.includes('id="search-modal-root"'));
  assert.ok(INDEX_HTML.includes('id="mobile-search"'));
  assert.ok(APP_JS.includes('id="global-search-modal"'));
  assert.ok(APP_JS.includes("is-search-spotlight"));
  assert.ok(APP_JS.includes("openAutonomyDrawer"));
  assert.ok(APP_JS.includes('keyLower === "k"'));
  assert.ok(APP_JS.includes("function bindConfigRegion("));
  assert.ok(APP_JS.includes("bindTimeLists("));
  assert.ok(APP_JS.includes("hiddenReason([key])"));
  assert.ok(APP_JS.includes("!fieldConditionMet(key) || el?.hidden"));
  assert.ok(APP_JS.includes('event.key === "Escape" && state.globalSearchOpen && !event.isComposing'));
  assert.ok(APP_JS.includes("if (!searchModalRoot || state.standalone) return;"));
});
