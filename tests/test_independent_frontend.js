const assert = require('node:assert/strict');
const fs = require('node:fs');
const board = require('../web/board.js');

const snapshot = {
  ok: true,
  months: ['2026-10', '2026-11'],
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
    ] }
  },
  diagnostics: []
};

const allHtml = board.renderIndependentHtml(snapshot, {});
assert.equal((allHtml.match(/>破损</g) || []).length, 1, 'default pie merges all months');
assert(allHtml.includes('全部 SKU 当月原因'));
assert(allHtml.includes('<tr class="amazon-total"><th scope="row" class="n">独立站合计</th>'), 'site matrix starts with an aggregate row like the other platform matrix');
assert(allHtml.includes('低售后率') && allHtml.includes('高售后率'), 'site matrix includes the shared heatmap legend');
assert(allHtml.includes('background:color-mix(in srgb, var(--accent) 85%, var(--fill))'), 'rate cells use the shared heatmap scale');
assert(allHtml.includes('data-bind="independent-month" data-month="2026-11"'), 'aggregate month cells remain clickable');
assert(allHtml.includes('2/4'), 'aggregate row shows aftersale count over sales denominator');
assert(allHtml.includes('表示该月没有销量'), 'legend explains months with no sales');
assert(allHtml.indexOf('<tr><td class="n">S1</td>') < allHtml.indexOf('<tr><td class="n">S2</td>'), 'SKU rows remain sorted by SKU');
assert(fs.readFileSync(require.resolve('../web/board.html'), 'utf8').includes('.hm .independent-month-cell .amazon-total-counts{display:block'), 'independent cell counts render below the rate');

const monthHtml = board.renderIndependentHtml(snapshot, { independentMonth: '2026-11' });
assert(monthHtml.includes('data-bind="independent-sku"'));
assert(monthHtml.includes('data-sku="S1"') && monthHtml.includes('data-sku="S2"'));
assert(monthHtml.includes('2026-11 售后归因'));

const skuHtml = board.renderIndependentHtml(snapshot, { independentMonth: '2026-11', independentSku: 'S1' });
assert(skuHtml.includes('S1 当月原因'));
assert(skuHtml.includes('破损'));
assert(!skuHtml.includes('缺件</text>'), 'selected SKU excludes other SKU reasons');

console.log('independent frontend tests passed');
