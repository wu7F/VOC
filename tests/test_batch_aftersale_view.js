const assert = require('node:assert/strict');
const {sortAfterSaleRows, rowsForPo, inboundTotalForPo, aftersaleCount} = require('../web/batch-aftersale-view.js');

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
