const assert = require('node:assert/strict');
const {sortAfterSaleRows, rowsForPo, rowsForSku, formatSkuLabel, skuSearchText, skuMetrics, sortSkuBatches,
  groupRowsBySku, inboundTotalForPo, aftersaleCount} = require('../web/batch-aftersale-view.js');

const rows = [
  {po: 'P1', receiving_code: 'R1', product_sku: 'S1', shipped_qty: 10, attributed: 1, rate: 0.1,
    inbound_qty: 8, po_sku_inbound_qty: 20, po_inbound_total_qty: 50},
  {po: 'P1', receiving_code: 'R1', product_sku: 'S2', shipped_qty: 20, attributed: 4, rate: 0.2},
  {po: 'P2', receiving_code: 'R2', product_sku: 'S3', shipped_qty: 5, attributed: 1, rate: 0.2},
  {po: 'P3', receiving_code: 'R3', product_sku: 'S4', shipped_qty: 0, attributed: 9, rate: null},
  {po: 'P1', receiving_code: 'R4', product_sku: 'S5', shipped_qty: 10, attributed: 1, pending_estimate: 1, rate: 0.2},
  {po: 'P1', receiving_code: 'R5', product_sku: 'S1', shipped_qty: 10, attributed: 1, rate: 0.1,
    inbound_qty: 12, po_sku_inbound_qty: 20, po_inbound_total_qty: 50},
];

assert.deepEqual(sortAfterSaleRows(rows).map(row => row.product_sku), ['S2', 'S5', 'S3', 'S1', 'S1', 'S4']);
const poRows = rowsForPo(rows, 'P1');
assert.deepEqual(poRows.map(row => row.product_sku), ['S1', 'S2', 'S5']);
assert.equal(poRows[0].shipped_qty, 20, 'SKU detail combines sales across receiving codes');
assert.equal(poRows[0].attributed, 2);
assert.equal(poRows[0].inbound_qty, 20, 'SKU detail uses PO+SKU inbound sum across receipt codes');
assert.equal(inboundTotalForPo(rows, 'P1'), 50, 'PO title shows the PO E-column quantity total');
assert.equal(aftersaleCount(rows[4]), 2);
assert.equal(rows[0].product_sku, 'S1', 'sorting must not mutate the source rows');
assert.equal(formatSkuLabel('SKU-1', '中文产品'), '中文产品（SKU-1）');
assert.equal(formatSkuLabel('SKU-2', ''), 'SKU-2');
assert.equal(formatSkuLabel('SKU-3', 'SKU-3'), 'SKU-3');
assert(skuSearchText({product_sku: 'SKU-1', display_name: '中文产品'}).includes('中文产品'));

const poSkuRows = [
  {po: 'P1', product_sku: 'S1', sku_sold_orders: 2, sku_aftersale_orders: 1, sku_rate: 0.5,
    sku_other_platform_sold_orders: 1, sku_platform_metrics: {amazon: {sold_orders: 1, aftersale_orders: 1, rate: 1}}},
  {po: 'P1', product_sku: 'S1', sku_sold_orders: 2, sku_aftersale_orders: 1, sku_rate: 0.5,
    sku_other_platform_sold_orders: 1, sku_platform_metrics: {amazon: {sold_orders: 1, aftersale_orders: 1, rate: 1}}},
  {po: 'P2', product_sku: 'S1', sku_sold_orders: 1, sku_aftersale_orders: 1, sku_rate: 1,
    sku_other_platform_sold_orders: 0, sku_platform_metrics: {wayfairnew: {sold_orders: 1, aftersale_orders: 1, rate: 1}}},
  {po: 'P1', product_sku: 'S2', sku_sold_orders: 3, sku_aftersale_orders: 0, sku_rate: 0,
    sku_other_platform_sold_orders: 2, sku_platform_metrics: {amazon: {sold_orders: 1, aftersale_orders: 0, rate: 0}}},
];
const skuGroups = groupRowsBySku(poSkuRows);
const s1 = skuGroups.find(row => row.product_sku === 'S1');
assert.equal(s1.batches.length, 2, 'SKU view has one row per PO batch');
assert.equal(s1.metric.sold, 3, 'SKU order count sums each PO once, not each receipt');
assert.equal(s1.metric.after, 2);
assert.equal(s1.other_platform_sold_orders, 1);
assert.equal(s1.metric.rate, 2 / 3);
assert.equal(s1.metric.sold, rowsForSku(poSkuRows, 'S1').reduce((n, row) => n + skuMetrics(row).sold, 0),
  'SKU overview count reconciles to its distinct PO detail rows');
assert.equal(rowsForSku(poSkuRows, 'S1').length, 2);
assert.equal(groupRowsBySku(poSkuRows, 'amazon').find(row => row.product_sku === 'S1').metric.sold, 1);
assert.equal(groupRowsBySku(poSkuRows, 'amazon').find(row => row.product_sku === 'S1').metric.after, 1);
assert.equal(groupRowsBySku(poSkuRows, 'other').find(row => row.product_sku === 'S1').metric.rate, null);
assert.deepEqual(sortSkuBatches(rowsForSku(poSkuRows, 'S1'), 'all').map(row => row.po), ['P2', 'P1']);
assert.deepEqual(skuMetrics(poSkuRows[0], 'other'), {sold: 1, after: null, rate: null, other: 0});
