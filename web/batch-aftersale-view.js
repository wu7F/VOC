(() => {
  function aftersaleCount(row) {
    return (Number(row.attributed) || 0) + (Number(row.pending_estimate) || 0);
  }

  function formatSkuLabel(sku, displayName) {
    const code = String(sku || '');
    const name = String(displayName || '').trim();
    return name && name !== code ? `${name}（${code}）` : code;
  }

  function formatSkuLabelHtml(sku, displayName) {
    const code = String(sku || ''), name = String(displayName || '').trim();
    const hasSeparateName = !!name && name !== code;
    const label = hasSeparateName ? name : (code || '—');
    const safe = value => String(value).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    return `<span class="sku-label"><span class="sku-label-name">${safe(label)}</span>${hasSeparateName && code ? `<span class="sku-label-code">${safe(code)}</span>` : ''}</span>`;
  }

  function skuSearchText(row) {
    return `${row.receiving_code || ''} ${row.po || ''} ${row.product_sku || ''} ${row.display_name || ''}`.toLowerCase();
  }

  function sortAfterSaleRows(rows) {
    return rows.slice().sort((a, b) => {
      const aSales = Number(a.shipped_qty) || 0;
      const bSales = Number(b.shipped_qty) || 0;
      if (aSales <= 0 && bSales > 0) return 1;
      if (bSales <= 0 && aSales > 0) return -1;
      const aRateValue = Number(a.rate);
      const bRateValue = Number(b.rate);
      const aRate = a.rate == null || !Number.isFinite(aRateValue) ? -1 : aRateValue;
      const bRate = b.rate == null || !Number.isFinite(bRateValue) ? -1 : bRateValue;
      if (aRate !== bRate) return bRate - aRate;
      const countDiff = aftersaleCount(b) - aftersaleCount(a);
      if (countDiff) return countDiff;
      return String(a.po || '').localeCompare(String(b.po || ''), 'zh-CN') ||
        String(a.receiving_code || '').localeCompare(String(b.receiving_code || ''), 'zh-CN') ||
        String(a.product_sku || '').localeCompare(String(b.product_sku || ''), 'zh-CN');
    });
  }

  function rowsForPo(rows, po) {
    const bySku = new Map();
    for (const row of rows) {
      if (row.po !== po) continue;
      const sku = String(row.product_sku || '');
      const item = bySku.get(sku) || {...row, inbound_qty: row.po_sku_inbound_qty ?? null,
        shipped_qty: 0, attributed: 0, pending_estimate: 0};
      item.shipped_qty += Number(row.shipped_qty) || 0;
      item.attributed += Number(row.attributed) || 0;
      item.pending_estimate += Number(row.pending_estimate) || 0;
      item.rate = item.shipped_qty > 0 ? aftersaleCount(item) / item.shipped_qty : null;
      bySku.set(sku, item);
    }
    return [...bySku.values()].sort((a, b) => String(a.product_sku || '').localeCompare(String(b.product_sku || ''), 'zh-CN'));
  }

  function inboundTotalForPo(rows, po) {
    const row = rows.find(item => item.po === po);
    return row ? row.po_inbound_total_qty ?? null : null;
  }

  function rowsForSku(rows, sku) {
    const byPo = new Map();
    for (const row of rows) {
      if (String(row.product_sku || '') !== String(sku || '')) continue;
      if (!byPo.has(row.po)) byPo.set(row.po, {...row});
    }
    return [...byPo.values()].sort((a, b) => String(a.po || '').localeCompare(String(b.po || ''), 'zh-CN'));
  }

  function skuMetrics(row, platform = 'all') {
    if (platform === 'all') return {sold: Number(row.sku_sold_orders) || 0,
      after: Number(row.sku_aftersale_orders) || 0, rate: row.sku_rate ?? null,
      other: Number(row.sku_other_platform_sold_orders) || 0};
    if (platform === 'other') return {sold: Number(row.sku_other_platform_sold_orders) || 0,
      after: null, rate: null, other: 0};
    const metric = (row.sku_platform_metrics || {})[platform] || {};
    return {sold: Number(metric.sold_orders) || 0,
      after: metric.rate == null ? null : Number(metric.aftersale_orders) || 0,
      rate: metric.rate ?? null, other: 0};
  }

  function sortSkuBatches(rows, platform = 'all') {
    return rows.slice().sort((a, b) => {
      const am = skuMetrics(a, platform), bm = skuMetrics(b, platform);
      const ar = am.rate == null ? -1 : Number(am.rate);
      const br = bm.rate == null ? -1 : Number(bm.rate);
      return br - ar || (bm.after || 0) - (am.after || 0) ||
        String(a.po || '').localeCompare(String(b.po || ''), 'zh-CN');
    });
  }

  function groupRowsBySku(rows, platform = 'all') {
    const grouped = new Map();
    for (const row of rows) {
      const sku = String(row.product_sku || '');
      const group = grouped.get(sku) || {product_sku: sku, display_name: row.display_name || '', batches: [], sold_orders: 0,
        aftersale_orders: 0, other_platform_sold_orders: 0, platform_metrics: {}};
      if (group.batches.some(batch => batch.po === row.po)) continue;
      group.batches.push({...row});
      const all = skuMetrics(row);
      group.sold_orders += all.sold;
      group.aftersale_orders += all.after;
      group.other_platform_sold_orders += all.other;
      for (const [name, metric] of Object.entries(row.sku_platform_metrics || {})) {
        const total = group.platform_metrics[name] || {sold_orders: 0, aftersale_orders: 0};
        total.sold_orders += Number(metric.sold_orders) || 0;
        total.aftersale_orders += Number(metric.aftersale_orders) || 0;
        group.platform_metrics[name] = total;
      }
      grouped.set(sku, group);
    }
    return [...grouped.values()].map(group => {
      const metric = platform === 'all'
        ? {sold: group.sold_orders, after: group.aftersale_orders, rate: group.sold_orders ? group.aftersale_orders / group.sold_orders : null}
        : platform === 'other'
          ? {sold: group.other_platform_sold_orders, after: null, rate: null}
          : (() => {
              const p = group.platform_metrics[platform] || {sold_orders: 0, aftersale_orders: 0};
              return {sold: p.sold_orders, after: p.sold_orders ? p.aftersale_orders : null,
                rate: p.sold_orders ? p.aftersale_orders / p.sold_orders : null};
            })();
      return {...group, metric};
    }).sort((a, b) => (b.metric.rate ?? -1) - (a.metric.rate ?? -1) ||
      (b.metric.after || 0) - (a.metric.after || 0) || a.product_sku.localeCompare(b.product_sku, 'zh-CN'));
  }

  const api = {sortAfterSaleRows, rowsForPo, rowsForSku, formatSkuLabel, formatSkuLabelHtml, skuSearchText, skuMetrics, sortSkuBatches,
    groupRowsBySku, inboundTotalForPo, aftersaleCount};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else globalThis.BatchAftersaleView = api;
})();
