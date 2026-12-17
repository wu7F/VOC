(() => {
  const $ = s => document.querySelector(s);
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let data = null, highOnly = false, selected = null, expandedPo = null, expandedSku = null, viewMode = 'po', page = 0;
  const pageSize = 100;
  const num = v => Number(v || 0).toLocaleString('zh-CN', {maximumFractionDigits: 2});
  const rate = v => v == null ? '—' : `${(v * 100).toFixed(2)}%`;
  const view = window.BatchAftersaleView;
  const filterMonth = () => $('#month').value;
  const filterPlatform = () => $('#platform').value;
  function poMetrics(b) {
    const selectedPlatform = filterPlatform();
    if (selectedPlatform === 'all') return {sold: b.sold_orders || 0, after: b.aftersale_orders || 0, rate: b.sold_orders ? b.aftersale_orders / b.sold_orders : null};
    const metrics = b.platform_metrics || {};
    if (selectedPlatform === 'other') {
      const entries = Object.entries(metrics).filter(([p]) => !['amazon', 'wayfairnew'].includes(p));
      const sold = entries.reduce((n, [,m]) => n + Number(m.sold_orders || 0), 0);
      return {sold: Number(b.other_platform_sold_orders || 0), after: null, rate: null};
    }
    const m = metrics[selectedPlatform] || {};
    return {sold: Number(m.sold_orders || 0), after: Number(m.aftersale_orders || 0), rate: m.rate ?? null};
  }
  function monthFiltered(b) { return filterMonth() === 'all' || b.monthly.some(m => m.month === filterMonth() && m.count > 0) || b.pending_monthly.some(m => m.month === filterMonth() && m.count > 0); }
  function filtered() {
    const q = $('#search').value.trim().toLowerCase();
    const rows = data.batches.filter(b => monthFiltered(b) &&
      (!q || view.skuSearchText(b).includes(q)) &&
      (filterPlatform() === 'all' || (viewMode === 'sku' ? skuMetric(b).sold : poMetrics(b).sold) > 0) &&
      (!highOnly || ((viewMode === 'sku' ? skuMetric(b).rate : poMetrics(b).rate) ?? 0) > .05));
    return view.sortAfterSaleRows(rows);
  }
  function poCell(b) {
    if (b.po_status === '未对应') return '<span class="badge unmatched">未对应</span>';
    const flag = b.po_status === '待确认' ? '<span class="badge confirm">待确认</span>' : '';
    return `${flag} ${esc(b.po)} <button type="button" class="sku-toggle" data-po="${esc(b.po)}" aria-expanded="${expandedPo === b.po}">${num(b.po_sku_count)} SKU</button>`;
  }
  function rowHtml(b) {
    const metric = poMetrics(b);
    const otherHint = filterPlatform() === 'all' && b.other_platform_sold_orders ? ` <small>（其他平台 ${num(b.other_platform_sold_orders)}）</small>` : '';
    return `<tr data-receipt="${esc(b.receiving_code)}"><td>${poCell(b)}</td><td class="code">${esc(b.receiving_code)}</td><td>${esc(view.formatSkuLabel(b.product_sku, b.display_name))}</td><td>${b.inbound_qty == null ? '—' : num(b.inbound_qty)}</td><td>${num(metric.sold)}${otherHint}</td><td>${metric.after == null ? '—' : num(metric.after)}</td><td class="rate ${(metric.rate ?? 0) > .05 ? 'high' : ''}">${rate(metric.rate)}</td></tr>`;
  }
  function skuMetric(b) {
    return view.skuMetrics(b, filterPlatform());
  }
  function skuBatchHtml(batch) {
    const metric = skuMetric(batch);
    const other = filterPlatform() === 'all' && metric.other
      ? ` <small>（其他平台 ${num(metric.other)}）</small>` : '';
    return `<tr><td>${esc(batch.po || '未对应')}</td><td>${num(metric.sold)}${other}</td><td>${metric.after == null ? '—' : num(metric.after)}</td><td class="rate">${rate(metric.rate)}</td></tr>`;
  }
  function skuDetailsHtml(group, rows) {
    const batches = view.sortSkuBatches(view.rowsForSku(rows, group.product_sku), filterPlatform());
    return `<tr class="po-sku-details"><td colspan="4"><table class="sku-detail"><thead><tr><th>PO</th><th>销售订单数</th><th>售后订单数</th><th>售后率</th></tr></thead><tbody>${batches.map(skuBatchHtml).join('')}</tbody></table></td></tr>`;
  }
  function skuGroupHtml(group) {
    const metric = group.metric;
    const other = filterPlatform() === 'all' && group.other_platform_sold_orders
      ? ` <small>（其他平台 ${num(group.other_platform_sold_orders)}）</small>` : '';
    return `<tr data-sku-group="${esc(group.product_sku)}"><td><button type="button" class="sku-toggle" data-sku="${esc(group.product_sku)}" aria-expanded="${expandedSku === group.product_sku}">${esc(view.formatSkuLabel(group.product_sku, group.display_name))} · ${group.batches.length} 个 PO</button></td><td>${num(metric.sold)}${other}</td><td>${metric.after == null ? '—' : num(metric.after)}</td><td class="rate">${rate(metric.rate)}</td></tr>`;
  }
  function poSkuDetailsHtml(po) {
    const skuRows = view.rowsForPo(data.batches, po);
    const poInboundTotal = view.inboundTotalForPo(data.batches, po);
    const aftersaleLabel = $('#estimate').checked ? '售后数量（含估算）' : '售后数量';
    return `<tr class="po-sku-details"><td colspan="7"><div class="sku-detail-wrap"><strong>${esc(po)} 下的 SKU 明细 · 入库总数 ${poInboundTotal == null ? '—' : num(poInboundTotal)}</strong><table class="sku-detail"><thead><tr><th>产品 SKU</th><th>入库数量</th><th>销售数量</th><th>${aftersaleLabel}</th><th>售后率</th></tr></thead><tbody>${skuRows.map(s => `<tr><td>${esc(view.formatSkuLabel(s.product_sku, s.display_name))}</td><td>${s.inbound_qty == null ? '—' : num(s.inbound_qty)}</td><td>${num(s.shipped_qty)}</td><td>${num(view.aftersaleCount(s))}${s.pending_count ? ` <small>（另有 ${num(s.pending_count)} 待分摊）</small>` : ''}</td><td>${rate(s.rate)}</td></tr>`).join('')}</tbody></table></div></td></tr>`;
  }
  function render() {
    const rows = filtered();
    if (viewMode === 'sku') {
      const groups = view.groupRowsBySku(rows, filterPlatform());
      const pages = Math.max(1, Math.ceil(groups.length / pageSize)); page = Math.min(page, pages - 1);
      const visible = groups.slice(page * pageSize, (page + 1) * pageSize);
      $('#viewTitle').textContent = 'SKU 看各批次';
      const salesLabel = filterPlatform() === 'amazon' ? 'Amazon 销售订单数' :
        filterPlatform() === 'wayfairnew' ? 'Wayfair 销售订单数' :
        filterPlatform() === 'other' ? '其他平台销售订单数' : 'Amazon + Wayfair 销售订单数';
      $('#rows').parentElement.querySelector('thead').innerHTML = `<tr><th>产品 SKU</th><th>${salesLabel}</th><th>售后订单数</th><th>售后率</th></tr>`;
      $('#rowCount').textContent = `${groups.length.toLocaleString()} 个 SKU`;
      $('#pageLabel').textContent = `${page + 1} / ${pages}`;
      $('#prev').disabled = page === 0; $('#next').disabled = page + 1 >= pages;
      $('#rows').innerHTML = visible.length ? visible.map(group => skuGroupHtml(group) + (expandedSku === group.product_sku ? skuDetailsHtml(group, rows) : '')).join('') : '<tr><td class="empty" colspan="4">没有符合筛选条件的 SKU</td></tr>';
      return;
    }
    $('#viewTitle').textContent = 'PO 看 SKU';
    $('#rows').parentElement.querySelector('thead').innerHTML = '<tr><th>PO号</th><th>入库单号</th><th>产品SKU</th><th>入库数量</th><th>PO 出售订单数</th><th>PO 售后订单数</th><th>售后率</th></tr>';
    const pages = Math.max(1, Math.ceil(rows.length / pageSize)); page = Math.min(page, pages - 1);
    const visible = rows.slice(page * pageSize, (page + 1) * pageSize);
    $('#rowCount').textContent = `${rows.length.toLocaleString()} 个 PO/SKU 行`;
    $('#pageLabel').textContent = `${page + 1} / ${pages}`;
    $('#prev').disabled = page === 0; $('#next').disabled = page + 1 >= pages;
    let expandedRendered = false;
    $('#rows').innerHTML = visible.length ? visible.map(b => {
      const row = rowHtml(b);
      if (!expandedRendered && expandedPo === b.po && b.po_status !== '未对应') {
        expandedRendered = true;
        return row + poSkuDetailsHtml(b.po);
      }
      return row;
    }).join('') : '<tr><td class="empty" colspan="7">没有符合筛选条件的批次</td></tr>';
  }
  function openBatch(code) {
    const b = data.batches.find(x => x.receiving_code === code); if (!b) return;
    selected = code; $('#dCode').textContent = code;
    $('#dPo').innerHTML = b.po_status === '未对应'
      ? `PO# <span class="badge unmatched">未对应</span>`
      : `PO# ${esc(b.po)} · ${b.po_status === '待确认' ? '<span class="badge confirm">待确认</span>' : '<span class="badge">已对应</span>'}`;
    $('#dStats').innerHTML = `<div class="dmini"><small>已出库数</small><b>${num(b.shipped_qty)}</b></div><div class="dmini"><small>归属售后</small><b>${num(b.attributed)}</b></div><div class="dmini"><small>售后率</small><b>${rate(b.rate)}</b></div>`;
    const monthly = b.monthly.slice().sort((a,c) => a.month.localeCompare(c.month));
    const max = Math.max(1, ...monthly.map(m => m.count));
    $('#monthly').innerHTML = monthly.length ? monthly.map(m => `<div class="monthcol"><div class="bar" style="height:${Math.max(4, m.count / max * 82)}px"></div>${esc(m.month.slice(5))}月<br>${num(m.count)}</div>`).join('') : '<div class="status">当前口径下暂无已归属售后</div>';
    const events = data.events.filter(e => e.receiving_codes.includes(code));
    $('#events').innerHTML = events.length ? events.map(e => `<div class="event"><span>${esc(e.date)} · ${e.status === '待分摊' ? '<span class="badge estimate">待分摊</span>' : '已归属'}</span><span>${esc(e.sku || 'SKU 未提供')}</span></div>`).join('') : '<div class="status">暂无关联售后记录</div>';
    $('#drawer').classList.add('open'); $('#drawerback').classList.add('open');
  }
  function close() { $('#drawer').classList.remove('open'); $('#drawerback').classList.remove('open'); selected = null; }
  function setError(message) { $('#alert').textContent = message; $('#alert').style.display = 'block'; $('#sourceStatus').textContent = '读取失败'; $('#rows').innerHTML = `<tr><td class="empty" colspan="7">${esc(message)}</td></tr>`; }
  function showAlert(message) { $('#alert').textContent = message; $('#alert').style.display = 'block'; }
  async function fetchJson(url, options = {}) {
    const res = await fetch(url, options);
    const contentType = res.headers.get('content-type') || '';
    const responseText = await res.text();
    if (!/\bapplication\/(?:[\w.+-]*\+)?json\b/i.test(contentType)) {
      const excerpt = responseText.trim().replace(/\s+/g, ' ').slice(0, 240);
      throw new Error(`接口返回非 JSON（HTTP ${res.status}，${contentType || '无 Content-Type'}）：${excerpt || '响应正文为空'}`);
    }
    let body;
    try { body = JSON.parse(responseText); }
    catch (_) { throw new Error(`接口 JSON 解析失败（HTTP ${res.status}）：${responseText.trim().slice(0, 240)}`); }
    if (!res.ok || body.ok === false) throw new Error(body.error || body.detail || `读取失败 (${res.status})`);
    return body;
  }
  async function loadSaved() {
    $('#sourceStatus').textContent = '读取本地结果…';
    try {
      const body = await fetchJson(`/api/batch-aftersale?estimate=${$('#estimate').checked ? 1 : 0}`, {cache:'no-store'});
      data = body; $('#alert').style.display = 'none';
      const unmatchedOutbound = Number(body.diagnostics?.outbound_order_unmatched_rows || 0);
      $('#outboundMismatch').textContent = `订单签出但订单表没有对应仓库订单号：${num(unmatchedOutbound)} 条记录（${num(body.diagnostics?.outbound_order_unmatched_distinct_ref_no || 0)} 个不同日志 ref_no）`;
      $('#outboundMismatch').hidden = false;
      const generated = body.generated_at ? new Date(body.generated_at).toLocaleString('zh-CN', {timeZone:'Asia/Taipei'}) : '未知';
      $('#generatedAt').textContent = `数据生成于 ${generated}（台北）`;
      $('#sourceStatus').textContent = `${body.source || '本地快照'} · Asia/Taipei`;
      $('#kBatches').textContent = num(body.summary.batches);
      $('#kAssigned').textContent = num(body.summary.uniquely_attributed);
      $('#kPending').textContent = num(body.summary.pending_allocation);
      $('#kUnassigned').textContent = num(body.summary.unassignable);
      $('#pendingHint').textContent = body.summary.estimate ? `已平均分摊估算 ${num(body.summary.estimated_fraction_total)} 条` : '不计入默认售后率';
      const before = body.summary_before_po_filter;
      const after = body.summary_after_po_filter || body.summary;
      if (before && after && Number.isFinite(Number(body.filtered_out_aftersales))) {
        const summaryText = s => `批次 ${num(s.batches)} · 已归属 ${num(s.uniquely_attributed)} · 待分摊 ${num(s.pending_allocation)} · 无法归属 ${num(s.unassignable)}`;
        $('#poFilterStats').textContent = `PO 筛选前：${summaryText(before)}；筛选后：${summaryText(after)}；被过滤掉的售后 ${num(body.filtered_out_aftersales)} 条`;
        $('#poFilterStats').hidden = false;
      } else {
        $('#poFilterStats').hidden = true;
      }
      const month = $('#month'), oldMonth = month.value;
      month.innerHTML = '<option value="all">全部月份</option>' + body.months.map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join('');
      if ([...month.options].some(o => o.value === oldMonth)) month.value = oldMonth;
      render(); if (selected) openBatch(selected);
    } catch (e) { setError(e.message || '读取数据失败'); }
  }
  async function pollRefreshStatus() {
    try {
      const status = await fetchJson('/api/batch-aftersale/status', {cache:'no-store'});
      if (status.state === 'running') {
        const step = status.step ? ` · ${status.step}` : '';
        const requests = Number.isFinite(Number(status.requests_sent)) ? ` · 已发请求 ${num(status.requests_sent)}` : '';
        const elapsed = Number.isFinite(Number(status.elapsed_seconds)) ? ` · 已用 ${num(status.elapsed_seconds)} 秒` : '';
        $('#sourceStatus').textContent = `${status.message || '后台读取中…'}${step}${requests}${elapsed}`;
        $('#refresh').disabled = true;
        setTimeout(pollRefreshStatus, 2000);
        return;
      }
      $('#refresh').disabled = false;
      if (status.state === 'failed') {
        $('#sourceStatus').textContent = '更新失败';
        showAlert(status.error || status.message || '读取失败');
      } else if (status.state === 'succeeded') {
        $('#sourceStatus').textContent = '更新完成';
        await loadSaved();
      } else {
        $('#sourceStatus').textContent = '可更新';
      }
    } catch (e) {
      $('#refresh').disabled = false;
      showAlert(e.message || '读取任务状态失败');
    }
  }
  async function startRefresh() {
    $('#refresh').disabled = true;
    $('#sourceStatus').textContent = '正在启动后台读取…';
    $('#alert').style.display = 'none';
    try {
      await fetchJson('/api/batch-aftersale/refresh', {method:'POST'});
      await pollRefreshStatus();
    } catch (e) {
      $('#refresh').disabled = false;
      showAlert(e.message || '无法启动更新');
      $('#sourceStatus').textContent = '更新失败';
    }
  }
  ['month','search','platform'].forEach(id => $(`#${id}`).addEventListener('input', () => { page = 0; render(); }));
  $('#platform').addEventListener('change', () => { page = 0; render(); });
  $('#viewPo').onclick = () => { viewMode = 'po'; page = 0; expandedSku = null; $('#viewSku').classList.remove('on'); $('#viewPo').classList.add('on'); render(); };
  $('#viewSku').onclick = () => { viewMode = 'sku'; page = 0; expandedPo = null; $('#viewPo').classList.remove('on'); $('#viewSku').classList.add('on'); render(); };
  $('#estimate').onchange = () => { page = 0; loadSaved(); };
  $('#high').onclick = () => { highOnly = !highOnly; page = 0; $('#high').classList.toggle('on', highOnly); render(); };
  $('#prev').onclick = () => { page = Math.max(0, page - 1); render(); };
  $('#next').onclick = () => { page += 1; render(); };
  $('#rows').addEventListener('click', event => {
    const skuToggle = event.target.closest('[data-sku]');
    if (skuToggle) {
      expandedSku = expandedSku === skuToggle.dataset.sku ? null : skuToggle.dataset.sku;
      render();
      return;
    }
    const toggle = event.target.closest('.sku-toggle');
    if (toggle) {
      event.stopPropagation();
      expandedPo = expandedPo === toggle.dataset.po ? null : toggle.dataset.po;
      render();
      return;
    }
    const row = event.target.closest('tr[data-receipt]');
    if (row) openBatch(row.dataset.receipt);
  });
  $('#refresh').onclick = startRefresh; $('#close').onclick = close; $('#drawerback').onclick = close;
  const initialSearch = new URLSearchParams(location.search).get('search');
  if (initialSearch) $('#search').value = initialSearch;
  loadSaved(); pollRefreshStatus();
})();
