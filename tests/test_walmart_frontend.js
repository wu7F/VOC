const assert = require('assert');
const board = require('../web/board.js');

const snapshot = {
  ok: true,
  platform: 'Walmart',
  current_month: '2026-12',
  months: ['2026-11', '2026-12'],
  walmart: {
    totals: {
      '2026-11': {numerator: 13, denominator: 357, rate: 3.641457},
      '2026-12': {numerator: 1, denominator: 217, rate: 0.460829}
    },
    shops: [{
      account: 'korner', label: 'Walmart Korner',
      months: {
        '2026-11': {numerator: 12, denominator: 260, rate: 4.615385},
        '2026-12': {numerator: 1, denominator: 115, rate: 0.869565}
      }
    }],
    sku_month: [{store:'korner',sku:'SKU-1',month:'2026-12',numerator:1,denominator:115,rate:0.869565}],
    reasons: [{store:'korner',sku:'SKU-1',month:'2026-12',reason:'未注明',count:1}],
    diagnostic_rows: [{sheet:'26.10',row:12,sku:'SKU-X',reason:'当月及此前没有匹配销量月份'}]
  }
};

const html = board.renderWalmartHtml(snapshot, {});
assert(html.includes('WALMART 合计'));
assert(html.includes('Walmart Korner'));
assert(html.includes('data-bind="walmart-cell"'));
assert(html.includes('3.64%'));
assert(html.includes('数据诊断'));
const detail = board.renderWalmartHtml(snapshot, {shop:'korner', walmartMonth:'2026-12'});
assert(detail.includes('SKU-1'));
assert(detail.includes('未注明 ×1'));
assert(detail.includes('data-bind="walmart-back"'));
const skuDetail = board.renderWalmartHtml(snapshot, {shop:'korner', walmartMonth:'2026-12', walmartSku:'SKU-1'});
assert(skuDetail.includes('月度售后率折线图'));
assert(skuDetail.includes('售后原因占比'));
assert(skuDetail.includes('未注明'));
console.log('Walmart frontend tests passed');
