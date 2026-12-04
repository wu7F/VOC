const assert = require('node:assert/strict');
const fs = require('node:fs');
const board = require('../web/board.js');

const snapshot = {
  ok: true,
  months: ['2026-10', '2026-11', '2026-12'],
  independent: {
    total: {
      '2026-10': { numerator: 0, denominator: 2, rate: 0 },
      '2026-11': { numerator: 2, denominator: 4, rate: 50 }
    },
    sku_month: [
      { sku: 'S1', month: '2026-10', numerator: 0, denominator: 2, rate: 0 },
      { sku: 'S1', month: '2026-11', numerator: 1, denominator: 3, rate: 33.3333 },
      { sku: 'S2', month: '2026-11', numerator: 1, denominator: 1, rate: 100 }
    ],
    reasons: { field_items: [
      { sku: 'S1', month: '2026-11', category: '破损', count: 1, share: 100 },
      { sku: 'S2', month: '2026-11', category: '缺件', count: 1, share: 100 },
      { sku: '全部 SKU', month: '2026-11', category: '破损', count: 1, share: 50 },
      { sku: '全部 SKU', month: '2026-11', category: '缺件', count: 1, share: 50 },
      { sku: '全部 SKU', month: '全部月份', category: '破损', count: 3, share: 75 },
      { sku: '全部 SKU', month: '全部月份', category: '缺件', count: 1, share: 25 }
    ], detail_items: [
      { sku: 'S1', month: '2026-11', category: '破损', subcategory: 'Outer carton crushed.', count: 1, share: 100 },
      { sku: 'S1', month: '2026-11', category: '缺件', subcategory: '未注明', count: 1, share: 100 },
      { sku: '全部 SKU', month: '2026-11', category: '破损', subcategory: 'Outer carton crushed.', count: 1, share: 100 },
      { sku: '全部 SKU', month: '全部月份', category: '破损', subcategory: 'Outer carton crushed.', count: 3, share: 75 }
    ] }
  },
  diagnostics: []
};

const originalSnapshot = JSON.stringify(snapshot);
const allHtml = board.renderIndependentHtml(snapshot, {});
assert.equal(JSON.stringify(snapshot), originalSnapshot, 'rendering must preserve all numerator, denominator, and rate inputs');
assert.equal((allHtml.match(/>破损</g) || []).length, 1, 'default pie merges all months');
assert(allHtml.includes('全部 SKU 当月原因'));
assert(allHtml.includes('<tr class="amazon-total"><th scope="row" class="n">独立站合计</th>'), 'site matrix starts with an aggregate row like the other platform matrix');
assert(allHtml.includes('低售后率') && allHtml.includes('高售后率'), 'site matrix includes the shared heatmap legend');
assert(allHtml.includes('background:color-mix(in srgb, var(--accent) 85%, var(--fill))'), 'rate cells use the shared heatmap scale');
assert(allHtml.includes('data-bind="independent-month" data-month="2026-11"'), 'aggregate month cells remain clickable');
assert(allHtml.includes('2/4'), 'aggregate row shows aftersale count over sales denominator');
assert(allHtml.includes('二级原因明细 / Raw detail') && allHtml.includes('Outer carton crushed.'), 'independent page shows original detail verbatim');
assert(allHtml.includes('原文 / Original text') && allHtml.includes('数量 / Count'), 'independent detail headers are bilingual');
assert(allHtml.includes('合计售后率') && allHtml.includes('class="rate-emphasis">20.00%</td>'), 'matrix row includes larger aggregate rate at the right edge');
assert(allHtml.includes('表示该月没有销量'), 'legend explains months with no sales');
assert(allHtml.indexOf('<tr><td class="n">S2</td>') < allHtml.indexOf('<tr><td class="n">S1</td>'), 'SKU rows sort by aggregate rate descending');
assert(allHtml.includes('data-chart="rate"') && allHtml.includes('全部 SKU 月度售后率折线图'), 'independent overview adds monthly return rate chart');
assert((allHtml.match(/data-month="2026-11"[^>]*data-value="50"/) || []).length >= 1, 'independent monthly rate chart uses existing monthly rate');
const independentChart = allHtml.slice(allHtml.indexOf('data-chart="rate"'));
assert(!/data-month="2026-12"[^>]*data-value/.test(independentChart), 'month without sales remains a chart gap, not 0%');
assert(fs.readFileSync(require.resolve('../web/board.html'), 'utf8').includes('.hm .independent-month-cell .amazon-total-counts{display:block'), 'independent cell counts render below the rate');

const monthHtml = board.renderIndependentHtml(snapshot, { independentMonth: '2026-11' });
assert(monthHtml.includes('data-bind="independent-sku"'));
assert(monthHtml.includes('data-sku="S1"') && monthHtml.includes('data-sku="S2"'));
assert(monthHtml.indexOf('data-sku="S2"') < monthHtml.indexOf('data-sku="S1"'), 'month SKU chips sort by monthly rate');
assert(monthHtml.includes('data-value="50"'), 'selecting month preserves the displayed monthly rate');
assert(monthHtml.includes('2026-11 售后归因'));

const skuHtml = board.renderIndependentHtml(snapshot, { independentMonth: '2026-11', independentSku: 'S1' });
assert(skuHtml.includes('S1 当月原因'));
assert(skuHtml.includes('破损'));
assert(skuHtml.includes('Outer carton crushed.'), 'selected SKU detail displays exact source text');
assert(!skuHtml.includes('缺件</text>'), 'selected SKU excludes other SKU reasons');
assert(skuHtml.includes('S1 月度售后率折线图'), 'selecting SKU updates chart to SKU monthly return rate');

console.log('independent frontend tests passed');
