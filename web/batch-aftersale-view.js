(() => {
  function aftersaleCount(row) {
    return (Number(row.attributed) || 0) + (Number(row.pending_estimate) || 0);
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
    return rows.filter(row => row.po === po)
      .slice()
      .sort((a, b) => String(a.product_sku || '').localeCompare(String(b.product_sku || ''), 'zh-CN'));
  }

  const api = {sortAfterSaleRows, rowsForPo, aftersaleCount};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else globalThis.BatchAftersaleView = api;
})();
