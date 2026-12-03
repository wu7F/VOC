const assert = require('node:assert/strict');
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

const monthHtml = board.renderIndependentHtml(snapshot, { independentMonth: '2026-11' });
assert(monthHtml.includes('data-bind="independent-sku"'));
assert(monthHtml.includes('data-sku="S1"') && monthHtml.includes('data-sku="S2"'));
assert(monthHtml.includes('2026-11 售后归因'));

const skuHtml = board.renderIndependentHtml(snapshot, { independentMonth: '2026-11', independentSku: 'S1' });
assert(skuHtml.includes('S1 当月原因'));
assert(skuHtml.includes('破损'));
assert(!skuHtml.includes('缺件</text>'), 'selected SKU excludes other SKU reasons');

console.log('independent frontend tests passed');
