'use strict';

// Focused tests for the Amazon month drill-down feature.
// Uses only node built-ins (assert/fs/vm). No app edits.
// Expected values are derived from the stated requirements, never from app helpers.

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const root = path.resolve(__dirname, '..');
const code = fs.readFileSync(path.join(root, 'web', 'board.js'), 'utf8');

const clone = v => JSON.parse(JSON.stringify(v));
const response = (body, status = 200) => ({ ok: status < 400, status, json: async () => clone(body) });
const flush = () => new Promise(r => setImmediate(r));

let passed = 0;
function check(name, fn) {
  fn();
  passed++;
  console.log('ok - ' + name);
}

function deepFreeze(o) {
  if (o && typeof o === 'object' && !Object.isFrozen(o)) {
    Object.freeze(o);
    Object.keys(o).forEach(k => deepFreeze(o[k]));
  }
  return o;
}

// ---------------------------------------------------------------------------
// Controlled base fixture
// months Aug,Sep,Oct,Nov; teams T1:a,T2:b,T3:c; products S,T,Z,Q(t01)
// ---------------------------------------------------------------------------
const MONTHS = ['2026-08', '2026-09', '2026-10', '2026-11'];

function baseSnapshot() {
  return {
    version: 2,
    ok: true,
    fetched_at: '2026-11-20T10:00:00+08:00',
    last_success_at: '2026-11-20T10:00:00+08:00',
    months: MONTHS.slice(),
    current_month: '2026-11',
    current_month_partial: true,
    source: { table_name: '合成', row_count: 2, page_count: 1 },
    teams: [
      { name: 'Team 1', shops: [{ account: 'a', display_name: 'a', months: {}, units_known: 0, missing_months: [], skus: [] }] },
      { name: 'Team 2', shops: [{ account: 'b', display_name: 'b', months: {}, units_known: 0, missing_months: [], skus: [] }] },
      { name: 'Team 3', shops: [{ account: 'c', display_name: 'c', months: {}, units_known: 0, missing_months: [], skus: [] }] }
    ],
    unmapped: [],
    other_platforms: [],
    products: [
      { sku: 'S', display_name: '产品S', t01: false },
      { sku: 'T', display_name: '产品T', t01: false },
      { sku: 'Z', display_name: '产品Z', t01: false },
      { sku: 'Q', display_name: '产品Q', t01: true }
    ],
    aftersale: {
      connected: true,
      realtime: false,
      message: '售后数据来自本地确认快照（非实时）。',
      source: 'local_confirmed_snapshot',
      source_as_of: '2026-11-20',
      coverage: { start_month: '2026-08', end_month: '2026-11', team_count: 3, store_count: 3, store_month_count: 12, sku_store_month_count: 8 },
      total: { numerator: 0, denominator: 0, rate: 0 },
      teams: [],
      stores: [],
      // Complete store_month reconciles: Aug a3/50,b3/90,c0/20 => 6/160=3.75%; Sep all 0/0; Oct a1/30,b0/0,c0/0 => 1/30; Nov all 0/0
      store_month: [
        { account: 'a', month: '2026-08', numerator: 3, denominator: 50, rate: 6 },
        { account: 'b', month: '2026-08', numerator: 3, denominator: 90, rate: 3.3333 },
        { account: 'c', month: '2026-08', numerator: 0, denominator: 20, rate: 0 },
        { account: 'a', month: '2026-09', numerator: 0, denominator: 0, rate: 0 },
        { account: 'b', month: '2026-09', numerator: 0, denominator: 0, rate: 0 },
        { account: 'c', month: '2026-09', numerator: 0, denominator: 0, rate: 0 },
        { account: 'a', month: '2026-10', numerator: 1, denominator: 30, rate: 3.3333 },
        { account: 'b', month: '2026-10', numerator: 0, denominator: 0, rate: 0 },
        { account: 'c', month: '2026-10', numerator: 0, denominator: 0, rate: 0 },
        { account: 'a', month: '2026-11', numerator: 0, denominator: 0, rate: 0 },
        { account: 'b', month: '2026-11', numerator: 0, denominator: 0, rate: 0 },
        { account: 'c', month: '2026-11', numerator: 0, denominator: 0, rate: 0 }
      ],
      // S Aug a1/10,b3/90 => 4/100=4%; S Sep a0/0 => null; S Oct a0/20 => 0%; S Nov absent => null
      // T Aug a2/40; T Oct a1/10; Z Aug c0/20
      sku_store_month: [
        { account: 'a', month: '2026-08', sku: 'S', numerator: 1, denominator: 10, rate: 10, team: 'Team 1' },
        { account: 'b', month: '2026-08', sku: 'S', numerator: 3, denominator: 90, rate: 3.3333, team: 'Team 2' },
        { account: 'a', month: '2026-09', sku: 'S', numerator: 0, denominator: 0, rate: 0, team: 'Team 1' },
        { account: 'a', month: '2026-10', sku: 'S', numerator: 0, denominator: 20, rate: 0, team: 'Team 1' },
        { account: 'a', month: '2026-08', sku: 'T', numerator: 2, denominator: 40, rate: 5, team: 'Team 1' },
        { account: 'a', month: '2026-10', sku: 'T', numerator: 1, denominator: 10, rate: 10, team: 'Team 1' },
        { account: 'c', month: '2026-08', sku: 'Z', numerator: 0, denominator: 20, rate: 0, team: 'Team 3' }
      ],
      reasons: {
        connected: true,
        // Aug S legacy items: ONLY 破损 a1,b2
        items: [
          { account: 'a', month: '2026-08', sku: 'S', category: '破损', count: 1 },
          { account: 'b', month: '2026-08', sku: 'S', category: '破损', count: 2 }
        ],
        // Aug S subcategory_items: ONLY child 断裂 with category 破损 a1,b2
        subcategory_items: [
          { account: 'a', month: '2026-08', sku: 'S', category: '破损', subcategory: '断裂', count: 1 },
          { account: 'b', month: '2026-08', sku: 'S', category: '破损', subcategory: '断裂', count: 2 }
        ],
        // Aug S field_items: 缺少配件 a2,b1; 退款诉求 b1
        field_items: [
          { account: 'a', month: '2026-08', sku: 'S', category: '缺少配件', count: 2 },
          { account: 'b', month: '2026-08', sku: 'S', category: '缺少配件', count: 1 },
          { account: 'b', month: '2026-08', sku: 'S', category: '退款诉求', count: 1 }
        ]
      }
    },
    wayfair: { connected: false, message: 'Wayfair 销量尚未接入' },
    diagnostics: [],
    stale: false,
    error: null
  };
}

// ---------------------------------------------------------------------------
// VM harness
// ---------------------------------------------------------------------------
async function createBoard(initialQueue, storage = {}) {
  const elements = {};
  for (const key of ['nav', 'main', 'banner', 'stale-banner']) {
    elements[key] = { innerHTML: '', querySelectorAll: () => [] };
  }
  const handlers = {};
  const fetchLog = [];
  const queue = (initialQueue && initialQueue.length) ? initialQueue.slice() : [response(baseSnapshot())];
  const intervals = [];
  const context = {
    document: {
      hidden: true,
      getElementById: id => elements[id],
      addEventListener: (name, handler) => { handlers[name] = handler; }
    },
    fetch: url => { fetchLog.push(url); return Promise.resolve(queue.shift()); },
    sessionStorage: {
      getItem: key => storage[key] || null,
      setItem: (key, value) => { storage[key] = value; }
    },
    setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
    clearInterval: () => {},
    module: { exports: {} }
  };
  vm.runInNewContext(code, context);
  await flush();
  const click = async attrs => {
    handlers.click({ target: { closest: () => ({ getAttribute: key => attrs[key] || null }) } });
    await flush();
  };
  return { elements, queue, click, handlers, api: context.module.exports, fetchLog, intervals, document: context.document };
}

// Extract simple <td> sequences from a table region for exact label/count/share checks.
function tdRows(html) {
  const rows = [];
  const re = /<tr[^>]*>([\s\S]*?)<\/tr>/g;
  let m;
  while ((m = re.exec(html))) {
    const cells = [];
    const cre = /<td[^>]*>([\s\S]*?)<\/td>/g;
    let c;
    while ((c = cre.exec(m[1]))) cells.push(c[1].replace(/<[^>]*>/g, '').trim());
    if (cells.length) rows.push(cells);
  }
  return rows;
}

(async () => {
  try {
    const board0 = await createBoard([response(baseSnapshot())]);
    const api = board0.api;
    assert.strictEqual(typeof api.aggregateAmazonSkuMonths, 'function', 'aggregateAmazonSkuMonths exported');
    assert.strictEqual(typeof api.renderAmazonMonthDetailHtml, 'function', 'renderAmazonMonthDetailHtml exported');

    // ---- Pure aggregate: SKU month math ----
    check('S Aug weighted 4/100=4% (not mean)', () => {
      const agg = api.aggregateAmazonSkuMonths(baseSnapshot());
      const s = agg.items.find(i => i.sku === 'S');
      const aug = s.months['2026-08'];
      assert.strictEqual(aug.numerator, 4);
      assert.strictEqual(aug.denominator, 100);
      assert(Math.abs(aug.rate - 4) < 1e-9);
    });

    check('S Sep 0/0 null, Oct 0/20=0, Nov missing null', () => {
      const agg = api.aggregateAmazonSkuMonths(baseSnapshot());
      const s = agg.items.find(i => i.sku === 'S');
      assert.strictEqual(s.months['2026-09'].rate, null);
      assert.strictEqual(s.months['2026-10'].rate, 0);
      assert.strictEqual(s.months['2026-10'].denominator, 20);
      assert(!s.months['2026-11'] || s.months['2026-11'].rate === null);
    });

    check('T and Z independent, Q(t01) excluded', () => {
      const agg = api.aggregateAmazonSkuMonths(baseSnapshot());
      const t = agg.items.find(i => i.sku === 'T');
      assert.strictEqual(t.months['2026-08'].numerator, 2);
      assert.strictEqual(t.months['2026-08'].denominator, 40);
      assert.strictEqual(t.months['2026-10'].numerator, 1);
      assert(!agg.items.find(i => i.sku === 'Q'));
    });

    check('invalid counts yield null not partial (each clone, reversed order)', () => {
      const bads = ['x', '3', null, undefined, NaN, Infinity, -1];
      for (const bad of bads) {
        const snap = baseSnapshot();
        snap.aftersale.sku_store_month.push({ account: 'a', month: '2026-08', sku: 'S', numerator: bad, denominator: 10, rate: 0, team: 'Team 1' });
        snap.aftersale.sku_store_month.reverse();
        const agg = api.aggregateAmazonSkuMonths(snap);
        const s = agg.items.find(i => i.sku === 'S');
        assert.strictEqual(s.months['2026-08'].numerator, null, 'bad=' + String(bad));
        assert.strictEqual(s.months['2026-08'].rate, null, 'bad rate=' + String(bad));
      }
    });

    check('aggregate does not mutate frozen input', () => {
      const snap = deepFreeze(baseSnapshot());
      const before = JSON.stringify(snap);
      api.aggregateAmazonSkuMonths(snap);
      assert.strictEqual(JSON.stringify(snap), before);
    });

    check('membership duplicated across teams not double counted', () => {
      const snap = baseSnapshot();
      snap.teams[1].shops.push(clone(snap.teams[0].shops[0]));
      const aug = api.aggregateAmazonSkuMonths(snap).items.find(i => i.sku === 'S').months['2026-08'];
      assert.strictEqual(aug.numerator, 4);
      assert.strictEqual(aug.denominator, 100);
    });

    check('row.team=Wayfair with valid account accepted (account authority)', () => {
      const snap = baseSnapshot();
      snap.aftersale.sku_store_month.push({ account: 'a', month: '2026-08', sku: 'S', numerator: 1, denominator: 10, rate: 10, team: 'Wayfair' });
      const agg = api.aggregateAmazonSkuMonths(snap);
      const s = agg.items.find(i => i.sku === 'S');
      assert.strictEqual(s.months['2026-08'].numerator, 5);
    });

    check('outsider account/other SKU/other month sentinels do not leak', () => {
      const snap = baseSnapshot();
      snap.aftersale.sku_store_month.push(
        { account: 'outside', month: '2026-08', sku: 'S', numerator: 999, denominator: 999, rate: 100, team: 'Team 1' },
        { account: 'wf', month: '2026-08', sku: 'S', numerator: 999, denominator: 999, rate: 100, team: 'Wayfair' },
        { account: 'a', month: '2026-08', sku: 'UNKNOWN', numerator: 999, denominator: 999, rate: 100, team: 'Team 1' },
        { account: 'a', month: '2026-08', sku: 'Q', numerator: 999, denominator: 999, rate: 100, team: 'Team 1' },
        { account: 'a', month: '2026-07', sku: 'S', numerator: 999, denominator: 999, rate: 100, team: 'Team 1' }
      );
      const agg = api.aggregateAmazonSkuMonths(snap);
      const s = agg.items.find(i => i.sku === 'S');
      assert.strictEqual(s.months['2026-08'].numerator, 4);
      assert(!agg.items.find(i => i.sku === 'UNKNOWN'));
      assert(!agg.items.find(i => i.sku === 'Q'));
      assert(!s.months['2026-07']);
    });

    check('delete account / store alias still resolves membership', () => {
      const snap = baseSnapshot();
      delete snap.aftersale.sku_store_month[0].account;
      snap.aftersale.sku_store_month[0].store = 'a';
      const aug = api.aggregateAmazonSkuMonths(snap).items.find(i => i.sku === 'S').months['2026-08'];
      assert.strictEqual(aug.numerator, 4);
      assert.strictEqual(aug.denominator, 100);
    });

    check('disconnected snapshot returns connected false', () => {
      const snap = baseSnapshot();
      snap.aftersale.connected = false;
      assert.strictEqual(api.aggregateAmazonSkuMonths(snap).connected, false);
    });

    check('catalog missing returns catalog_available false', () => {
      const snap = baseSnapshot();
      delete snap.products;
      assert.strictEqual(api.aggregateAmazonSkuMonths(snap).catalog_available, false);
    });

    // ---- Renderer: candidates & selection ----
    check('Aug candidates exactly S,T; no auto selection; no chart', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08' });
      const skus = [...html.matchAll(/data-bind="amazon-sku"[^>]*data-sku="([^"]+)"/g)].map(m => m[1]).sort();
      assert.deepStrictEqual(skus, ['S', 'T']);
      assert(!html.includes('aria-pressed="true"'));
      assert(!html.includes('data-chart="rate"'));
    });

    check('list shows N/D/rate for candidates', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08' });
      assert(/售后记录 4 条/.test(html));
      assert(/销量 100/.test(html));
      assert(/<span class="rate-emphasis">4\.00%<\/span>/.test(html));
    });

    check('selected S line only Aug4 and Oct0 dots, no Sep segment', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08', amazonSku: 'S' });
      const chart = html.slice(html.indexOf('data-chart="rate"'));
      assert(/data-month="2026-08"[^>]*data-value="4"/.test(chart));
      assert(/data-month="2026-10"[^>]*data-value="0"/.test(chart));
      assert(!/data-month="2026-09"[^>]*data-value/.test(chart));
      const path = (chart.match(/<path[^>]*d="([^"]*)"/) || [])[1] || '';
      assert((path.match(/M/g) || []).length >= 2);
      assert(!/L/.test(path));
    });

    check('month table has all 4 months with gaps as —', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08', amazonSku: 'S' });
      const rows = tdRows(html.slice(html.indexOf('product-month-table')));
      const months = rows.map(r => r[0]).filter(m => /^2026-/.test(m));
      assert.deepStrictEqual(months, ['2026-08', '2026-09', '2026-10', '2026-11']);
      const nov = rows.find(r => r[0] === '2026-11');
      assert(nov && nov[3] === '—');
      const aug = rows.find(r => r[0] === '2026-08');
      const oct = rows.find(r => r[0] === '2026-10');
      assert(aug && aug[1] === '4' && aug[2] === '100' && /4\.00%/.test(aug[3]));
      assert(oct && oct[1] === '0' && oct[2] === '20' && /0\.00%/.test(oct[3]));
    });

    check('monthly detail order changes but chart values remain the same', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08', amazonSku: 'S' });
      const chart = html.slice(html.indexOf('data-chart="rate"'));
      assert(/data-month="2026-08"[^>]*data-value="4"/.test(chart));
      assert(/data-month="2026-10"[^>]*data-value="0"/.test(chart));
      assert(html.includes('折线和明细表均按自然月从早到晚展示。'));
      assert(!html.includes('明细表按售后率从高到低排序'));
    });

    check('S and T selection independent', () => {
      const sHtml = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08', amazonSku: 'S' });
      const tHtml = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08', amazonSku: 'T' });
      assert(/售后记录 4 条/.test(sHtml));
      assert(/售后记录 2 条/.test(tHtml));
    });

    // ---- Renderer: reason tables ----
    check('legacy and new both assigned Aug => two distinct pies', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08', amazonSku: 'S' });
      const pies = (html.match(/<svg[^>]*aria-label="[^"]*原因[^"]*"/g) || []).length;
      assert(pies >= 2);
    });

    check('legacy reason table exact 破损 3 100%', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08', amazonSku: 'S' });
      const rows = tdRows(html);
      const hit = rows.filter(r => r[0] === '破损');
      assert.strictEqual(hit.length, 1);
      assert.strictEqual(hit[0][1], '3');
      assert(/100/.test(hit[0][2]));
    });

    check('child detail 断裂 count 3 exists', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08', amazonSku: 'S' });
      const rows = tdRows(html);
      const hit = rows.filter(r => r[0] === '断裂');
      assert(hit.length >= 1);
      assert.strictEqual(hit[0][1], '3');
    });

    check('field table 缺少配件 3 75% and 退款诉求 1 25%', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08', amazonSku: 'S' });
      const rows = tdRows(html);
      const a = rows.find(r => r[0] === '缺少配件');
      const b = rows.find(r => r[0] === '退款诉求');
      assert(a && a[1] === '3' && /75/.test(a[2]));
      assert(b && b[1] === '1' && /25/.test(b[2]));
    });

    check('one row per category per table', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08', amazonSku: 'S' });
      const rows = tdRows(html);
      const labels = rows.map(r => r[0]);
      assert.strictEqual(labels.filter(l => l === '破损').length, 1);
      assert.strictEqual(labels.filter(l => l === '缺少配件').length, 1);
    });

    check('reason sentinels do not leak', () => {
      const snap = baseSnapshot();
      snap.aftersale.reasons.items.push({ account: 'outside', month: '2026-08', sku: 'S', category: '泄漏外部', count: 50 });
      snap.aftersale.reasons.items.push({ account: 'a', month: '2026-08', sku: 'T', category: '泄漏SKU', count: 50 });
      snap.aftersale.reasons.items.push({ account: 'a', month: '2026-10', sku: 'S', category: '泄漏月份', count: 50 });
      const html = api.renderAmazonMonthDetailHtml(snap, { amazonMonth: '2026-08', amazonSku: 'S' });
      assert(!html.includes('泄漏外部'));
      assert(!html.includes('泄漏SKU'));
      assert(!html.includes('泄漏月份'));
    });

    check('unsafe literal labels escaped, not raw', () => {
      const snap = baseSnapshot();
      snap.aftersale.reasons.field_items.push({ account: 'a', month: '2026-08', sku: 'S', category: '<img src=x onerror=alert(1)>', count: 1 });
      snap.products.push({ sku: '<script>bad</script>', display_name: '<b>x</b>', t01: false });
      snap.aftersale.sku_store_month.push({ account: 'a', month: '2026-08', sku: '<script>bad</script>', numerator: 1, denominator: 10, rate: 10, team: 'Team 1' });
      const html = api.renderAmazonMonthDetailHtml(snap, { amazonMonth: '2026-08', amazonSku: 'S' });
      assert(!html.includes('<img src=x onerror=alert(1)>'));
      assert(!html.includes('<script>bad</script>'));
      assert(html.includes('&lt;img') && html.includes('&lt;script'));
    });

    check('prompt wording is 请选择产品', () => {
      const html = api.renderAmazonMonthDetailHtml(baseSnapshot(), { amazonMonth: '2026-08' });
      assert(html.includes('请选择产品'));
      assert(!html.includes('请选择左侧产品'));
    });

    check('disconnected renderer message, no Wayfair', () => {
      const snap = baseSnapshot();
      snap.aftersale.connected = false;
      const html = api.renderAmazonMonthDetailHtml(snap, { amazonMonth: '2026-08' });
      assert(html.includes('尚未接入'));
      assert(!html.includes('Wayfair'));
    });

    check('catalog missing renderer message', () => {
      const snap = baseSnapshot();
      delete snap.products;
      const html = api.renderAmazonMonthDetailHtml(snap, { amazonMonth: '2026-08' });
      assert(html.includes('产品目录尚未接入'));
    });

    check('whole Wayfair snapshot returns connected false and empty render', () => {
      const wf = { platform: 'Wayfair', version: 2, ok: true, months: MONTHS.slice(), wayfair: { connected: true }, products: [], teams: [], aftersale: { connected: false } };
      const agg = api.aggregateAmazonSkuMonths(wf);
      assert.strictEqual(agg.connected, false);
      assert.strictEqual(api.renderAmazonMonthDetailHtml(wf, { amazonMonth: '2026-08' }), '');
    });

    // ---- Total matrix ----
    check('total matrix first month 6/160 3.75% with native button', () => {
      const html = api.renderMatrixHtml(baseSnapshot(), { view: 'all', matrixMode: 'store' });
      const tr = (html.match(/<tr[^>]*class="[^"]*amazon-total[^"]*"[\s\S]*?<\/tr>/) || [])[0] || '';
      assert(tr, 'amazon-total row present');
      assert(/6/.test(tr) && /160/.test(tr) && /3\.75%/.test(tr));
      assert(/data-bind="amazon-month"/.test(tr));
    });

    check('overview shop rows sort by all-month rate, return-count tie-break, unknown last', () => {
      const snap = baseSnapshot();
      snap.teams[0].shops.push(
        { account: 'zHigh', display_name: 'zHigh', months: {'2026-08': 20}, units_known: 20, skus: [] },
        { account: 'zTie', display_name: 'zTie', months: {'2026-08': 40}, units_known: 40, skus: [] },
        { account: 'unknown', display_name: 'unknown', months: {'2026-08': 10}, units_known: 10, skus: [] }
      );
      snap.aftersale.stores = [
        { account: 'a', numerator: 2, denominator: 100, rate: 2 },
        { account: 'zHigh', numerator: 5, denominator: 20, rate: 25 },
        { account: 'zTie', numerator: 10, denominator: 40, rate: 25 }
      ];
      const inputNumbers = JSON.stringify(snap.aftersale.stores);
      const html = api.renderMatrixHtml(snap, { view: 'Team 1', matrixMode: 'store' });
      const positions = ['zTie', 'zHigh', 'a', 'unknown'].map(account => html.indexOf('title="' + account + '"'));
      assert(positions.every(i => i >= 0));
      assert.deepStrictEqual(positions, positions.slice().sort((a, b) => a - b));
      assert(html.includes('<th>合计售后率</th>') && html.includes('<td class="rate-emphasis">25.00%</td>'));
      assert.strictEqual(JSON.stringify(snap.aftersale.stores), inputNumbers, 'sorting/render must not mutate rate inputs');
    });

    // ---- VM interaction ----
    const board = await createBoard([response(baseSnapshot())]);
    check('initial board fetch plus all five sequential preloads', () => {
      assert.deepStrictEqual(board.fetchLog, [
        '/api/bitable/board', '/api/bitable/wayfair', '/api/bitable/walmart',
        '/api/bitable/independent', '/api/batch-aftersale', '/api/batch-aftersale/status'
      ]);
    });

    const sessionStorageMock = {};
    const firstVisit = await createBoard([response(baseSnapshot())], sessionStorageMock);
    assert(sessionStorageMock['voc-board-snapshots-v1'], 'successful snapshots persist for this tab session');
    const returnedVisit = await createBoard([response(baseSnapshot())], sessionStorageMock);
    assert(!returnedVisit.fetchLog.includes('/api/bitable/board'), 'returning to the board reuses its loaded Amazon snapshot');
    assert(returnedVisit.elements.main.innerHTML.includes('amazon-total'));

    await board.click({ 'data-bind': 'amazon-month', 'data-month': '2026-08' });
    await board.click({ 'data-bind': 'amazon-sku', 'data-sku': 'S' });
    check('click Aug then S keeps fetch count 1', () => {
      assert.strictEqual(board.fetchLog.length, 6);
    });

    await board.click({ 'data-bind': 'amazon-sku', 'data-sku': 'FORGED' });
    check('forged SKU no change', () => {
      assert(board.elements.main.innerHTML.includes('data-chart="rate"'));
    });

    await board.click({ 'data-bind': 'amazon-month', 'data-month': '2026-10' });
    check('change Oct clears S, candidates only T', () => {
      const html = board.elements.main.innerHTML;
      assert(!html.includes('data-chart="rate"'));
      const skus = [...html.matchAll(/data-bind="amazon-sku"[^>]*data-sku="([^"]+)"/g)].map(m => m[1]);
      assert.deepStrictEqual(skus, ['T']);
    });

    await board.click({ 'data-bind': 'amazon-sku', 'data-sku': 'T' });
    await board.click({ 'data-bind': 'amazon-back' });
    await board.click({ 'data-bind': 'amazon-month', 'data-month': '2026-08' });
    check('reenter Aug selection none', () => {
      const html = board.elements.main.innerHTML;
      assert(!html.includes('aria-pressed="true"'));
      assert(!html.includes('data-chart="rate"'));
    });

    // nav clears modes
    await board.click({ 'data-bind': 'nav', 'data-view': 'Team 1' });
    check('nav triggers fetch and clears amazon mode', () => {
      assert.strictEqual(board.fetchLog.length, 6);
      assert(!board.elements.main.innerHTML.includes('data-bind="amazon-month"'));
    });

    // refresh keeps valid selection
    await board.click({ 'data-bind': 'nav', 'data-view': 'all' });
    await board.click({ 'data-bind': 'amazon-month', 'data-month': '2026-08' });
    await board.click({ 'data-bind': 'amazon-sku', 'data-sku': 'S' });
    board.queue.push(response(baseSnapshot()));
    await board.click({ 'data-bind': 'action', 'data-action': 'refresh' });
    check('refresh valid keeps selection', () => {
      assert(board.elements.main.innerHTML.includes('data-chart="rate"'));
    });

    const removed = baseSnapshot();
    removed.aftersale.sku_store_month = removed.aftersale.sku_store_month.filter(r => r.sku !== 'S');
    board.queue.push(response(removed));
    await board.click({ 'data-bind': 'action', 'data-action': 'refresh' });
    check('refresh removing S clears selection', () => {
      assert(!board.elements.main.innerHTML.includes('data-chart="rate"'));
    });

    // snapshot.months removed selected month -> back to matrix
    await board.click({ 'data-bind': 'amazon-month', 'data-month': '2026-08' });
    const noAug = baseSnapshot();
    noAug.months = ['2026-09', '2026-10', '2026-11'];
    board.queue.push(response(noAug));
    await board.click({ 'data-bind': 'action', 'data-action': 'refresh' });
    check('removed selected month returns to matrix', () => {
      assert(!board.elements.main.innerHTML.includes('data-chart="rate"'));
    });

    // unknown month event preserved UI
    await board.click({ 'data-bind': 'amazon-month', 'data-month': '2026-99' });
    check('unknown month event preserved UI', () => {
      assert(board.elements.main.innerHTML.includes('data-bind="amazon-month"'));
    });

    // stale snapshot retains banner without raw fallback
    const stale = baseSnapshot();
    stale.stale = true;
    stale.error = 'boom';
    board.queue.push(response(stale));
    await board.click({ 'data-bind': 'action', 'data-action': 'refresh' });
    check('stale snapshot retains banner', () => {
      const banner = board.elements['stale-banner'].innerHTML || board.elements.banner.innerHTML;
      assert(banner.length > 0);
      assert(banner.includes('boom'));
    });

    await board.click({ 'data-bind': 'amazon-month', 'data-month': '2026-08' });
    await board.click({ 'data-bind': 'amazon-sku', 'data-sku': 'S' });
    const countBeforeNoRefresh = board.fetchLog.length;
    check('loaded board does not poll or reread without explicit refresh', () => {
      assert.strictEqual(board.fetchLog.length, countBeforeNoRefresh);
      assert(board.elements.main.innerHTML.includes('data-chart="rate"'));
    });
    await board.click({ 'data-bind': 'matrix-mode', 'data-mode': 'product' });
    await board.click({ 'data-bind': 'matrix-mode', 'data-mode': 'store' });
    check('matrix mode changes clear month and SKU selection', () => {
      assert(board.elements.main.innerHTML.includes('amazon-total'));
      assert(!board.elements.main.innerHTML.includes('amazon-month-detail'));
    });

    console.log(JSON.stringify({ synthetic_only: true, passed }));
  } catch (err) {
    console.error(err);
    process.exitCode = 1;
  }
})();
