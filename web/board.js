(function () {
  'use strict';

  function redirectStandaloneBoard(win) {
    if (!win || win.top !== win.self || !win.location || win.location.pathname !== '/board') return false;
    win.location.replace('/#board');
    return true;
  }

  if (typeof window !== 'undefined' && redirectStandaloneBoard(window)) return;

  function fmtUnits(v) {
    if (v === null || v === undefined || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    return n.toLocaleString('zh-CN');
  }

  function fmtRate(v) {
    if (v === null || v === undefined || v === '') return '—';
    var n = Number(v);
    if (!isFinite(n)) return '—';
    return n.toFixed(2) + '%';
  }

  function esc(s) {
    return String(s === null || s === undefined ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function sourceTextHtml(value, tagName) {
    var text = String(value === null || value === undefined ? '' : value);
    var tag = tagName || 'span';
    return '<' + tag + ' class="source-text" data-source-text="' + esc(text) + '">' +
      esc(text) + '<span class="source-translation" lang="zh-CN"></span></' + tag + '>';
  }

  function requestSourceTranslations(root) {
    if (!root || typeof root.querySelectorAll !== 'function' || typeof fetch !== 'function') return;
    var elements = Array.prototype.slice.call(root.querySelectorAll('.source-text[data-source-text]'));
    var grouped = new Map();
    elements.forEach(function (element) {
      if (element.getAttribute('data-translation-state')) return;
      var text = element.getAttribute('data-source-text') || '';
      if (!text) return;
      if (!grouped.has(text)) grouped.set(text, []);
      grouped.get(text).push(element);
    });
    var batch = Array.from(grouped.entries()).slice(0, 64);
    if (!batch.length) return;
    batch.forEach(function (entry) {
      entry[1].forEach(function (element) { element.setAttribute('data-translation-state', 'pending'); });
    });
    function mark(entries, state) {
      entries.forEach(function (entry) {
        entry[1].forEach(function (element) { element.setAttribute('data-translation-state', state); });
      });
    }
    function sendChunk(offset) {
      if (offset >= batch.length) return;
      var chunk = batch.slice(offset, offset + 16);
      fetch('/api/aftersale/translations', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ texts: chunk.map(function (entry) { return entry[0]; }) })
      }).then(function (response) {
        if (!response.ok) throw new Error('translation request failed');
        return response.json();
      }).then(function (result) {
        if (!result || !result.enabled) {
          mark(batch.slice(offset), 'disabled');
          return;
        }
        var translations = Array.isArray(result.translations) ? result.translations : [];
        chunk.forEach(function (entry, index) {
          var translated = typeof translations[index] === 'string' ? translations[index].trim() : '';
          entry[1].forEach(function (element) {
            var target = element.querySelector('.source-translation');
            if (target && translated) {
              target.textContent = '（中文：' + translated + '）';
              element.setAttribute('data-translation-state', 'done');
            } else {
              element.setAttribute('data-translation-state', 'failed');
            }
          });
        });
        sendChunk(offset + chunk.length);
      }).catch(function () {
        // Translation is optional; never log complaint text or block source display.
        mark(batch.slice(offset), 'failed');
      });
    }
    sendChunk(0);
  }

  function monthLabel(m) {
    if (!m) return '';
    var p = m.split('-');
    return p.length === 2 ? (parseInt(p[1], 10) + ' 月') : m;
  }

  function isoClock(s) {
    var m = /T(\d{2}:\d{2}:\d{2})/.exec(s || '');
    return m ? m[1] : '--:--:--';
  }

  function color(i) {
    var colors = ['#2f5d8a', '#d97706', '#2f7d5b', '#8b5cf6', '#0891b2', '#be185d'];
    return colors[(i || 0) % colors.length];
  }

  function teamShops(snapshot, view) {
    if (!snapshot || !snapshot.teams) return [];
    if (!view || view === 'all') return snapshot.teams;
    if (view === 'Wayfair') return snapshot.teams.filter(function (t) { return t.name === 'Wayfair'; });
    return snapshot.teams.filter(function (t) { return t.name === view; });
  }

  function currentSnapshot(state) {
    if (!state) return null;
    if (state.view === 'Wayfair') return state.wayfairSnapshot;
    if (state.view === 'Walmart') return state.walmartSnapshot;
    if (state.view === 'Independent') return state.independentSnapshot;
    return state.snapshot;
  }

  function snapshotPlatform(snapshot) {
    if (snapshot && snapshot.platform === 'Independent') return 'Independent';
    if (snapshot && snapshot.platform === 'Walmart') return 'Walmart';
    return snapshot && snapshot.platform === 'Wayfair' ? 'Wayfair' : 'Amazon';
  }

  function isWayfairSnapshot(snapshot) {
    return snapshotPlatform(snapshot) === 'Wayfair';
  }

  function isIndependentSnapshot(snapshot) {
    return snapshotPlatform(snapshot) === 'Independent';
  }

  function matchesSkuSearch(sku, query) {
    var q = String(query || '').trim().toLocaleLowerCase();
    if (!q) return true;
    var text = [sku && sku.display_name, sku && sku.sku, sku && sku.wf_part_number]
      .join(' ').toLocaleLowerCase();
    return text.indexOf(q) >= 0;
  }

  // Match Amazon's two-line SKU presentation wherever a catalog name is available.
  // When a platform has no catalog name in its snapshot, keep the SKU code readable.
  function renderSkuLabelHtml(sku, displayName) {
    var code = String(sku || '');
    var name = String(displayName || '').trim();
    var hasSeparateName = !!name && name !== code;
    if (!hasSeparateName) name = code || '—';
    return '<span class="amazon-sku-label"><span class="amazon-sku-name">' + esc(name) +
      '</span>' + (hasSeparateName && code ? '<span class="amazon-sku-code">' + esc(code) + '</span>' : '') + '</span>';
  }

  function findShop(snapshot, account) {
    var teams = snapshot.teams || [];
    for (var i = 0; i < teams.length; i++) {
      var shops = teams[i].shops || [];
      for (var j = 0; j < shops.length; j++) {
        if (shops[j].account === account) return shops[j];
      }
    }
    return null;
  }

  function teamNameOfShop(snapshot, account) {
    var teams = snapshot.teams || [];
    for (var i = 0; i < teams.length; i++) {
      var shops = teams[i].shops || [];
      for (var j = 0; j < shops.length; j++) {
        if (shops[j].account === account) return teams[i].name;
      }
    }
    return '';
  }

  function knownUnits(snapshot) {
    var total = 0;
    (snapshot.teams || []).forEach(function (t) {
      (t.shops || []).forEach(function (s) {
        total += s.units_known || 0;
      });
    });
    return total;
  }

  function gapShopCount(snapshot) {
    var c = 0;
    (snapshot.teams || []).forEach(function (t) {
      (t.shops || []).forEach(function (s) {
        var months = s.months || {};
        var keys = Object.keys(months);
        for (var i = 0; i < keys.length; i++) {
          if (months[keys[i]] === null) { c += 1; break; }
        }
      });
    });
    return c;
  }

  function heatStyle(v, maxVal) {
    if (v === null || v === undefined) return '';
    if (v === 0) return ' style="background:var(--fill)"';
    var pct = maxVal > 0 ? Math.round(Math.max(0, Math.min(1, v / maxVal)) * 80) + 5 : 5;
    return ' style="background:color-mix(in srgb, var(--accent) ' + pct + '%, var(--fill))"';
  }

  function rateNumber(row) {
    if (!row || row.rate === null || row.rate === undefined || row.rate === '') return null;
    if (Object.prototype.hasOwnProperty.call(row, 'denominator') && row.denominator !== null && row.denominator !== undefined) {
      var denominator = Number(row.denominator);
      if (!isFinite(denominator) || denominator <= 0) return null;
    }
    var value = Number(row.rate);
    return isFinite(value) ? value : null;
  }

  function compareRateRows(a, b) {
    var ar = rateNumber(a), br = rateNumber(b);
    if (ar === null && br !== null) return 1;
    if (ar !== null && br === null) return -1;
    if (ar !== null && br !== null && ar !== br) return br - ar;
    var an = Number(a && a.numerator), bn = Number(b && b.numerator);
    an = isFinite(an) ? an : -1;
    bn = isFinite(bn) ? bn : -1;
    if (an !== bn) return bn - an;
    var ak = String((a && (a.account || a.store || a.sku || a.month)) || '');
    var bk = String((b && (b.account || b.store || b.sku || b.month)) || '');
    return ak.localeCompare(bk);
  }

  function compareMonthRows(a, b) {
    var am = String((a && a.month) || '');
    var bm = String((b && b.month) || '');
    if (am !== bm) return am.localeCompare(bm);
    var aa = String((a && a.account) || '');
    var ba = String((b && b.account) || '');
    return aa.localeCompare(ba);
  }

  function storeRateSummary(snapshot, account) {
    var rows = snapshot && snapshot.aftersale && snapshot.aftersale.stores || [];
    for (var i = 0; i < rows.length; i++) {
      if (rows[i] && (rows[i].account || rows[i].store) === account) return rows[i];
    }
    var monthly = (snapshot && snapshot.aftersale && snapshot.aftersale.store_month) || [];
    var numerator = 0, denominator = 0, found = false;
    monthly.forEach(function (row) {
      if (!row || (row.account || row.store) !== account) return;
      if (typeof row.numerator !== 'number' || !isFinite(row.numerator) ||
          typeof row.denominator !== 'number' || !isFinite(row.denominator)) return;
      numerator += row.numerator;
      denominator += row.denominator;
      found = true;
    });
    return found ? { account: account, numerator: numerator, denominator: denominator,
      rate: denominator > 0 ? numerator / denominator * 100 : null } : null;
  }

  function productRateSummary(item) {
    var numerator = 0, denominator = 0, found = false;
    Object.keys((item && item.months) || {}).forEach(function (month) {
      var row = item.months[month];
      if (!row || typeof row.numerator !== 'number' || !isFinite(row.numerator) ||
          typeof row.denominator !== 'number' || !isFinite(row.denominator)) return;
      numerator += row.numerator;
      denominator += row.denominator;
      found = true;
    });
    return found ? { sku: item.sku, numerator: numerator, denominator: denominator,
      rate: denominator > 0 ? numerator / denominator * 100 : null } : { sku: item && item.sku, rate: null, numerator: null };
  }

  function aftersaleStoreMonth(snapshot, account, month) {
    var aftersale = snapshot && snapshot.aftersale;
    if (!aftersale || !aftersale.connected) return null;
    var rows = aftersale.store_month || [];
    for (var i = 0; i < rows.length; i++) {
      if (rows[i] && (rows[i].account || rows[i].store) === account && rows[i].month === month) {
        if (Object.prototype.hasOwnProperty.call(rows[i], 'rate')) return rows[i];
        var n = Number(rows[i].numerator), d = Number(rows[i].denominator);
        var rate = isFinite(n) && isFinite(d) && d > 0 ? Math.round(n * 10000 / d) / 100 : null;
        return { rate: rate, numerator: rows[i].numerator, denominator: rows[i].denominator,
          account: rows[i].account || rows[i].store, month: rows[i].month };
      }
    }
    return null;
  }

  /* Amazon 合计行：仅 Team 1/2/3 售后有效销量分母，排除 T01；缺失即未知 */
  function aggregateAmazonTotal(snapshot) {
    var aftersale = snapshot && snapshot.aftersale;
    if (!aftersale || !aftersale.connected) return null;
    var teams = snapshot.teams || [];
    var required = ['Team 1', 'Team 2', 'Team 3'];
    var accounts = [];
    var seen = Object.create(null);
    for (var ti = 0; ti < required.length; ti++) {
      var team = null;
      for (var k = 0; k < teams.length; k++) {
        if (teams[k] && teams[k].name === required[ti]) { team = teams[k]; break; }
      }
      if (!team) return null;
      var shops = Array.isArray(team.shops) ? team.shops : [];
      if (!shops.length) return null;
      for (var si = 0; si < shops.length; si++) {
        var acc = shops[si] && shops[si].account;
        if (!acc) return null;
        if (seen[acc]) continue;
        seen[acc] = true;
        accounts.push(acc);
      }
    }
    if (!accounts.length) return null;
    var months = Array.isArray(snapshot.months) ? snapshot.months : [];
    var rows = aftersale.store_month || [];
    function validCount(v) {
      return typeof v === 'number' && isFinite(v) && v >= 0;
    }
    var out = { months: {}, cumulative: null };
    var cumN = 0, cumD = 0, cumKnown = true;
    months.forEach(function (m) {
      var n = 0, d = 0, known = true;
      for (var ai = 0; ai < accounts.length; ai++) {
        var row = null;
        for (var ri = 0; ri < rows.length; ri++) {
          var r = rows[ri];
          if (r && (r.account || r.store) === accounts[ai] && r.month === m) { row = r; break; }
        }
        if (!row || !validCount(row.numerator) || !validCount(row.denominator)) { known = false; break; }
        n += row.numerator;
        d += row.denominator;
      }
      if (!known) {
        out.months[m] = { known: false, numerator: null, denominator: null, rate: null };
        cumKnown = false;
      } else {
        out.months[m] = { known: true, numerator: n, denominator: d, rate: d > 0 ? n / d * 100 : null };
        cumN += n; cumD += d;
      }
    });
    if (cumKnown) out.cumulative = { known: true, numerator: cumN, denominator: cumD };
    else out.cumulative = { known: false, numerator: null, denominator: null };
    return out;
  }

  /* Amazon 合计行月度下钻：按 SKU 汇总所选月份（Team 1/2/3，排除 T01） */
  function aggregateAmazonSkuMonths(snapshot) {
    if (isWayfairSnapshot(snapshot)) {
      return { connected: false, catalog_available: false, items: [], names: Object.create(null) };
    }
    var connected = !!(snapshot && snapshot.aftersale && snapshot.aftersale.connected);
    var catalogAvailable = Array.isArray(snapshot && snapshot.products);
    var names = Object.create(null);
    var skuMap = Object.create(null);
    var order = [];

    function initSku(sku) {
      if (!skuMap[sku]) {
        var rec = { sku: sku, months: {} };
        skuMap[sku] = rec;
        order.push(sku);
      }
      return skuMap[sku];
    }

    if (catalogAvailable) {
      snapshot.products.forEach(function (product) {
        if (!product || product.t01 === true || !product.sku) return;
        var sku = String(product.sku);
        initSku(sku);
        names[sku] = product.display_name || '';
      });
    }

    var allowedMonths = (snapshot && Array.isArray(snapshot.months)) ? snapshot.months.slice() : [];
    function monthAllowed(month) {
      return allowedMonths.indexOf(month) >= 0;
    }

    var required = ['Team 1', 'Team 2', 'Team 3'];
    var accounts = Object.create(null);
    if (Array.isArray(snapshot && snapshot.teams)) {
      snapshot.teams.forEach(function (t) {
        if (!t || required.indexOf(t.name) < 0) return;
        (Array.isArray(t.shops) ? t.shops : []).forEach(function (shop) {
          var acc = shop && shop.account;
          if (acc) accounts[acc] = true;
        });
      });
    }

    if (!connected) {
      return { connected: connected, catalog_available: catalogAvailable, items: order.map(function (sku) { return skuMap[sku]; }), names: names };
    }

    var rows = (snapshot && snapshot.aftersale && snapshot.aftersale.sku_store_month) || [];
    function isValidCount(val) {
      return typeof val === 'number' && isFinite(val) && val >= 0;
    }
    rows.forEach(function (r) {
      if (!r) return;
      var acc = r.account || r.store;
      if (!acc || !accounts[acc]) return;
      var sku = r.sku;
      var month = r.month;
      if (!sku || !month) return;
      sku = String(sku);
      month = String(month);
      if (!monthAllowed(month)) return;
      if (!skuMap[sku]) return;
      var skuRec = skuMap[sku];
      if (!isValidCount(r.numerator) || !isValidCount(r.denominator)) {
        if (!skuRec.months[month]) {
          skuRec.months[month] = { numerator: null, denominator: null, rate: null };
        } else {
          skuRec.months[month].numerator = null;
          skuRec.months[month].denominator = null;
          skuRec.months[month].rate = null;
        }
        return;
      }
      if (!skuRec.months[month]) {
        skuRec.months[month] = { numerator: 0, denominator: 0, rate: null };
      }
      var m = skuRec.months[month];
      if (m.numerator === null || m.denominator === null) return;
      m.numerator += Number(r.numerator);
      m.denominator += Number(r.denominator);
      m.rate = m.denominator > 0 ? m.numerator / m.denominator * 100 : null;
    });

    var items = order.map(function (sku) { return skuMap[sku]; });
    return { connected: connected, catalog_available: catalogAvailable, items: items, names: names };
  }

  function renderBannerHtml(snapshot) {
    if (!snapshot) return '<span class="live"><i></i><span>暂无数据</span></span>';
    var time = isoClock(snapshot.fetched_at || snapshot.last_success_at);
    return '<span class="live"><i></i><span>数据读取于 ' + esc(time) + '</span> · 当前月 ' +
      esc(snapshot.current_month || '') +
      (snapshot.current_month_partial ? ' 截至读取时点' : '') + '</span>';
  }

  function renderStaleHtml(lastSuccess, error) {
    return '<div class="note warn">读取失败，当前显示 ' + esc(lastSuccess || '') +
      ' 的数据：' + esc(error || '') + '</div>';
  }

  function renderKpis(snapshot, view) {
    var platform = snapshotPlatform(snapshot);
    var isWf = platform === 'Wayfair';
    var known = knownUnits(snapshot);
    var gap = gapShopCount(snapshot);
    var aftersale = snapshot.aftersale || {};
    var aftersaleRate = '—';
    if (aftersale.connected) {
      var teamName = view && view !== 'all' && view !== 'Wayfair' ? view : null;
      if (teamName) {
        var teamRow = null;
        (aftersale.teams || []).forEach(function (t) {
          if (t && t.name === teamName) teamRow = t;
        });
        if (teamRow && teamRow.rate !== null && teamRow.rate !== undefined) {
          aftersaleRate = fmtRate(teamRow.rate);
        }
      } else if (aftersale.total && aftersale.total.rate !== null && aftersale.total.rate !== undefined) {
        aftersaleRate = fmtRate(aftersale.total.rate);
      }
    }
    var aftersaleMessage;
    if (isWf) {
      aftersaleMessage = (snapshot.aftersale && snapshot.aftersale.message) ||
        '售后率和原因来自已批准归并，未接入时显示—，不按 0% 计算';
    } else {
      aftersaleMessage = (snapshot.aftersale && snapshot.aftersale.message) ||
        '售后分子和原因尚未接入多维表格,售后率显示“—”,不按 0% 计算';
    }
    if (isWf) {
      return '<div class="kpis">' +
        '<div class="kpi"><small>Wayfair 已知销量合计</small><strong>' + fmtUnits(known) +
        '</strong><span>仅已归属 Wayfair玺家 的已知销量</span></div>' +
        '<div class="kpi"><small>Wayfair 售后率</small><strong>' + esc(aftersaleRate) +
        '</strong><span>' + esc(aftersaleMessage) + '</span></div>' +
        '<div class="kpi"><small>有缺口的店铺数</small><strong>' + gap +
        '</strong><span>存在缺失月份或不完整格</span></div></div>';
    }
    return '<div class="kpis">' +
      '<div class="kpi"><small>Amazon 已知销量合计</small><strong>' + fmtUnits(known) +
      '</strong><span>仅已归属 Team 的已知销量</span></div>' +
      '<div class="kpi"><small>Amazon 售后率</small><strong>' + esc(aftersaleRate) + '</strong><span>' +
      esc(aftersaleMessage) + '</span></div>' +
      '<div class="kpi"><small>有缺口的店铺数</small><strong>' + gap +
      '</strong><span>存在缺失月份或不完整格</span></div></div>';
  }

  function renderNavHtml(state) {
    state = state || {};
    var sections = [
      ['概览', [['all', 'Amazon 概览'], ['Wayfair', 'Wayfair 概览'], ['Walmart', 'WALMART 概览'], ['Independent', 'SHOPIFY 概览']]],
      ['AMAZON', [['Team 1', 'Team 1'], ['Team 2', 'Team 2'], ['Team 3', 'Team 3']]]
    ];
    return sections.map(function (sec) {
      var h = '<small>' + esc(sec[0]) + '</small>';
      sec[1].forEach(function (it) {
        var on = state.view === it[0] && !state.shop;
        h += '<button data-bind="nav" data-view="' + esc(it[0]) + '" class="' +
          (on ? 'on' : '') + '">' + esc(it[1]) + '</button>';
      });
      return h;
    }).join('');
  }

  function aggregateProductMonths(snapshot, teamName) {
    var connected = !!(snapshot && snapshot.aftersale && snapshot.aftersale.connected);
    var catalogAvailable = Array.isArray(snapshot && snapshot.products);
    var names = Object.create(null);
    var skuMap = Object.create(null);
    var order = [];

    function initSku(sku) {
      if (!skuMap[sku]) {
        var rec = { sku: sku, months: {}, sales: {} };
        skuMap[sku] = rec;
        order.push(sku);
      }
      return skuMap[sku];
    }

    var wayfair = snapshotPlatform(snapshot) === 'Wayfair';
    var allowedTeams = wayfair ? { 'Wayfair': true } : { 'Team 1': true, 'Team 2': true, 'Team 3': true };
    var allowedMonths = (snapshot && Array.isArray(snapshot.months) && snapshot.months.length)
      ? snapshot.months.slice().sort()
      : (wayfair ? [] : ['2026-04', '2026-05', '2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11']);
    function monthAllowed(month) {
      if (wayfair) return allowedMonths.indexOf(month) >= 0;
      return month >= '2026-04' && month <= '2026-11';
    }

    if (catalogAvailable) {
      snapshot.products.forEach(function (product) {
        if (!product || product.t01 === true || !product.sku) return;
        var sku = String(product.sku);
        initSku(sku);
        names[sku] = product.display_name || '';
      });
    }

    if (Array.isArray(snapshot && snapshot.teams)) {
      snapshot.teams.forEach(function (t) {
        if (!t || !allowedTeams[t.name]) return;
        var shops = Array.isArray(t.shops) ? t.shops : [];
        shops.forEach(function (shop) {
          var skus = Array.isArray(shop && shop.skus) ? shop.skus : [];
          skus.forEach(function (s) {
            if (!s || !s.sku) return;
            var sku = String(s.sku);
            if (!skuMap[sku]) return;
            var skuRec = skuMap[sku];
            if (!s.sold || typeof s.sold !== 'object') return;
            Object.keys(s.sold).forEach(function (month) {
              if (!monthAllowed(month)) return;
              var val = Number(s.sold[month]);
              if (typeof s.sold[month] === 'number' && isFinite(val) && val >= 0) {
                skuRec.sales[month] = (skuRec.sales[month] || 0) + val;
              }
            });
          });
        });
      });
    }

    if (!connected) {
      return { connected: connected, catalog_available: catalogAvailable, items: order.map(function (sku) { return skuMap[sku]; }), names: names };
    }

    var rows = (snapshot && snapshot.aftersale && snapshot.aftersale.sku_store_month) || [];
    function isValidCount(val) {
      return typeof val === 'number' && isFinite(val) && val >= 0;
    }
    rows.forEach(function (r) {
      if (!r) return;
      if (wayfair) {
        if (r.team !== 'Wayfair') return;
      } else {
        if (r.team !== 'Team 1' && r.team !== 'Team 2' && r.team !== 'Team 3') return;
      }
      var sku = r.sku;
      var month = r.month;
      if (!sku || !month) return;
      sku = String(sku);
      month = String(month);
      if (!monthAllowed(month)) return;
      if (!skuMap[sku]) return;
      if (!isValidCount(r.numerator) || !isValidCount(r.denominator)) return;
      var n = Number(r.numerator);
      var d = Number(r.denominator);
      var skuRec = skuMap[sku];
      if (!skuRec.months[month]) {
        skuRec.months[month] = { numerator: 0, denominator: 0, rate: null };
      }
      var m = skuRec.months[month];
      m.numerator += n;
      m.denominator += d;
      if (m.denominator > 0) {
        m.rate = m.numerator / m.denominator * 100;
      } else {
        m.rate = null;
      }
    });

    var items = order.map(function (sku) {
      return skuMap[sku];
    });

    return { connected: connected, catalog_available: catalogAvailable, items: items, names: names };
  }

  function aggregateProductReasons(snapshot, sku, month) {
    var connected = !!(snapshot && snapshot.aftersale && snapshot.aftersale.connected &&
      snapshot.aftersale.reasons && snapshot.aftersale.reasons.connected);
    if (!connected || !snapshot || !sku || !month) {
      return { connected: connected, items: [], subcategory_items: [] };
    }
    var wayfair = snapshotPlatform(snapshot) === 'Wayfair';
    var allowedTeams = wayfair ? { 'Wayfair': true } : { 'Team 1': true, 'Team 2': true, 'Team 3': true };
    var teamAccounts = Object.create(null);
    if (Array.isArray(snapshot.teams)) {
      snapshot.teams.forEach(function (t) {
        if (t && allowedTeams[t.name]) {
          (t.shops || []).forEach(function (s) {
            if (s && s.account) teamAccounts[s.account] = true;
          });
        }
      });
    }
    var primary = Object.create(null);
    var secondary = Object.create(null);
    var fieldPrimary = Object.create(null);
    var fieldSecondary = Object.create(null);
    var items = Array.isArray(snapshot.aftersale.reasons.items) ? snapshot.aftersale.reasons.items : [];
    var subcategoryItems = Array.isArray(snapshot.aftersale.reasons.subcategory_items) ? snapshot.aftersale.reasons.subcategory_items : [];
    var fieldItems = (!wayfair && Array.isArray(snapshot.aftersale.reasons.field_items)) ? snapshot.aftersale.reasons.field_items : [];
    var fieldDetailItems = (!wayfair && Array.isArray(snapshot.aftersale.reasons.field_detail_items))
      ? snapshot.aftersale.reasons.field_detail_items : [];
    items.forEach(function (r) {
      if (!r || !teamAccounts[r.account] || String(r.sku) !== String(sku) || String(r.month) !== String(month)) return;
      if (!r.category || typeof r.count !== 'number' || !isFinite(r.count) || r.count <= 0) return;
      primary[r.category] = (primary[r.category] || 0) + r.count;
    });
    subcategoryItems.forEach(function (r) {
      if (!r || !teamAccounts[r.account] || String(r.sku) !== String(sku) || String(r.month) !== String(month)) return;
      if (!r.category || !r.subcategory || typeof r.count !== 'number' || !isFinite(r.count) || r.count <= 0) return;
      var k = JSON.stringify([r.category, r.subcategory]);
      secondary[k] = (secondary[k] || 0) + r.count;
    });
    fieldItems.forEach(function (r) {
      if (!r || !teamAccounts[r.account] || String(r.sku) !== String(sku) || String(r.month) !== String(month)) return;
      if (!r.category || typeof r.count !== 'number' || !isFinite(r.count) || r.count <= 0) return;
      fieldPrimary[r.category] = (fieldPrimary[r.category] || 0) + r.count;
    });
    fieldDetailItems.forEach(function (r) {
      if (!r || !teamAccounts[r.account] || String(r.sku) !== String(sku) || String(r.month) !== String(month)) return;
      if (!r.category || !r.subcategory || typeof r.count !== 'number' || !isFinite(r.count) || r.count <= 0) return;
      var k = JSON.stringify([r.category, r.subcategory]);
      fieldSecondary[k] = (fieldSecondary[k] || 0) + r.count;
    });
    var total = 0;
    Object.keys(primary).forEach(function (category) {
      var count = primary[category];
      if (typeof count === 'number' && isFinite(count) && count > 0) total += count;
    });
    var primaryOut = Object.keys(primary).map(function (category) {
      var count = primary[category];
      var share = total > 0 ? count / total * 100 : 0;
      return { category: category, count: count, share: share };
    }).sort(function (a, b) { return b.share - a.share; });
    var secondaryOut = Object.keys(secondary).map(function (k) {
      var parts = JSON.parse(k);
      var category = parts[0];
      var subcategory = parts[1];
      var count = secondary[k];
      var parentCount = primary[category] || 0;
      var share = parentCount > 0 ? count / parentCount * 100 : 0;
      return { category: category, subcategory: subcategory, count: count, share: share };
    }).sort(function (a, b) {
      if (a.category !== b.category) return a.category.localeCompare(b.category);
      return b.share - a.share;
    });
    var fieldTotal = 0;
    Object.keys(fieldPrimary).forEach(function (category) {
      var count = fieldPrimary[category];
      if (typeof count === 'number' && isFinite(count) && count > 0) fieldTotal += count;
    });
    var fieldOut = Object.keys(fieldPrimary).map(function (category) {
      var count = fieldPrimary[category];
      var share = fieldTotal > 0 ? count / fieldTotal * 100 : 0;
      return { category: category, count: count, share: share };
    }).sort(function (a, b) { return b.share - a.share; });
    var fieldDetailOut = Object.keys(fieldSecondary).map(function (k) {
      var parts = JSON.parse(k);
      var category = parts[0], subcategory = parts[1], count = fieldSecondary[k];
      var parentCount = fieldPrimary[category] || 0;
      return { category: category, subcategory: subcategory, count: count,
        share: parentCount > 0 ? count / parentCount * 100 : 0 };
    }).sort(function (a, b) {
      if (a.category !== b.category) return a.category.localeCompare(b.category);
      return b.count - a.count || a.subcategory.localeCompare(b.subcategory);
    });
    var out = { connected: true, items: primaryOut, subcategory_items: secondaryOut };
    if (!wayfair && Array.isArray(snapshot.aftersale.reasons.field_items)) out.field_items = fieldOut;
    if (!wayfair && Array.isArray(snapshot.aftersale.reasons.field_detail_items)) out.field_detail_items = fieldDetailOut;
    return out;
  }

  function renderProductReasonTooltipHtml(snapshot, sku, month) {
    var aggregated = aggregateProductReasons(snapshot, sku, month);
    var isWayfair = snapshotPlatform(snapshot) === 'Wayfair';
    var productName = '';
    if (snapshot && Array.isArray(snapshot.products)) {
      snapshot.products.forEach(function (p) {
        if (p && String(p.sku) === String(sku)) productName = p.display_name || '';
      });
    }
    var displayName = productName && productName !== sku ? productName + '（' + sku + '）' : sku;
    var rateVal = null;
    var productMonths = aggregateProductMonths(snapshot);
    productMonths.items.forEach(function (item) {
      if (String(item.sku) === String(sku) && item.months[month]) rateVal = item.months[month].rate;
    });
    var h = '<div class="product-tip-content"><b>' + esc(displayName) + '</b><br>' +
      esc(month) + ' · 售后率 ' + fmtRate(rateVal) + '<br>';
    var isNewContract = snapshotPlatform(snapshot) !== 'Wayfair' && Array.isArray(aggregated.field_items);
    var fieldItems = isNewContract ? aggregated.field_items : [];
    if (!aggregated.connected || (!aggregated.items.length && !fieldItems.length)) {
      h += '<span class="nac">—</span>';
      if (!aggregated.connected && snapshot && snapshot.aftersale && snapshot.aftersale.reasons) {
        h += '<div class="tip-note">' + esc(snapshot.aftersale.reasons.message || '售后原因未接入') + '</div>';
      }
      h += '<button type="button" class="tip-close" aria-label="关闭">×</button></div>';
      return h;
    }
    h += '<div class="tip-reasons">';
    if (isNewContract && !aggregated.items.length) {
      h += '<div class="tip-section-label">原始售后日期：2026年10月前</div>';
      h += '<div class="nac">—</div>';
    }
    if (aggregated.items.length) {
      if (isNewContract) h += '<div class="tip-section-label">原始售后日期：2026年10月前</div>';
      aggregated.items.forEach(function (r) {
        h += '<div>' + esc(r.category) + '：' + fmtRate(r.share) + '</div>';
        var children = aggregated.subcategory_items.filter(function (c) {
          return c.category === r.category;
        });
        if (children.length) {
          h += '<details class="tip-child"><summary>' + (isWayfair ? '二级原因（占该一级类别）' : '原文 / Original text（占该一级类别 / share）') + '</summary><div class="tip-child-list">';
          children.forEach(function (c) {
            h += '<div>' + (isWayfair ? esc(c.subcategory) : sourceTextHtml(c.subcategory, 'span')) +
              '：' + fmtRate(c.share) + '（' + fmtUnits(c.count) + ' 条）</div>';
          });
          h += '</div></details>';
        } else {
          h += '<div class="tip-child nac">二级原因未接入</div>';
        }
      });
    }
    if (isNewContract && !fieldItems.length && aggregated.items.length) {
      h += '<div class="tip-section-label">原始售后日期：2026年10月起</div>';
      h += '<div class="nac">—</div>';
    }
    if (isNewContract && fieldItems.length) {
      h += '<div class="tip-section-label">原始售后日期：2026年10月起</div>';
      fieldItems.forEach(function (r) {
        h += '<div>' + esc(r.category) + '：' + fmtRate(r.share) + '（' + fmtUnits(r.count) + ' 条）</div>';
        var fieldChildren = (aggregated.field_detail_items || []).filter(function (c) {
          return c.category === r.category;
        });
        if (fieldChildren.length) {
          h += '<details class="tip-child"><summary>原文 / Original text</summary><div class="tip-child-list">';
          fieldChildren.forEach(function (c) {
            h += '<div>' + sourceTextHtml(c.subcategory || '未注明 / Unspecified', 'span') +
              '（' + fmtUnits(c.count) + ' 条）</div>';
          });
          h += '</div></details>';
        }
      });
      h += '<div class="tip-note">占比按原因次数计算；售后分子仍每条记录计1。</div>';
    }
    h += '</div><button type="button" class="tip-close" aria-label="关闭">×</button></div>';
    return h;
  }

  function renderProductMonthsHtml(snapshot, state) {
    state = state || {};
    var wayfair = snapshotPlatform(snapshot) === 'Wayfair';
    var months = wayfair
      ? ((snapshot && snapshot.months) || []).slice().sort()
      : ['2026-04', '2026-05', '2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11'];
    if (!months.length) return '<div class="warnbox">暂无月份数据</div>';
    var aggregated = aggregateProductMonths(snapshot);
    var allItems = aggregated.items || [];
    var query = state.productQuery || '';
    var filtered = allItems.filter(function (item) {
      if (!query || !query.trim()) return true;
      var q = query.trim().toLocaleLowerCase();
      var label = ((aggregated.names[item.sku] || '') + ' ' + item.sku).toLocaleLowerCase();
      return label.indexOf(q) >= 0;
    });
    filtered.sort(function (a, b) {
      return compareRateRows(productRateSummary(a), productRateSummary(b));
    });
    var perPage = 6;
    var total = filtered.length;
    var pages = Math.max(1, Math.ceil(total / perPage));
    var page = Math.max(1, Math.min(state.productPage || 1, pages));
    state.productPage = page;
    var sliceStart = (page - 1) * perPage;
    var pageItems = filtered.slice(sliceStart, sliceStart + perPage);
    if (!aggregated.catalog_available) {
      return '<div class="warnbox">产品目录尚未接入</div>';
    }
    var controls = '<div class="product-controls"><form data-bind="product-search">' +
      '<label for="product-query">搜索产品</label>' +
      '<input id="product-query" type="search" data-bind="product-query" value="' + esc(query || '') + '" placeholder="产品名称或 SKU 编码" autocomplete="off">' +
      '<button type="submit">搜索</button>' +
      '</form>' +
      '<div class="product-page-nav"><button type="button" data-bind="product-page" data-delta="-1"' +
      (page <= 1 ? ' disabled' : '') + '>上一页</button>' +
      '<span>第 ' + page + ' / ' + pages + ' 页 · 共 ' + total + ' 个产品</span>' +
      '<button type="button" data-bind="product-page" data-delta="1"' +
      (page >= pages ? ' disabled' : '') + '>下一页</button></div></div>';
    if (!allItems.length) {
      return controls + (wayfair ? '<div class="warnbox">配对表没有可展示的 Wayfair 产品</div>' : '<div class="warnbox">配对表没有可展示的亚马逊产品</div>');
    }
    if (!pageItems.length) {
      return controls + '<div class="warnbox">搜索没有匹配的 SKU，请清除搜索条件后重试</div>';
    }
    var intro = wayfair
      ? '<div class="product-intro">产品×月份：Wayfair/玺家；月份随 Wayfair 快照明细动态展示；销量0保留0，分母为0或未知时售后率为—且折线留空；有销量且无售后才是0%。悬停或点击数据点查看售后原因，按 Esc 关闭悬停提示。</div>'
      : '<div class="product-intro">产品×月份：全部亚马逊，不随 Team 筛选；固定2026年4–11月；销量0保留0，分母为0或未知时售后率为—且折线留空；有销量且无售后才是0%。悬停或点击数据点查看售后原因，按 Esc 关闭悬停提示。</div>';
    var h = intro;
    if (!aggregated.connected) {
      h += '<div class="warnbox">' + (wayfair
        ? '售后率和原因来自已批准归并，未接入时显示—，不按 0% 计算'
        : '售后分子和原因尚未接入多维表格，售后率显示“—”，不按 0% 计算') + '</div>';
    }
    h += controls;
    h += '<div class="product-cards">';
    pageItems.forEach(function (item, idx) {
      var values = months.map(function (m) {
        var rec = item.months[m];
        return rec ? rec.rate : null;
      });
      var series = [{
        name: item.sku,
        color: color(idx),
        values: values
      }];
      var metadataName = aggregated.names[item.sku];
      var overall = productRateSummary(item);
      var label = (wayfair ? 'Wayfair ' : '全部亚马逊 ') + (metadataName || item.sku) + ' 售后率折线图';
      h += '<div class="card product-card"><h3>' + renderSkuLabelHtml(item.sku, metadataName) + '</h3>' +
        '<div class="product-overall-rate">累计售后率 <strong>' + fmtRate(overall.rate) + '</strong></div>' +
        '<div class="chart" data-chart="rate" data-product-chart="1" data-sku="' + esc(item.sku) + '">' +
        renderLineChartHtml(series, months, { fmt: fmtRate, label: label, product: true }) +
        '</div>' +
        '<details class="diag product-details"><summary>查看月度明细</summary>' +
        '<div class="product-table-wrap"><table class="product-month-table"><thead><tr><th>月份</th><th>售后件数</th><th>销量（已知）</th><th>售后率</th></tr></thead><tbody>' +
        months.map(function (m) {
          var rec = item.months[m];
          var num = rec && rec.numerator != null ? rec.numerator : '—';
          var den;
          if (rec && rec.denominator != null) {
            den = rec.denominator;
          } else {
            var saleVal = item.sales[m];
            den = (typeof saleVal === 'number' && isFinite(saleVal)) ? saleVal : '—';
          }
          var rate = rec && rec.rate != null ? fmtRate(rec.rate) : '—';
          return { month: m, rate: rec ? rec.rate : null, numerator: rec ? rec.numerator : null,
            html: '<tr><td>' + m + '</td><td>' + num + '</td><td>' + den + '</td><td class="rate-emphasis">' + rate + '</td></tr>' };
        }).sort(compareMonthRows)
          .map(function (row) { return row.html; }).join('') +
        '</tbody></table></div><p class="tip-note">折线和明细表均按自然月从早到晚展示。</p>' +
        '</details>' +
        (values.every(function (v) { return v === null; }) ? '<p class="all-gap">暂无可计算的月度售后率，缺失月份保留空档</p>' : '') +
        '</div>';
    });
    h += '</div>';
    return h;
  }

  function renderAmazonMonthDetailHtml(snapshot, state) {
    state = state || {};
    if (isWayfairSnapshot(snapshot)) return '';
    var month = state.amazonMonth;
    var aggregated = aggregateAmazonSkuMonths(snapshot);
    var months = (snapshot && Array.isArray(snapshot.months)) ? snapshot.months.slice() : [];
    var totalAgg = aggregateAmazonTotal(snapshot);
    var h = '<div class="amazon-month-detail">';
    h += '<div class="crumb"><button type="button" data-bind="amazon-back">← 返回矩阵</button>' +
      '<span>/</span><span>Amazon 合计</span><span>/</span><b>' + esc(month || '') + '</b></div>';
    h += '<div class="chips">' + months.map(function (m) {
      var known = !!(totalAgg && totalAgg.months && totalAgg.months[m] && totalAgg.months[m].known);
      return '<button type="button" data-bind="amazon-month" data-month="' + esc(m) + '" class="' +
        (m === month ? 'on' : '') + '"' + (known ? '' : ' disabled') + '>' + esc(m) + '</button>';
    }).join('') + '</div>';
    h += '<div class="product-intro">同一 SKU 合并 Amazon 各店数据；售后率按合并后的记录数和销量计算。' +
      '产品卡按全部月份合计售后率从高到低排序，同率按售后记录数从多到少，无率排最后。展示月份：' + esc(months.join('、')) + '。</div>';
    if (!aggregated.connected) {
      h += '<div class="warnbox">售后分子和原因尚未接入多维表格，售后率显示“—”，不按 0% 计算。</div>';
      h += '</div>';
      return h;
    }
    if (!aggregated.catalog_available) {
      h += '<div class="warnbox">产品目录尚未接入，无法展示产品明细。</div>';
      h += '</div>';
      return h;
    }
    var candidates = aggregated.items.filter(function (item) {
      var rec = item.months[month];
      return rec && rec.numerator !== null && rec.numerator > 0;
    });
    candidates.sort(function (a, b) {
      return compareRateRows(a.months[month], b.months[month]) || String(a.sku).localeCompare(String(b.sku));
    });
    var selected = null;
    if (state.amazonSku) {
      candidates.forEach(function (item) {
        if (String(item.sku) === String(state.amazonSku)) selected = item;
      });
    }
    h += '<div class="amazon-month-cols">';
    h += '<div class="amazon-month-list"><h3>' + esc(month || '') + ' 有售后的产品</h3>' +
      '<p>按该月售后率从高到低排序；同率按售后记录数从多到少。</p>';
    if (!candidates.length) {
      h += '<div class="warnbox">该月没有可展示的售后产品记录。</div>';
    } else {
      h += '<ul class="amazon-sku-list">';
      candidates.forEach(function (item) {
        var name = aggregated.names[item.sku];
        var isOn = selected && String(selected.sku) === String(item.sku);
        var rec = item.months[month];
        var numText = rec && rec.numerator !== null ? fmtUnits(rec.numerator) : '—';
        var denText = rec && rec.denominator !== null ? fmtUnits(rec.denominator) : '—';
        var rateText = rec && rec.rate !== null && rec.rate !== undefined ? fmtRate(rec.rate) : '—';
        h += '<li><button type="button" data-bind="amazon-sku" data-sku="' + esc(item.sku) + '" aria-pressed="' +
          (isOn ? 'true' : 'false') + '" class="' + (isOn ? 'on' : '') + '">' +
          renderSkuLabelHtml(item.sku, name) +
          '<span class="amazon-sku-metrics">售后记录 ' + numText + ' 条 · 销量 ' + denText + '</span>' +
          '<span class="rate-emphasis">' + rateText + '</span>' +
          '</button></li>';
      });
      h += '</ul>';
    }
    h += '</div>';
    h += '<div class="amazon-month-detail-panel">';
    if (!selected) {
      h += '<div class="warnbox">请选择产品查看该月售后原因与月度售后率。</div>';
    } else {
      var selName = aggregated.names[selected.sku];
      var selRec = selected.months[month];
      h += '<div class="card"><h3>' + renderSkuLabelHtml(selected.sku, selName) + ' · ' + esc(month || '') + ' 售后原因</h3>';
      h += '<p>跨店铺合计 · ' + esc(month || '') + ' · 售后记录 ' + fmtUnits(selRec ? selRec.numerator : null) +
        ' 条 / 售后有效销量分母 ' + fmtUnits(selRec ? selRec.denominator : null) +
        ' · 售后率 ' + fmtRate(selRec ? selRec.rate : null) + '</p>';
      var reasons = snapshot.aftersale && snapshot.aftersale.reasons;
      var reasonAgg = aggregateProductReasons(snapshot, selected.sku, month);
      var subcategoryItems = (reasonAgg.subcategory_items || []).map(function (c) {
        return {
          account: '__amazon_total__',
          sku: selected.sku,
          month: month,
          category: c.category,
          subcategory: c.subcategory,
          count: c.count,
          share: c.share
        };
      });
      var fieldDetailItems = (reasonAgg.field_detail_items || []).map(function (c) {
        return {
          account: '__amazon_total__',
          sku: selected.sku,
          month: month,
          category: c.category,
          subcategory: c.subcategory,
          count: c.count,
          share: c.share
        };
      });
      h += renderReasonSectionHtml({
        snapshot: snapshot,
        account: '__amazon_total__',
        sku: selected.sku,
        month: month,
        reasons: reasons,
        connected: reasonAgg.connected,
        parentItems: reasonAgg.items || [],
        subcategoryItems: subcategoryItems,
        fieldItems: reasonAgg.field_items || [],
        fieldDetailItems: fieldDetailItems
      });
      h += '</div>';
      h += '<div class="card"><h3>' + renderSkuLabelHtml(selected.sku, selName) + ' 月度售后率</h3>';
      var values = months.map(function (m) {
        var rec = selected.months[m];
        return rec && rec.rate !== null && rec.rate !== undefined ? rec.rate : null;
      });
      var series = [{ name: selected.sku, color: color(0), values: values }];
      h += '<div class="chart" data-chart="rate">' +
        renderLineChartHtml(series, months, { fmt: fmtRate, mark: months.indexOf(month), label: (selName || selected.sku) + ' 月度售后率折线图' }) +
        '</div>';
      h += '<div class="product-table-wrap"><table class="product-month-table"><thead><tr><th>月份</th><th>售后记录</th><th>售后有效销量分母</th><th>售后率</th></tr></thead><tbody>';
      months.map(function (m) {
        var rec = selected.months[m];
        var num = rec && rec.numerator !== null ? rec.numerator : '—';
        var den = rec && rec.denominator !== null ? rec.denominator : '—';
        var rate = rec && rec.rate !== null && rec.rate !== undefined ? fmtRate(rec.rate) : '—';
        return { month: m, rate: rec ? rec.rate : null, numerator: rec ? rec.numerator : null,
          html: '<tr><td>' + esc(m) + '</td><td>' + num + '</td><td>' + den + '</td><td class="rate-emphasis">' + rate + '</td></tr>' };
      }).sort(compareMonthRows)
        .forEach(function (row) { h += row.html; });
      h += '</tbody></table></div>';
      h += '<p class="tip-note">折线和明细表均按自然月从早到晚展示。</p>';
      h += '<p class="tip-note">占比按原因次数计算；售后分子仍每条记录计1。分母为0或未知时售后率为—，折线留空。</p>';
      h += '</div>';
    }
    h += '</div></div></div>';
    return h;
  }

  function renderMatrixHtml(snapshot, state) {
    state = state || {};
    if (!snapshot || snapshot.ok === false) return '<div class="warnbox">没有可用数据</div>';
    var wayfair = snapshotPlatform(snapshot) === 'Wayfair';
    if (state.view === 'Wayfair' && !wayfair) {
      return '<div class="warnbox">Wayfair数据未接入</div>';
    }
    var platform = wayfair ? 'Wayfair' : 'Amazon';
    if (state.view === 'Independent') {
      return '<div class="warnbox">SHOPIFY 尚未接入</div>';
    }
    var months = snapshot.months || [];
    if (!months.length) return '<div class="warnbox">暂无月份数据</div>';
    var teams = teamShops(snapshot, state.view);
    if (!teams.length) return '<div class="warnbox">该视图暂无店铺数据</div>';
    var amazonTotalForHeat = state.view === 'all' && !wayfair ? aggregateAmazonTotal(snapshot) : null;

    var maxRate = 0;
    if (snapshot.aftersale && snapshot.aftersale.connected) {
      (snapshot.aftersale.store_month || []).forEach(function (r) {
        if (r && r.rate !== null && r.rate !== undefined && isFinite(Number(r.rate))) {
          maxRate = Math.max(maxRate, Number(r.rate));
        }
      });
    }
    if (amazonTotalForHeat) {
      months.forEach(function (month) {
        var cell = amazonTotalForHeat.months[month];
        if (cell && cell.known && cell.rate !== null && cell.rate !== undefined && isFinite(Number(cell.rate))) {
          maxRate = Math.max(maxRate, Number(cell.rate));
        }
      });
    }

    // 汇总统计
    var totalKnown = 0;
    var totalUnpaired = 0;
    var hasUnknownUnpaired = false;
    teams.forEach(function (t) {
      (t.shops || []).forEach(function (s) { totalKnown += s.units_known || 0; });
      var up = t.unpaired_units;
      if (up === null || up === undefined) {
        hasUnknownUnpaired = true;
      } else {
        totalUnpaired += up || 0;
      }
    });
    var totalUnpairedDisplay = hasUnknownUnpaired ? null : totalUnpaired;

    var h = renderKpis(snapshot, state.view);
    if (state.view === 'all' || state.view === 'Wayfair') {
      h += '<div class="matrix-mode"><button type="button" data-bind="matrix-mode" data-mode="store" class="' +
        (state.matrixMode !== 'product' ? 'on' : '') + '">店铺×月份</button>' +
        '<button type="button" data-bind="matrix-mode" data-mode="product" class="' +
        (state.matrixMode === 'product' ? 'on' : '') + '">产品×月份</button></div>';
    }
    if ((state.view === 'all' || state.view === 'Wayfair') && state.matrixMode === 'product') {
      h += renderProductMonthsHtml(snapshot, state);
      return h;
    }
    if (state.view === 'all' && !wayfair && state.amazonMonth) {
      h += renderAmazonMonthDetailHtml(snapshot, state);
      return h;
    }
    var summaryTitle = state.view === 'all' ? 'Amazon 概览' : (wayfair ? 'Wayfair 概览' : esc(state.view));
    h += '<div class="matrix-summary"><strong>' + summaryTitle +
      '</strong> · 产品销量分母：' + fmtUnits(totalKnown) +
      ' · 店铺行按全月份合计售后率从高到低排序，无率排最后；同率按售后记录数从多到少。' +
      ' · 未配对数量：' + fmtUnits(totalUnpairedDisplay) +
      (snapshot.unpaired ? '（全局未配对 ' + fmtUnits(snapshot.unpaired.total_units) + '）' : '') +
      '</div>';

    h += '<table class="hm"><thead><tr><th></th>';
    h += months.map(function (m) { return '<th>' + monthLabel(m) + '</th>'; }).join('');
    h += '<th>累计销量（已知）</th><th>合计售后率</th></tr></thead><tbody>';
    if (state.view === 'all' && !wayfair) {
      var amazonTotal = amazonTotalForHeat;
      h += '<tr class="amazon-total"><th scope="row" class="n">Amazon 合计</th>';
      months.forEach(function (m) {
        var cell = amazonTotal && amazonTotal.months[m];
        if (!cell || !cell.known) {
          h += '<td class="rate-na" data-month="' + esc(m) + '" title="快照不完整，无法计算 Amazon 合计">—</td>';
        } else {
          var tip = 'Amazon 合计 ' + m + '：售后件数 ' + cell.numerator + ' / 售后有效销量分母 ' + cell.denominator +
            '（仅 Team 1/2/3 售后有效销量，排除 T01）';
          h += '<td' + heatStyle(Number(cell.rate), maxRate) + ' data-month="' + esc(m) + '" title="' + esc(tip) + '"><button type="button" data-bind="amazon-month" data-month="' + esc(m) + '" aria-label="' + esc('Amazon 合计 ' + m + ' 售后率 ' + fmtRate(cell.rate) + '，查看产品明细') + '"><span class="amazon-total-rate">' + fmtRate(cell.rate) + '</span><small class="amazon-total-counts">' + cell.numerator + '/' + cell.denominator + '</small></button></td>';
        }
      });
      var cum = amazonTotal && amazonTotal.cumulative;
      if (cum && cum.known) {
        h += '<td class="amazon-total-sales" title="' + esc('Amazon 合计累计：售后件数 ' + cum.numerator + ' / 售后有效销量分母 ' + cum.denominator + '（排除 T01）') + '">' + fmtUnits(cum.denominator) + '</td>';
      } else {
        h += '<td class="amazon-total-sales" title="快照不完整，累计分母未知">—</td>';
      }
      h += '<td class="rate-emphasis">' + fmtRate(cum && cum.known && cum.denominator > 0 ? cum.numerator / cum.denominator * 100 : null) + '</td>';
      h += '</tr>';
    }
    teams.forEach(function (team) {
      var teamKnown = 0;
      (team.shops || []).forEach(function (s) { teamKnown += s.units_known || 0; });
      var teamLabel = (wayfair && team.shops && team.shops.length)
        ? (team.shops[0].display_name || team.shops[0].account)
        : team.name;
      h += '<tr class="g"><td colspan="' + (months.length + 3) + '">' + esc(platform) + ' · ' +
        esc(teamLabel) + ' · 分母 ' + fmtUnits(teamKnown) +
        ' · 未配对 ' + fmtUnits(team.unpaired_units) + '</td></tr>';
      var sortedShops = (team.shops || []).slice().sort(function (a, b) {
        return compareRateRows(storeRateSummary(snapshot, a.account), storeRateSummary(snapshot, b.account));
      });
      sortedShops.forEach(function (shop) {
        var missing = 0;
        months.forEach(function (m) {
          var v = shop.months ? shop.months[m] : null;
          if (v === null) missing += 1;
        });
        h += '<tr><td class="n" title="' + esc(shop.account) + '">' +
          esc(shop.display_name || shop.account) + '</td>';
        months.forEach(function (m) {
          var v = shop.months ? shop.months[m] : null;
          if (v === null || v === undefined) {
            h += '<td class="na" title="销量缺失或范围待确认">—</td>';
          } else {
            var rateRow = aftersaleStoreMonth(snapshot, shop.account, m);
            var rate = rateRow ? rateRow.rate : null;
            var rateKnown = rate !== null && rate !== undefined && isFinite(Number(rate));
            h += '<td' + (rateKnown ? heatStyle(Number(rate), maxRate) : ' class="rate-na"') +
              '><button data-bind="matrix-cell" data-shop="' + esc(shop.account) +
              '" data-month="' + esc(m) + '" aria-label="' +
              esc(shop.account + ' ' + m + ' 售后率 ' + fmtRate(rate) + '，销量 ' + fmtUnits(v)) +
              '" title="售后率 ' + fmtRate(rate) + '；销量 ' + fmtUnits(v) + '">' +
              fmtRate(rate) + '</button></td>';
          }
        });
        h += '<td style="font-weight:600">' + fmtUnits(shop.units_known) +
          (missing > 0 ? ' <span class="warn">缺 ' + missing + ' 个月</span>' : '') +
          '</td><td class="rate-emphasis">' + fmtRate((storeRateSummary(snapshot, shop.account) || {}).rate) + '</td></tr>';
      });
    });
    h += '</tbody></table><div class="leg"><span>低售后率</span>' +
      '<b style="background:var(--fill)"></b>' +
      '<b style="background:color-mix(in srgb, var(--accent) 45%, var(--fill))"></b>' +
      '<b style="background:color-mix(in srgb, var(--accent) 85%, var(--fill))"></b>' +
      '<span>高售后率 · “—”表示售后率无有效快照或销量缺失 · 点击格子看销量明细</span></div>';
    if (state.view === 'all' && !wayfair) {
      h += '<div class="note">Amazon 合计累计销量为售后有效销量分母（排除 T01）；其他销量汇总可能包含 T01。</div>';
    }
    return h;
  }

  function renderAftersaleHtml(snapshot, state) {
    var aftersale = snapshot && snapshot.aftersale;
    var wayfair = snapshotPlatform(snapshot) === 'Wayfair';
    if (!aftersale || !aftersale.connected) {
      return '<div class="card"><h3>售后率（确认快照）</h3>' +
        '<div class="warnbox">' +
        esc((aftersale && aftersale.message) || (wayfair
          ? '售后率和原因来自已批准归并，未接入时显示—，不按 0% 计算'
          : '售后分子和原因尚未接入多维表格,售后率显示“—”,不按 0% 计算')) +
        '</div></div>';
    }
    var h = '<div class="card"><h3>售后率（只读实时聚合）</h3>' +
      '<p>' + esc(aftersale.message || '') +
      (aftersale.source_as_of ? ' 数据截至 ' + esc(aftersale.source_as_of) + '。' : '') +
      (wayfair ? ' 分母来自当前同一批只读 Wayfair 销量快照，过滤未配对 SKU，仅保留 Wayfair 已配对产品。' :
        ' 分母来自当前同一批只读销量快照，过滤未配对SKU和T01。') +
      ' 列表按售后率从高到低排序，同率按售后记录数从多到少，无率排最后。</p>';

    if (!wayfair) {
      // Team 汇总 (Amazon only)
      h += '<table class="sk"><thead><tr><th>Team</th><th>售后分子</th><th>销量分母</th><th>售后率</th></tr></thead><tbody>';
      (aftersale.teams || []).slice().sort(compareRateRows).forEach(function (t) {
        h += '<tr><td>' + esc(t.name) + '</td><td>' + fmtUnits(t.numerator) +
          '</td><td>' + fmtUnits(t.denominator) + '</td><td class="rate-emphasis">' + fmtRate(t.rate) + '</td></tr>';
      });
      if (aftersale.total) {
        h += '<tr style="font-weight:600"><td>合计</td><td>' + fmtUnits(aftersale.total.numerator) +
          '</td><td>' + fmtUnits(aftersale.total.denominator) + '</td><td>' +
          '<span class="rate-emphasis">' + fmtRate(aftersale.total.rate) + '</span></td></tr>';
      }
      h += '</tbody></table>';
    } else {
      h += '<table class="sk"><thead><tr><th>Wayfair 汇总</th><th>售后分子</th><th>销量分母</th><th>售后率</th></tr></thead><tbody>';
      var wfTot = aftersale.total || aftersale.summary;
      if (wfTot) {
        h += '<tr><td>Wayfair</td><td>' + fmtUnits(wfTot.numerator) +
          '</td><td>' + fmtUnits(wfTot.denominator) + '</td><td class="rate-emphasis">' + fmtRate(wfTot.rate) + '</td></tr>';
      } else {
        h += '<tr><td>Wayfair</td><td>—</td><td>—</td><td class="rate-emphasis">—</td></tr>';
      }
      h += '</tbody></table>';
    }

    // 店铺汇总
    h += '<h3>店铺售后率</h3><table class="sk"><thead><tr><th>店铺</th><th>' +
      (wayfair ? '平台' : 'Team') + '</th><th>售后分子</th><th>销量分母</th><th>售后率</th></tr></thead><tbody>';
    (aftersale.stores || []).slice().sort(compareRateRows).forEach(function (s) {
      h += '<tr><td>' + esc(s.account) + '</td><td>' + esc(s.team || '') +
        '</td><td>' + fmtUnits(s.numerator) + '</td><td>' + fmtUnits(s.denominator) +
        '</td><td class="rate-emphasis">' + fmtRate(s.rate) + '</td></tr>';
    });
    h += '</tbody></table>';

    // 店铺月度
    h += '<h3>店铺月度售后率</h3><table class="sk"><thead><tr><th>店铺</th><th>月份</th><th>售后分子</th><th>销量分母</th><th>售后率</th></tr></thead><tbody>';
    (aftersale.store_month || []).slice().sort(compareMonthRows).forEach(function (r) {
      h += '<tr><td>' + esc(r.account) + '</td><td>' + esc(r.month) +
        '</td><td>' + fmtUnits(r.numerator) + '</td><td>' + fmtUnits(r.denominator) +
        '</td><td class="rate-emphasis">' + fmtRate(r.rate) + '</td></tr>';
    });
    h += '</tbody></table>';

    // 选中 SKU 月度售后率
    if (state && state.shop) {
      var shop = findShop(snapshot, state.shop);
      var skus = (shop && shop.skus) || [];
      var selectedSkuId = null;
      if (typeof state.selectedSku === 'string') {
        selectedSkuId = state.selectedSku;
      } else if (skus.length) {
        selectedSkuId = skus[0].sku;
      }
      if (selectedSkuId) {
        var rows = (aftersale.sku_store_month || []).filter(function (r) {
          return r.account === state.shop && r.sku === selectedSkuId;
        }).slice().sort(compareMonthRows);
        var selectedSkuRecord = skus.filter(function (sku) { return sku && sku.sku === selectedSkuId; })[0];
        var selectedSkuLabel = selectedSkuRecord && selectedSkuRecord.display_name
          ? selectedSkuRecord.display_name + '（' + selectedSkuId + '）'
          : selectedSkuId;
        h += '<h3>选中 SKU 月度售后率：' + esc(selectedSkuLabel) + '</h3>';
        if (!rows.length) {
          h += '<div class="warnbox">该 SKU 在确认快照中无售后数据（未知，不按 0% 计算）。</div>';
        } else {
          h += '<table class="sk"><thead><tr><th>月份</th><th>售后分子</th><th>销量分母</th><th>售后率</th></tr></thead><tbody>';
          rows.forEach(function (r) {
            h += '<tr><td>' + esc(r.month) + '</td><td>' + fmtUnits(r.numerator) +
              '</td><td>' + fmtUnits(r.denominator) + '</td><td class="rate-emphasis">' + fmtRate(r.rate) + '</td></tr>';
          });
          h += '</tbody></table>';
        }
      }
    }

    // 售后原因占位 / Wayfair 来源说明
    if (wayfair) {
      var reasonsMsg = (aftersale.reasons && aftersale.reasons.message) || aftersale.message ||
        '一级和二级均来自售后原因字段的已批准归并';
      h += '<h3>售后原因占比</h3><p>' + esc(reasonsMsg) + '</p>';
    } else if (aftersale.connected && aftersale.reasons && aftersale.reasons.connected && Array.isArray(aftersale.reasons.field_items)) {
      h += '<h3>售后原因占比</h3><p>按原始售后日期分两段展示：2026年10月前与2026年10月起。两段均可在 SKU 明细与产品提示中查看；同一条记录可能包含多个原因，按原因次数分别计数。</p>';
    } else {
      h += '<h3>售后原因占比</h3><div class="warnbox">已发现售后表“原文”字段，但当前只读访问拿不到记录字段值；暂不生成占比，避免把缺失数据当作没有原因。</div>';
    }
    h += '</div>';
    return h;
  }

  function renderIndependentHtml(snapshot, uiState) {
    uiState = uiState || {};
    if (!snapshot || snapshot.ok === false) {
      return '<div class="warnbox">' + esc((snapshot && snapshot.error) || 'SHOPIFY 数据暂不可用') + '</div>';
    }
    var months = Array.isArray(snapshot.months) ? snapshot.months : [];
    var data = snapshot.independent || {};
    var totals = data.total || {};
    var skuRows = Array.isArray(data.sku_month) ? data.sku_month : [];
    var reasons = data.reasons && Array.isArray(data.reasons.field_items)
      ? data.reasons.field_items : [];
    var totalSales = 0, totalReturns = 0;
    months.forEach(function (month) {
      var cell = totals[month] || {};
      if (cell.denominator !== null && cell.denominator !== undefined) totalSales += Number(cell.denominator) || 0;
      if (cell.numerator !== null && cell.numerator !== undefined) totalReturns += Number(cell.numerator) || 0;
    });
    var rate = totalSales > 0 ? totalReturns * 100 / totalSales : null;
    var maxRate = 0;
    skuRows.forEach(function (row) {
      if (row && row.rate !== null && row.rate !== undefined && isFinite(Number(row.rate))) {
        maxRate = Math.max(maxRate, Number(row.rate));
      }
    });
    var h = '<div class="kpis">' +
      '<div class="kpi"><small>SHOPIFY 销量合计</small><strong>' + fmtUnits(totalSales) + '</strong><span>有效订单行数</span></div>' +
      '<div class="kpi"><small>SHOPIFY 售后合计</small><strong>' + fmtUnits(totalReturns) + '</strong><span>有效售后行数</span></div>' +
      '<div class="kpi"><small>SHOPIFY 售后率</small><strong>' + fmtRate(rate) + '</strong><span>按自然月汇总，缺销量月份留空</span></div></div>';
    h += '<div class="matrix-summary"><strong>SHOPIFY 概览</strong> · 每行订单计 1 · 日期按 Asia/Taipei 归入自然月 · SKU 行按所有月份合计售后率从高到低，同率按售后记录数从多到少，无率排最后。</div>';
    h += '<table class="hm"><thead><tr><th>SKU</th>' + months.map(function (m) { return '<th>' + monthLabel(m) + '</th>'; }).join('') + '<th>累计销量</th><th>合计售后率</th></tr></thead><tbody>';
    h += '<tr class="amazon-total"><th scope="row" class="n">SHOPIFY 合计</th>';
    months.forEach(function (month) {
      var cell = totals[month] || {};
      var rateKnown = cell.rate !== null && cell.rate !== undefined && isFinite(Number(cell.rate));
      if (!rateKnown || cell.denominator === null || cell.denominator === undefined) {
        h += '<td class="rate-na" title="该月没有销量，售后率留空">—</td>';
      } else {
        h += '<td' + heatStyle(Number(cell.rate), maxRate) + '><button type="button" data-bind="independent-month" data-month="' + esc(month) + '" class="independent-month-cell" aria-label="' +
          esc('SHOPIFY 合计 ' + month + ' 售后率 ' + fmtRate(cell.rate) + '，查看该月售后归因') + '"><span class="amazon-total-rate">' + fmtRate(cell.rate) +
          '</span><small class="amazon-total-counts">' + fmtUnits(cell.numerator) + '/' + fmtUnits(cell.denominator) + '</small></button></td>';
      }
    });
    h += '<td class="amazon-total-sales" title="SHOPIFY 累计销量分母">' + fmtUnits(totalSales) + '</td><td class="rate-emphasis">' + fmtRate(rate) + '</td></tr>';
    var skus = [];
    skuRows.forEach(function (row) { if (skus.indexOf(row.sku) < 0) skus.push(row.sku); });
    function independentSkuSummary(sku) {
      var numerator = 0, denominator = 0, found = false;
      skuRows.forEach(function (row) {
        if (!row || row.sku !== sku || typeof row.numerator !== 'number' || !isFinite(row.numerator) ||
            typeof row.denominator !== 'number' || !isFinite(row.denominator)) return;
        numerator += row.numerator; denominator += row.denominator; found = true;
      });
      return { sku: sku, numerator: found ? numerator : null, denominator: found ? denominator : null,
        rate: found && denominator > 0 ? numerator / denominator * 100 : null };
    }
    skus.sort(function (a, b) {
      return compareRateRows(independentSkuSummary(a), independentSkuSummary(b));
    });
    skus.forEach(function (sku) {
      h += '<tr><td class="n">' + renderSkuLabelHtml(sku, '') + '</td>';
      months.forEach(function (month) {
        var cell = null;
        skuRows.forEach(function (row) { if (row.sku === sku && row.month === month) cell = row; });
        if (!cell || cell.denominator === null || cell.denominator === undefined) {
          h += '<td class="rate-na">—</td>';
        } else {
          var cellRateKnown = cell.rate !== null && cell.rate !== undefined && isFinite(Number(cell.rate));
          h += '<td' + (cellRateKnown ? heatStyle(Number(cell.rate), maxRate) : ' class="rate-na"') + '><button type="button" data-bind="independent-month" data-month="' + esc(month) + '" class="independent-month-cell" aria-label="' +
            esc(sku + ' ' + month + ' 售后率 ' + fmtRate(cell.rate) + '，查看该月售后归因') + '"><span class="amazon-total-rate">' + fmtRate(cell.rate) + '</span><small class="amazon-total-counts">' + fmtUnits(cell.numerator) + '/' + fmtUnits(cell.denominator) + '</small></button></td>';
        }
      });
      var cumulative = 0;
      skuRows.forEach(function (row) { if (row.sku === sku && row.denominator !== null && row.denominator !== undefined) cumulative += Number(row.denominator) || 0; });
      h += '<td style="font-weight:600">' + fmtUnits(cumulative) + '</td><td class="rate-emphasis">' + fmtRate(independentSkuSummary(sku).rate) + '</td></tr>';
    });
    if (!skus.length) h += '<tr><td colspan="' + (months.length + 3) + '" class="nac">暂无有效 SKU</td></tr>';
    h += '</tbody></table><div class="leg"><span>低售后率</span>' +
      '<b style="background:var(--fill)"></b>' +
      '<b style="background:color-mix(in srgb, var(--accent) 45%, var(--fill))"></b>' +
      '<b style="background:color-mix(in srgb, var(--accent) 85%, var(--fill))"></b>' +
      '<span>高售后率 · 单元格显示 售后记录/销量分母 · “—”表示该月没有销量</span></div>';
    var selectedMonth = uiState.independentMonth;
    var selectedSku = uiState.independentSku;
    var monthReasons = selectedMonth
      ? reasons.filter(function (item) { return item.month === selectedMonth; })
      : reasons.filter(function (item) { return item.sku === '全部 SKU' && item.month === '全部月份'; });
    var monthSkus = [];
    monthReasons.forEach(function (item) { if (item.sku !== '全部 SKU' && monthSkus.indexOf(item.sku) < 0) monthSkus.push(item.sku); });
    monthSkus.sort(function (a, b) {
      var ar = skuRows.filter(function (row) { return row && row.sku === a && row.month === selectedMonth; })[0];
      var br = skuRows.filter(function (row) { return row && row.sku === b && row.month === selectedMonth; })[0];
      return compareRateRows(ar, br);
    });
    h += '<div class="amazon-month-cols"><div class="amazon-month-list"><h3>' + esc(selectedMonth ? selectedMonth + ' 售后归因 · 有售后 SKU' : 'SKU 列表') + '</h3>';
    if (selectedMonth) {
      h += '<p>按该月售后率从高到低；点击 SKU 查看原因。</p><ul class="amazon-sku-list">' + monthSkus.map(function (sku) {
        var skuMonth = skuRows.filter(function (row) { return row && row.sku === sku && row.month === selectedMonth; })[0];
        return '<li><button type="button" data-bind="independent-sku" data-sku="' + esc(sku) + '" aria-pressed="' + (selectedSku === sku ? 'true' : 'false') + '" class="' + (selectedSku === sku ? 'on' : '') + '">' + renderSkuLabelHtml(sku, '') + '<span class="amazon-sku-metrics">售后记录 ' + fmtUnits(skuMonth&&skuMonth.numerator) + ' 条 · 销量 ' + fmtUnits(skuMonth&&skuMonth.denominator) + '</span><span class="rate-emphasis">' + fmtRate(rateNumber(skuMonth)) + '</span></button></li>';
      }).join('') + (monthSkus.length ? '' : '<li><div class="warnbox">该月没有可展示的售后 SKU。</div></li>') + '</ul>';
    }
    h += '</div><div class="amazon-month-detail-panel">';
    var reasonRows = selectedSku
      ? monthReasons.filter(function (item) { return item.sku === selectedSku; })
      : monthReasons.filter(function (item) { return item.sku === '全部 SKU'; });
    if (!reasonRows.length) {
      h += '<p class="nac">暂无可归因的售后原因。</p>';
    } else {
      h += renderReasonPieAndPrimaryTableHtml(reasonRows, selectedSku ? selectedSku + ' 当月原因' : '全部 SKU 当月原因');
    }
    h += '</div></div>';
    var independentRateSeries;
    if (selectedSku) {
      independentRateSeries = [{ name: selectedSku, color: color(0), values: months.map(function (month) {
        var row = skuRows.filter(function (item) { return item && item.sku === selectedSku && item.month === month; })[0];
        return rateNumber(row);
      }) }];
    } else {
      independentRateSeries = [{ name: '全部 SKU', color: color(0), values: months.map(function (month) {
        return rateNumber(totals[month]);
      }) }];
    }
    var independentChartLabel = (selectedSku || '全部 SKU') + ' 月度售后率折线图';
    h += '<div class="card"><h3>' + (selectedSku ? renderSkuLabelHtml(selectedSku, '') : '全部 SKU') + ' 月度售后率</h3>' +
      '<p>分母为 0、缺失或未知的月份留空断线，不按 0% 绘制。</p><div class="chart" data-chart="rate">' +
      renderLineChartHtml(independentRateSeries, months, { fmt: fmtRate,
        mark: selectedMonth ? months.indexOf(selectedMonth) : -1, label: independentChartLabel }) + '</div></div>';
    if (Array.isArray(snapshot.diagnostics) && snapshot.diagnostics.length) {
      h += '<div class="diag"><strong>数据诊断</strong><ul>' + snapshot.diagnostics.map(function (d) { return '<li>' + esc(d.message || '') + '</li>'; }).join('') + '</ul></div>';
    }
    return h;
  }

  function renderLineChartHtml(series, months, opts) {
    opts = opts || {};
    var W = 620, H = 250, L = 46, R = 14, T = 16, B = 30;
    var pw = W - L - R, ph = H - T - B;
    var mark = typeof opts.mark === 'number' ? opts.mark : -1;
    var allVals = [];
    series.forEach(function (s) {
      (s.values || []).forEach(function (v) {
        if (v !== null && v !== undefined) allVals.push(v);
      });
    });
    var maxY = Math.max(1, allVals.length ? Math.max.apply(null, allVals) : 1);
    maxY = Math.ceil(maxY * 1.15) || 1;
    function x(i) {
      return months.length > 1 ? L + pw * i / (months.length - 1) : L + pw / 2;
    }
    function y(v) {
      return T + ph * (1 - (v === null || v === undefined ? 0 : v) / maxY);
    }
    var h = '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' +
      esc(opts.label || 'chart') + '">';
    for (var g = 0; g <= 4; g++) {
      var gv = maxY * g / 4;
      h += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + y(gv) + '" y2="' +
        y(gv) + '" stroke="var(--line)"/>';
      h += '<text x="' + (L - 6) + '" y="' + (y(gv) + 4) +
        '" text-anchor="end" font-size="11" fill="var(--muted)">' +
        opts.fmt(gv) + '</text>';
    }
    months.forEach(function (m, i) {
      h += '<text x="' + x(i) + '" y="' + (H - 8) +
        '" text-anchor="middle" font-size="11" fill="' +
        (i === mark ? 'var(--ink)' : 'var(--muted)') + '" font-weight="' +
        (i === mark ? 700 : 400) + '">' + monthLabel(m) + '</text>';
    });
    if (mark >= 0) {
      h += '<line x1="' + x(mark) + '" x2="' + x(mark) + '" y1="' + T + '" y2="' +
        (T + ph) + '" stroke="var(--muted)" stroke-dasharray="4 4"/>';
    }
    series.forEach(function (s) {
      var d = '', pen = false;
      (s.values || []).forEach(function (v, i) {
        if (v === null || v === undefined) { pen = false; return; }
        d += (pen ? ' L' : ' M') + x(i).toFixed(1) + ' ' + y(v).toFixed(1);
        pen = true;
      });
      if (d) {
        h += '<path d="' + d + '" fill="none" stroke="' + esc(s.color) +
          '" stroke-width="' + (s.dim ? 1.5 : 2.5) + '" opacity="' +
          (s.dim ? 0.35 : 1) + '" stroke-linejoin="round"/>';
      }
      (s.values || []).forEach(function (v, i) {
        if (v === null || v === undefined) return;
        var isProduct = opts.product;
        h += '<circle cx="' + x(i) + '" cy="' + y(v) + '" r="' +
          (s.dim ? 2.5 : 4) + '" fill="' + esc(s.color) + '" opacity="' +
          (s.dim ? 0.5 : 1) + '" data-series="' + esc(s.name) + '" data-i="' + i +
          '" data-month="' + esc(months[i]) + '" data-value="' + v + '"' +
          (isProduct ? ' tabindex="0" role="button" aria-label="' + esc(s.name + ' ' + months[i] + ' 售后率 ' + fmtRate(v)) + '"' : '') + '/>';
      });
    });
    h += '</svg><div class="tip' + (opts.product ? ' product-tip' : '') + '"></div>';
    return h;
  }

  function getSkuIdentity(shop, skuIndexOrId) {
    if (!shop || !shop.skus || shop.skus.length === 0) return null;
    if (typeof skuIndexOrId === 'number') {
      if (skuIndexOrId >= 0 && skuIndexOrId < shop.skus.length) {
        return shop.skus[skuIndexOrId].sku;
      }
      return null;
    }
    // string identity
    var found = shop.skus.some(function (s) { return s.sku === skuIndexOrId; });
    return found ? skuIndexOrId : null;
  }

  function getSkuIndexByIdentity(shop, skuId) {
    if (!shop || !shop.skus || !skuId) return -1;
    for (var i = 0; i < shop.skus.length; i++) {
      if (shop.skus[i].sku === skuId) return i;
    }
    return -1;
  }

  function renderReasonsHtml(snapshot, account, sku, month) {
    var reasons = snapshot.aftersale && snapshot.aftersale.reasons;
    var connected = !!(snapshot.aftersale && snapshot.aftersale.connected && reasons && reasons.connected);
    var subcategoryItems = (reasons && Array.isArray(reasons.subcategory_items))
      ? reasons.subcategory_items : [];
    var fieldDetailItems = (reasons && Array.isArray(reasons.field_detail_items))
      ? reasons.field_detail_items : [];

    var parentItems = (reasons && Array.isArray(reasons.items) ? reasons.items : []).filter(function (r) {
      return r && r.account === account && r.sku === sku && r.month === month;
    });
    var isNewContract = snapshotPlatform(snapshot) !== 'Wayfair' && !!(reasons && Array.isArray(reasons.field_items));
    var fieldItems = isNewContract ? reasons.field_items.filter(function (r) {
      return r && r.account === account && r.sku === sku && r.month === month;
    }) : [];
    fieldDetailItems = isNewContract ? fieldDetailItems.filter(function (r) {
      return r && r.account === account && r.sku === sku && r.month === month;
    }) : [];

    return renderReasonSectionHtml({
      snapshot: snapshot,
      account: account,
      sku: sku,
      month: month,
      reasons: reasons,
      connected: connected,
      parentItems: parentItems,
      subcategoryItems: subcategoryItems,
      fieldItems: fieldItems,
      fieldDetailItems: fieldDetailItems
    });
  }

  function renderReasonSectionHtml(ctx) {
    var account = ctx.account, sku = ctx.sku, month = ctx.month;
    var connected = ctx.connected;
    var reasons = ctx.reasons;
    var parentItems = ctx.parentItems || [];
    var subcategoryItems = ctx.subcategoryItems || [];
    var fieldDetailItems = ctx.fieldDetailItems || [];
    var isNewContract = !!(ctx.snapshot && snapshotPlatform(ctx.snapshot) !== 'Wayfair' && reasons && Array.isArray(reasons.field_items));
    var fieldItems = isNewContract ? (ctx.fieldItems || []) : [];

    var message = (reasons && reasons.message) || (ctx.snapshot && ctx.snapshot.aftersale && ctx.snapshot.aftersale.message) ||
      '售后原因数据暂不可用；未生成占比。';

    if (!connected) {
      return '<p class="nac">—</p>' +
        '<div class="warnbox">' + esc(message) + '</div>';
    }

    if (!parentItems.length && !fieldItems.length) {
      if (isNewContract) {
        return '<div class="reason-field-layout"><h4>原始售后日期：2026年10月前</h4><p class="nac">—</p>' +
          '<h4>原始售后日期：2026年10月起</h4><p class="nac">—</p></div>';
      }
      return '<p class="nac">— 该店铺、SKU、月份没有可归因的售后记录；这不代表缺失记录被按 0 处理。</p>';
    }

    var h = '';
    if (isNewContract) {
      h += '<h4>原始售后日期：2026年10月前 / Source aftersale date: before Oct 2026</h4>';
    }
    if (parentItems.length) {
      h += '<div class="reason-layout">';
      h += renderReasonPieAndPrimaryTableHtml(parentItems, '售后原因占比');
      h += '<div class="reason-secondary">';
      var isWayfair = ctx.snapshot && snapshotPlatform(ctx.snapshot) === 'Wayfair';
      h += isWayfair ? '<h4>二级原因明细</h4>' : '<h4>二级原因明细 / Secondary reason details</h4>';
      if (isWayfair) {
        h += '<p>一级和二级均来自售后原因字段的已批准归并。二级占比为占该一级类别的百分比。</p>';
      } else {
        h += '<p>原文按原样显示；相同文字合并计数。 / Source text is shown verbatim; identical text is grouped.</p>';
      }
      h += '<div class="reason-secondary-list">';
      h += parentItems.map(function (parent) {
        var children = subcategoryItems.filter(function (child) {
          return child && child.account === account && child.sku === sku && child.month === month &&
            child.category === parent.category;
        });
        var title = '<h5>' + esc(parent.category) + '（' + fmtUnits(parent.count) + ' 条 · ' + fmtRate(parent.share) + '）</h5>';
        if (!children.length) {
          return '<details class="reason-child"><summary>' + title + '</summary>' +
            '<p class="nac">二级原因未接入</p>' +
            '</details>';
        }
        return '<details class="reason-child"><summary>' + title + '</summary>' +
          '<div class="reason-child-table-wrap"><table class="reason-table reason-child-table">' +
          '<thead><tr>' + (isWayfair ? '<th>二级类别</th><th>数量</th><th>占一级类别</th>' : '<th>原文 / Original text</th><th>数量 / Count</th><th>占一级类别 / Share</th>') + '</tr></thead><tbody>' +
          children.map(function (child) {
            var childShareText = (child.share !== null && child.share !== undefined && isFinite(Number(child.share)))
              ? fmtRate(child.share)
              : '—';
            return '<tr><td>' + sourceTextHtml(child.subcategory, 'span') + '</td><td>' + fmtUnits(child.count) + '</td><td>' + childShareText + '</td></tr>';
          }).join('') +
          '</tbody></table></div></details>';
      }).join('');
      h += '</div></div></div>';
    } else if (isNewContract) {
      h += '<p class="nac">—</p>';
    }
    if (isNewContract) {
      h += '<div class="reason-field-layout">';
      h += '<h4>原始售后日期：2026年10月起</h4>';
      if (fieldItems.length) {
        h += renderReasonPieAndPrimaryTableHtml(fieldItems, '内容要点原因占比 / Primary reasons', '原因 / Reason');
        h += '<div class="reason-secondary"><h4>二级原因明细 / Raw detail</h4>';
        h += '<div class="reason-secondary-list">' + fieldItems.map(function (parent) {
          var children = fieldDetailItems.filter(function (child) {
            return child && child.category === parent.category;
          });
          var title = '<h5>' + esc(parent.category) + '（' + fmtUnits(parent.count) + ' 条 · ' + fmtRate(parent.share) + '）</h5>';
          if (!children.length) return '<details class="reason-child"><summary>' + title +
            '</summary><p class="nac">未注明 / Unspecified</p></details>';
          return '<details class="reason-child"><summary>' + title + '</summary>' +
            '<div class="reason-child-table-wrap"><table class="reason-table reason-child-table">' +
            '<thead><tr><th>原文 / Original text</th><th>数量 / Count</th><th>占一级类别 / Share</th></tr></thead><tbody>' +
            children.map(function (child) {
              var share = typeof child.share === 'number' && isFinite(child.share) ? fmtRate(child.share) : '—';
              return '<tr><td>' + sourceTextHtml(child.subcategory || '未注明 / Unspecified', 'span') + '</td><td>' + fmtUnits(child.count) +
                '</td><td>' + share + '</td></tr>';
            }).join('') + '</tbody></table></div></details>';
        }).join('') + '</div></div>';
        h += '<p class="tip-note">多个原因各计1次；占比按原因次数计算，售后分子仍每条记录计1。</p>';
      } else {
        h += '<p class="nac">—</p>';
      }
      h += '</div>';
    }
    return h;
  }

  function renderReasonPieAndPrimaryTableHtml(allItems, label, categoryHeader) {
    var headerText = categoryHeader || '一级类别';
    var retained = [];
    var originalIndexes = [];
    (allItems || []).forEach(function (r, i) {
      if (!r || !r.category) return;
      var countValid = typeof r.count === 'number' && isFinite(r.count) && r.count > 0;
      var shareValid = typeof r.share === 'number' && isFinite(r.share) && r.share > 0;
      if (countValid && shareValid) {
        retained.push(r);
        originalIndexes.push(i);
      }
    });

    var total = 0;
    retained.forEach(function (r) {
      total += Number(r.count);
    });

    var sum = total || 0;
    var svg = '';
    if (retained.length && isFinite(sum) && sum > 0) {
      var W = 220, H = 220, cx = W / 2, cy = H / 2, radius = Math.min(W, H) / 2 - 8;
      var startAngle = -Math.PI / 2;
      svg = '<svg class="reason-pie-svg" viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="' + esc(label || 'Reason pie') + '">' +
        '<title>' + esc(label || 'Reason pie') + '</title>' +
        '<desc>' + esc(label || '') + '，' + retained.length + ' 个类别，共 ' + fmtUnits(sum) + ' 条</desc>';
      retained.forEach(function (r, idx) {
        var count = Number(r.count);
        var share = Number(r.share);
        var angle = count / sum * Math.PI * 2;
        var endAngle = startAngle + angle;
        var largeArc = angle > Math.PI ? 1 : 0;
        var x1 = cx + radius * Math.cos(startAngle);
        var y1 = cy + radius * Math.sin(startAngle);
        var x2 = cx + radius * Math.cos(endAngle);
        var y2 = cy + radius * Math.sin(endAngle);
        var colorIndex = originalIndexes[idx];
        var pathD;
        if (retained.length === 1) {
          pathD = 'M ' + cx.toFixed(2) + ' ' + (cy - radius).toFixed(2) + ' A ' + radius.toFixed(2) + ' ' + radius.toFixed(2) + ' 0 1 1 ' + cx.toFixed(2) + ' ' + (cy + radius).toFixed(2) + ' A ' + radius.toFixed(2) + ' ' + radius.toFixed(2) + ' 0 1 1 ' + cx.toFixed(2) + ' ' + (cy - radius).toFixed(2) + ' Z';
        } else {
          pathD = 'M ' + cx.toFixed(2) + ' ' + cy.toFixed(2) + ' L ' + x1.toFixed(2) + ' ' + y1.toFixed(2) + ' A ' + radius.toFixed(2) + ' ' + radius.toFixed(2) + ' 0 ' + largeArc + ' 1 ' + x2.toFixed(2) + ' ' + y2.toFixed(2) + ' Z';
        }
        svg += '<path d="' + pathD + '" fill="' + esc(color(colorIndex)) + '" stroke="var(--bg)" stroke-width="2">' +
          '<title>' + esc(r.category) + ' ' + fmtUnits(count) + ' 条（' + fmtRate(share) + '）</title>' +
          '</path>';
        startAngle = endAngle;
      });
      svg += '</svg>';
    } else {
      svg = '<div class="reason-pie-empty">—</div>';
    }

    var table = '<table class="reason-table reason-primary-table"><thead><tr><th>' + esc(headerText) + '</th><th>数量</th><th>占售后原因</th></tr></thead><tbody>';
    (allItems || []).forEach(function (r, i) {
      if (!r || !r.category) return;
      table += '<tr><td><span class="dot" style="background:' + esc(color(i)) + '"></span>' + esc(r.category) + '</td>' +
        '<td>' + fmtUnits(r.count) + '</td><td>' + fmtRate(r.share) + '</td></tr>';
    });
    table += '</tbody></table>';

    return '<div class="reason-pie-and-table">' +
      '<div class="reason-pie-wrap">' + svg + '</div>' +
      '<div class="reason-primary-table-wrap">' + table + '</div>' +
      '</div>';
  }

  function renderReasonPieHtml(items, label) {
    // Kept for compatibility; new render path uses renderReasonPieAndPrimaryTableHtml.
    return renderReasonPieAndPrimaryTableHtml(items, label);
  }


  function renderDetailHtml(snapshot, state) {
    state = state || {};
    var months = snapshot.months || [];
    if (!months.length) return '<div class="warnbox">暂无月份数据</div>';
    var shop = findShop(snapshot, state.shop);
    if (!shop) return '<div class="warnbox">未找到店铺</div>';
    var month = state.month || snapshot.current_month || months[months.length - 1];
    if (months.indexOf(month) < 0) month = months[0];
    var skus = shop.skus || [];
    if (!skus.length) return '<div class="warnbox">该店铺暂无 SKU 数据</div>';

    // selectedSku 始终是稳定的 SKU 编码身份。
    var selectedSkuId;
    if (typeof state.selectedSku === 'number') {
      selectedSkuId = getSkuIdentity(shop, state.selectedSku) || (skus.length ? skus[0].sku : null);
    } else {
      selectedSkuId = getSkuIdentity(shop, state.selectedSku) || (skus.length ? skus[0].sku : null);
    }
    var selectedSkuIndex = getSkuIndexByIdentity(shop, selectedSkuId);
    if (selectedSkuIndex < 0) selectedSkuIndex = 0;
    selectedSkuId = skus[selectedSkuIndex].sku;



    var monthVal = shop.months ? shop.months[month] : null;
    var sku = skus[selectedSkuIndex];
    var teamName = teamNameOfShop(snapshot, shop.account);
    var skuDisplayName = sku ? (sku.display_name || '') : '';
    var skuWfPart = sku ? (sku.wf_part_number || '') : '';

    var platform = snapshotPlatform(snapshot);
    var h = '<div class="crumb"><button data-bind="action" data-action="back">← 返回矩阵</button>' +
      '<span>/</span><span>' + esc(platform) + ' · ' + esc(teamName || '') + '</span><span>/</span><b>' +
      esc(shop.account) + '</b><span>/</span><b>' + esc(month) + '</b></div>';
    h += '<div class="chips">' + months.map(function (m) {
      return '<button data-bind="month-chip" data-month="' + esc(m) + '" class="' +
        (m === month ? 'on' : '') + '">' + esc(m) + '</button>';
    }).join('') + '</div>';
    h += '<div class="kpis"><div class="kpi"><small>' + esc(shop.account) + ' · ' +
      esc(month) + ' 销量</small><strong>' + fmtUnits(monthVal) +
      '</strong><span>' + (monthVal === null ? '该月销量缺失，范围待确认' : '已知销量（SKU 求和）') +
      '</span></div><div class="kpi"><small>已选 SKU中文名称</small><strong class="selected-sku-name">' +
      esc(sku ? (sku.display_name || '配对中文名称缺失') : '—') + '</strong><span class="selected-sku-code">' +
      esc(sku ? sku.sku : '') + ' · 点击左侧表格切换产品</span></div>' +
      '<div class="kpi"><small>SKU 数</small><strong>' + skus.length +
      '</strong><span>本店铺</span></div></div>';

    // 模糊检索当前店铺的 SKU 中文名、编码及 WF Part Number。
    var skuSearch = String(state.skuSearch || '');
    var searchNorm = skuSearch.trim().toLocaleLowerCase();
    var visibleSkuIndices = [];
    skus.forEach(function (s, i) {
      if (matchesSkuSearch(s, searchNorm)) visibleSkuIndices.push(i);
    });

    // SKU 明细表。点击行选择 SKU；模糊搜索只筛选本店表格行。
    h += '<div class="amazon-month-cols"><div class="amazon-month-list card"><h3>' + esc(month) +
      ' SKU 明细</h3><p>点击产品行查看该 SKU 的售后历史与月度售后率；列表按所选月份售后率从高到低，同率按售后记录数从多到少，无率排最后。</p>' +
      '<div class="flt sku-table-controls"><label for="sku-search">搜索 SKU</label>' +
      '<input id="sku-search" type="search" data-bind="sku-search" value="' + esc(skuSearch) +
      '" placeholder="模糊搜索中文名称、SKU编码或 WF Part Number" autocomplete="off" aria-label="模糊搜索本店SKU">' +
      '<span class="sku-search-count">' + visibleSkuIndices.length + ' / ' + skus.length + ' 个SKU</span></div>' +
      '<ul class="amazon-sku-list">';
    var aftersaleConnected = !!(snapshot.aftersale && snapshot.aftersale.connected);
    var skuStoreMonth = (snapshot.aftersale && snapshot.aftersale.sku_store_month) || [];
    function skuStoreMonthRow(s) {
      for (var k = 0; k < skuStoreMonth.length; k++) {
        var r = skuStoreMonth[k];
        if (r && r.account === shop.account && r.month === month && r.sku === s.sku) return r;
      }
      return null;
    }
    visibleSkuIndices.sort(function (ia, ib) {
      var ar = aftersaleConnected ? skuStoreMonthRow(skus[ia]) : null;
      var br = aftersaleConnected ? skuStoreMonthRow(skus[ib]) : null;
      return compareRateRows(ar, br) || String(skus[ia].sku).localeCompare(String(skus[ib].sku));
    });
    h += visibleSkuIndices.map(function (i) { var s = skus[i];
      var v = s.sold ? s.sold[month] : null;
      var isSelected = i === selectedSkuIndex;
      var asRow = aftersaleConnected ? skuStoreMonthRow(s) : null;
      var asNumCell = asRow && asRow.numerator !== null && asRow.numerator !== undefined
        ? fmtUnits(asRow.numerator) : '—';
      var asRateCell = asRow && asRow.rate !== null && asRow.rate !== undefined
        ? fmtRate(asRow.rate) : '—';
      return '<li><button type="button" data-bind="sku-row" data-i="' + i + '" aria-pressed="' +
        (isSelected ? 'true' : 'false') + '" class="' + (isSelected ? 'on' : '') + '">' + renderSkuLabelHtml(s.sku, s.display_name) +
        '<span class="amazon-sku-metrics">销量 ' + (v === null || v === undefined ? '—' : fmtUnits(v)) +
        ' · 售后 ' + asNumCell + (s.wf_part_number ? ' · WF Part ' + esc(s.wf_part_number) : '') +
        '</span><span class="rate-emphasis">' + asRateCell + '</span></button></li>';
    }).join('') + (visibleSkuIndices.length ? '' : '<li class="sku-search-empty-row nac">没有匹配的 SKU</li>') +
      '</ul></div>';

    // 右侧卡片区域
    h += '<div class="amazon-month-detail-panel">';

    // ① 月度售后率：显示该店该 SKU 的完整确认历史，当前所选月份若无记录仍保持未知。
    h += '<div class="card"><h3>① ' + esc(skuDisplayName || '') + ' (' + esc(sku.sku) + ') 月度售后率</h3>';
    if (aftersaleConnected) {
      var skuHistoryRows = skuStoreMonth.filter(function (r) {
        return r && r.account === shop.account && r.sku === sku.sku;
      }).slice().sort(function (a, b) { return String(a.month).localeCompare(String(b.month)); });
      var selectedAsRow = null;
      skuHistoryRows.forEach(function (r) { if (r.month === month) selectedAsRow = r; });
      if (selectedAsRow) {
        h += '<p>' + esc(month) + '：售后率 <b>' + fmtRate(selectedAsRow.rate) + '</b>' +
          '（售后 ' + fmtUnits(selectedAsRow.numerator) + ' / 销量 ' +
          fmtUnits(selectedAsRow.denominator) + '）</p>';
      } else {
        h += '<p class="nac">所选月份 ' + esc(month) + ' 无匹配记录；以下列出本店该 SKU 的已确认历史数据，所选月份仍为未知。</p>';
      }
      if (skuHistoryRows.length) {
        h += '<div class="sku-table-scroll"><table class="sk"><thead><tr><th>月份</th><th>售后</th><th>销量</th><th>售后率</th></tr></thead><tbody>';
        skuHistoryRows.forEach(function (r) {
          h += '<tr' + (r.month === month ? ' class="on"' : '') + '><td>' + esc(r.month) +
            '</td><td>' + fmtUnits(r.numerator) + '</td><td>' + fmtUnits(r.denominator) +
            '</td><td>' + fmtRate(r.rate) + '</td></tr>';
        });
        h += '</tbody></table></div>';
      } else {
        h += '<div class="warnbox">该店铺该 SKU 暂无可显示的确认历史售后率。</div>';
      }
      h += '<p>' + esc((snapshot.aftersale && snapshot.aftersale.message) || '') +
        (snapshot.aftersale && snapshot.aftersale.source_as_of
          ? ' 数据截至 ' + esc(snapshot.aftersale.source_as_of) + '。' : '') + '</p>';
    } else {
      if (snapshotPlatform(snapshot) === 'Wayfair') {
        var wfMsg = (snapshot.aftersale && snapshot.aftersale.message) ||
          '售后率和原因来自已批准归并，未接入时显示—，不按 0% 计算';
        h += '<p>' + esc(wfMsg) + '</p>' +
          '<div class="warnbox">' + esc(wfMsg) + '</div>';
      } else {
        h += '<p>售后分子和原因尚未接入多维表格，售后率显示“—”，不按 0% 计算。</p>' +
          '<div class="warnbox">' +
          esc((snapshot.aftersale && snapshot.aftersale.message) ||
            '售后分子和原因尚未接入多维表格,售后率显示“—”,不按 0% 计算') +
          '</div>';
      }
    }
    h += '</div>';

    // ② 售后原因占比
    h += '<div class="card"><h3>② ' + esc(skuDisplayName || '') + ' (' + esc(sku.sku) + ') 售后原因占比</h3>';
    var reasons = snapshot.aftersale && snapshot.aftersale.reasons;
    var reasonItems = reasons && Array.isArray(reasons.items) ? reasons.items.filter(function (r) {
      return r && r.account === shop.account && r.sku === sku.sku && r.month === month;
    }) : [];
    var reasonFieldItems = reasons && Array.isArray(reasons.field_items) ? reasons.field_items.filter(function (r) {
      return r && r.account === shop.account && r.sku === sku.sku && r.month === month;
    }) : [];
    var reasonFieldDetailItems = reasons && Array.isArray(reasons.field_detail_items) ? reasons.field_detail_items.filter(function (r) {
      return r && r.account === shop.account && r.sku === sku.sku && r.month === month;
    }) : [];
    var reasonsConnected = !!(aftersaleConnected && reasons && reasons.connected);
    h += '<p>' + esc(shop.account) + ' · ' + esc(month) + ' · 当前 SKU 的一级原因与归并原文。 / Primary reasons and grouped source text for this SKU.</p>';
    h += renderReasonSectionHtml({
      snapshot: snapshot,
      account: shop.account,
      sku: sku.sku,
      month: month,
      reasons: reasons,
      connected: reasonsConnected,
      parentItems: reasonItems,
      subcategoryItems: (reasons && Array.isArray(reasons.subcategory_items)) ? reasons.subcategory_items : [],
      fieldItems: reasonFieldItems,
      fieldDetailItems: reasonFieldDetailItems,
      scopeLabel: shop.account + ' · ' + month + ' · 当前SKU'
    });
    h += '</div>';

    // ③ 月度售后率：月份轴保持时间顺序；缺少可计算比率的月份用 null 断线。
    h += '<div class="card"><h3>③ ' + esc(skuDisplayName || '') + ' (' + esc(sku.sku) + ') 月度售后率</h3>' +
      '<p>按月份展示当前 SKU 的售后率；分母为 0、缺失或未知时留空断线，不按 0% 绘制。</p>';
    var rateByMonth = Object.create(null);
    if (aftersaleConnected) {
      skuStoreMonth.forEach(function (row) {
        if (row && row.account === shop.account && row.sku === sku.sku) {
          rateByMonth[row.month] = rateNumber(row);
        }
      });
    }
    var chartTitle = (skuDisplayName ? skuDisplayName + ' / ' : '') + sku.sku + (skuWfPart ? ' / ' + skuWfPart : '') + ' 月度售后率折线图';
    h += '<div class="chart" data-chart="rate">' +
      renderLineChartHtml([{ name: sku.sku, color: color(selectedSkuIndex), dim: false,
        values: months.map(function (m) { return Object.prototype.hasOwnProperty.call(rateByMonth, m) ? rateByMonth[m] : null; }) }], months, {
        mark: months.indexOf(month),
        fmt: fmtRate,
        label: chartTitle
      }) + '</div></div>';

    h += '</div></div>'; // 结束 cols 和右侧 div
    // 售后率（确认快照）
    h += renderAftersaleHtml(snapshot, state);
    return h;
  }

  function renderDiagnosticsHtml(snapshot) {
    if (!snapshot) return '';
    if (snapshotPlatform(snapshot) === 'Wayfair') {
      var diag = (snapshot.diagnostics || []).slice();
      var diagItems = diag.filter(function (d) { return d && typeof d === 'object'; });
      var lineHtml = diagItems.map(function (d) {
        var countText = (typeof d.count === 'number' && isFinite(d.count)) ? fmtUnits(d.count) : '';
        var text = esc(d.message || d.code || '');
        if (countText) text += '：' + countText;
        var cls = 'nac';
        if (d.level === 'error') cls = 'bad';
        else if (d.level === 'warning') cls = 'warn';
        return '<li class="' + cls + '">' + text + '</li>';
      }).join('');
      var unpairedSales = (snapshot.unpaired && snapshot.unpaired.sales) || [];
      var unpairedAftersale = (snapshot.unpaired && snapshot.unpaired.aftersale) || [];
      var salesHtml = '';
      var aftersaleHtml = '';
      if (unpairedSales.length) {
        var salesTotalUnits = 0;
        unpairedSales.forEach(function (r) { salesTotalUnits += r.units || 0; });
        var salesSorted = unpairedSales.slice().sort(function (a, b) {
          if (a.units !== b.units) return b.units - a.units;
          return String(a.sku).localeCompare(String(b.sku));
        });
        var salesLis = salesSorted.map(function (r) {
          return '<li>' + esc(r.sku) + '（' + fmtUnits(r.units) + ' 件）</li>';
        }).join('');
        salesHtml = '<details><summary>未配对销量 SKU（' + fmtUnits(salesTotalUnits) + ' 件）</summary><ul>' +
          salesLis + '</ul></details>';
      }
      if (unpairedAftersale.length) {
        var aftersaleTotalRows = 0;
        unpairedAftersale.forEach(function (r) { aftersaleTotalRows += r.rows || 0; });
        var aftersaleSorted = unpairedAftersale.slice().sort(function (a, b) {
          if (a.rows !== b.rows) return b.rows - a.rows;
          return String(a.sku).localeCompare(String(b.sku));
        });
        var aftersaleLis = aftersaleSorted.map(function (r) {
          return '<li>' + esc(r.sku) + '（' + fmtUnits(r.rows) + ' 行）</li>';
        }).join('');
        aftersaleHtml = '<details><summary>未配对售后 SKU（' + fmtUnits(aftersaleTotalRows) + ' 行）</summary><ul>' +
          aftersaleLis + '</ul></details>';
      }
      var wfCount = diagItems.length;
      if (!lineHtml && !salesHtml && !aftersaleHtml) return '';
      return '<details class="diag"><summary>Wayfair 数据诊断（' + wfCount + '）</summary>' +
        (lineHtml ? '<ul>' + lineHtml + '</ul>' : '') + salesHtml + aftersaleHtml + '</details>';
    }
    var lines = [];
    var unmapped = snapshot.unmapped || [];
    if (unmapped.length) {
      lines.push('<li class="warn">未归属账号：' + unmapped.map(function (u) {
        return esc(u.account) + '（行 ' + u.rows + '，已知销量 ' + fmtUnits(u.units) + '）';
      }).join('；') + '</li>');
    }
    (snapshot.diagnostics || []).forEach(function (d) {
      var cls = d.level === 'error' ? 'bad' : (d.level === 'warning' ? 'warn' : 'nac');
      lines.push('<li class="' + cls + '">[' + esc(d.level) + '] ' + esc(d.message) + '</li>');
    });
    // 未配对 SKU 明细（按 Team 分组，作为附加说明）
    var detailGroups = [];
    (snapshot.teams || []).forEach(function (t) {
      var items = [];
      if (Array.isArray(t.unpaired_sku_totals)) {
        items = t.unpaired_sku_totals;
      } else if ((t.unpaired_skus || []).length) {
        items = t.unpaired_skus.slice().sort().map(function (sku) {
          return { sku: sku, units: null, known_qty: 0, has_unknown: true };
        });
      }
      if (!items.length) return;
      var sorted = items.slice().sort(function (a, b) {
        if (a.has_unknown !== b.has_unknown) return a.has_unknown ? 1 : -1;
        if (a.units !== null && b.units !== null && a.units !== b.units) return b.units - a.units;
        return a.sku < b.sku ? -1 : (a.sku > b.sku ? 1 : 0);
      });
      var lis = sorted.map(function (item) {
        if (item.has_unknown) {
          var note = item.known_qty > 0 ? '，已知 ' + fmtUnits(item.known_qty) + ' 件' : '';
          var text = Array.isArray(t.unpaired_sku_totals) ? '—' : '件数未提供';
          return '<li>' + esc(item.sku) + '（' + text + note + '）</li>';
        }
        return '<li>' + esc(item.sku) + '（' + fmtUnits(item.units) + ' 件）</li>';
      }).join('');
      detailGroups.push('<li>' + esc(t.name) + '：<ul>' + lis + '</ul></li>');
    });
    var mergedGroups = [];
    (snapshot.teams || []).forEach(function (t) {
      var items = t.merged_sku_totals || [];
      if (!items.length) return;
      var sorted = items.slice().sort(function (a, b) {
        if (a.has_unknown !== b.has_unknown) return a.has_unknown ? 1 : -1;
        if (a.units !== null && b.units !== null && a.units !== b.units) return b.units - a.units;
        return a.sku < b.sku ? -1 : (a.sku > b.sku ? 1 : 0);
      });
      var lis = sorted.map(function (item) {
        var label = item.has_unknown
          ? (item.known_qty > 0 ? '已并入 ' + fmtUnits(item.known_qty) + ' 件（有未知）' : '已并入（件数未知）')
          : '已并入 ' + fmtUnits(item.units) + ' 件';
        return '<li>' + esc(item.sku) + ' → ' + esc(item.target_sku) + '（' + label + '）</li>';
      }).join('');
      mergedGroups.push('<li>' + esc(t.name) + '：<ul>' + lis + '</ul></li>');
    });
    var mergedHtml = '';
    if (mergedGroups.length) {
      mergedHtml = '<details><summary>已并入 SKU（组件原始件数）</summary><ul>' +
        mergedGroups.join('') + '</ul></details>';
    }
    var detailHtml = '';
    if (detailGroups.length) {
      detailHtml = '<details><summary>未配对 SKU 明细（按 Team）</summary><ul>' +
        detailGroups.join('') + '</ul></details>';
    }
    if (!lines.length && !detailHtml && !mergedHtml) return '';
    var count = (snapshot.diagnostics || []).length + (unmapped.length ? 1 : 0);
    return '<details class="diag"><summary>数据诊断（' + count + '）</summary><ul>' +
      lines.join('') + '</ul>' + detailHtml + mergedHtml + '</details>';
  }

  function renderWalmartHtml(snapshot, state) {
    if (!snapshot || snapshot.ok === false) return '<div class="warnbox">' + esc((snapshot && snapshot.error) || 'WALMART 数据暂不可用') + '</div>';
    state = state || {};
    var months = snapshot.months || [], data = snapshot.walmart || {}, shops = data.shops || [];
    if (!months.length) return '<div class="warnbox">WALMART 暂无月份数据</div>';
    var h = '<div class="matrix-summary"><strong>WALMART 概览</strong> · 每条有效售后计 1；按店铺和仓库 SKU 精确匹配，无销量月份向前归到最近有销量月份。</div>';
    if (state.shop) {
      var month = state.walmartMonth || snapshot.current_month || months[months.length - 1];
      var selectedShops = state.shop === '__all__' ? shops : shops.filter(function (s) { return s.account === state.shop; });
      if (!selectedShops.length) return '<div class="warnbox">未找到 Walmart 店铺</div>';
      var selectedAccounts = Object.create(null), skuMap = Object.create(null);
      selectedShops.forEach(function (s) { selectedAccounts[s.account] = true; });
      (data.sku_month || []).forEach(function (r) {
        if (!selectedAccounts[r.store]) return;
        var item = skuMap[r.sku] || {sku:r.sku,display_name:r.display_name||'',numerator:0,denominator:0,months:{}};
        if (r.month === month) { item.numerator += Number(r.numerator)||0; item.denominator += Number(r.denominator)||0; }
        skuMap[r.sku] = item;
      });
      var rows = Object.keys(skuMap).map(function (key) { var r=skuMap[key]; r.rate=r.denominator ? r.numerator*100/r.denominator : null; return r; })
        .filter(function (r) { return r.denominator || r.numerator; })
        .sort(function (a,b) { return compareRateRows(a,b) || String(a.sku).localeCompare(String(b.sku)); });
      var shopLabel = state.shop === '__all__' ? 'WALMART 合计' : (selectedShops[0].label || selectedShops[0].account);
      h += '<div class="crumb"><button data-bind="walmart-back">← 返回矩阵</button><span>/</span><b>WALMART · ' + esc(shopLabel) + '</b><span>/</span><b>' + esc(month) + '</b></div>';
      h += '<div class="chips">' + months.map(function (m) { return '<button data-bind="walmart-month" data-month="' + esc(m) + '" class="' + (m === month ? 'on' : '') + '">' + esc(m) + '</button>'; }).join('') + '</div>';
      h += '<div class="amazon-month-cols"><div class="amazon-month-list"><h3>' + esc(month) + ' 有数据的 SKU</h3><p>按售后率排序；点击 SKU 查看原因和月度趋势。</p><ul class="amazon-sku-list">';
      rows.forEach(function (r) {
        var reasons = (data.reasons || []).filter(function (x) { return selectedAccounts[x.store] && x.sku === r.sku && x.month === month; });
        h += '<li><button type="button" data-bind="walmart-sku" data-sku="' + esc(r.sku) + '" aria-pressed="' + (state.walmartSku===r.sku?'true':'false') + '" class="' + (state.walmartSku===r.sku?'on':'') + '">' + renderSkuLabelHtml(r.sku,r.display_name) + '<span class="amazon-sku-metrics">售后记录 ' + fmtUnits(r.numerator) + ' 条 · 销量 ' + fmtUnits(r.denominator) + ' · 归因 ' + esc(reasons.length?reasons.length+' 类':'未注明') + '</span><span class="rate-emphasis">' + fmtRate(r.rate) + '</span></button></li>';
      });
      if (!rows.length) h += '<li><div class="warnbox">该月无可展示 SKU</div></li>';
      h += '</ul></div><div class="amazon-month-detail-panel">';
      if (state.walmartSku) {
        var selectedRow=rows.filter(function(r){return r.sku===state.walmartSku;})[0];
        var history = (data.sku_month || []).filter(function (r) { return selectedAccounts[r.store] && r.sku === state.walmartSku; });
        var values = months.map(function (m) { var n=0,d=0; history.forEach(function(x){if(x.month===m){n+=Number(x.numerator)||0;d+=Number(x.denominator)||0;}}); return d?n*100/d:null; });
        h += '<div class="card"><h3>' + renderSkuLabelHtml(state.walmartSku, selectedRow&&selectedRow.display_name) + ' · ' + esc(month) + ' 售后原因</h3><p>' + shopLabel + ' · 售后记录 ' + fmtUnits(selectedRow&&selectedRow.numerator) + ' 条 / 销量 ' + fmtUnits(selectedRow&&selectedRow.denominator) + ' · 售后率 ' + fmtRate(selectedRow&&selectedRow.rate) + '</p>';
        var grouped = Object.create(null);
        (data.reasons || []).forEach(function (r) { if (selectedAccounts[r.store] && r.sku === state.walmartSku && r.month === month) grouped[r.reason]=(grouped[r.reason]||0)+r.count; });
        var total = Object.keys(grouped).reduce(function (sum,k) { return sum+grouped[k]; },0);
        var items = Object.keys(grouped).map(function (category) { return {category:category,count:grouped[category],share:total?grouped[category]*100/total:0}; });
        h += items.length ? renderReasonPieHtml(items,state.walmartSku+' '+month+' 售后原因占比') : '<p>该 SKU 该月没有有效售后记录。</p>';
        if (items.length) h += '<table class="sk"><thead><tr><th>售后原因</th><th>数量</th><th>占比</th></tr></thead><tbody>' + items.sort(function(a,b){return b.count-a.count;}).map(function(item){return '<tr><td>' + esc(item.category) + ' ×' + fmtUnits(item.count) + '</td><td>' + fmtUnits(item.count) + '</td><td>' + fmtRate(item.share) + '</td></tr>';}).join('') + '</tbody></table>';
        h += '<h4>月度售后率</h4>' + renderLineChartHtml([{name:state.walmartSku,color:color(0),values:values}],months,{fmt:fmtRate,mark:months.indexOf(month),label:state.walmartSku+' 月度售后率折线图'}) + '</div>';
      } else h += '<div class="warnbox">请选择 SKU 查看售后原因和月度趋势。</div>';
    h += '</div></div>';
      return h;
    }
    h += '<table class="hm"><thead><tr><th>店铺</th>' + months.map(function (m) { return '<th>' + monthLabel(m) + '</th>'; }).join('') + '<th>累计销量</th><th>合计售后率</th></tr></thead><tbody>';
    var totalSales = 0, totalReturns = 0;
    shops.forEach(function (s) { months.forEach(function (m) { var v = s.months[m] || {}; totalSales += Number(v.denominator) || 0; totalReturns += Number(v.numerator) || 0; }); });
    h += '<tr class="amazon-total"><th scope="row" class="n">WALMART 合计</th>';
    months.forEach(function (m) { var c = data.totals[m] || {}; h += '<td class="rate-na"><button data-bind="walmart-cell" data-shop="__all__" data-month="' + esc(m) + '"><span class="amazon-total-rate">' + fmtRate(c.rate) + '</span><small class="amazon-total-counts">' + fmtUnits(c.numerator) + '/' + fmtUnits(c.denominator) + '</small></button></td>'; });
    h += '<td>' + fmtUnits(totalSales) + '</td><td class="rate-emphasis">' + fmtRate(totalSales ? totalReturns * 100 / totalSales : null) + '</td></tr>';
    shops.forEach(function (s) {
      var den=0,num=0; months.forEach(function (m) { var c=s.months[m]||{}; den+=Number(c.denominator)||0; num+=Number(c.numerator)||0; });
      h += '<tr><td class="n">' + esc(s.label || s.account) + '</td>';
      months.forEach(function (m) { var c=s.months[m]||{}; h += '<td class="rate-na"><button data-bind="walmart-cell" data-shop="' + esc(s.account) + '" data-month="' + esc(m) + '" aria-label="' + esc(s.label + ' ' + m + ' 售后率 ' + fmtRate(c.rate)) + '">' + fmtRate(c.rate) + '<small class="amazon-total-counts">' + fmtUnits(c.numerator) + '/' + fmtUnits(c.denominator) + '</small></button></td>'; });
      h += '<td>' + fmtUnits(den) + '</td><td class="rate-emphasis">' + fmtRate(den ? num*100/den : null) + '</td></tr>';
    });
    h += '</tbody></table>';
    var diag=data.diagnostic_rows||[];
    h += '<details class="diag"><summary>数据诊断（' + diag.length + '）</summary>';
    h += diag.length ? '<table class="sk"><thead><tr><th>页签</th><th>行</th><th>SKU</th><th>处理</th></tr></thead><tbody>' + diag.map(function (d) { return '<tr><td>' + esc(d.sheet||'销量表') + '</td><td>' + esc(d.row==null?'—':d.row) + '</td><td>' + esc(d.sku||'—') + '</td><td>' + esc(d.reason) + '</td></tr>'; }).join('') + '</tbody></table>' : '<p>无异常行。</p>';
    return h + '</details>';
  }

  function initBoard() {
    var state = {
      view: 'all',
      shop: null,
      month: null,
      selectedSku: null,
      independentMonth: null,
      independentSku: null,
      skuSearch: '',
      matrixMode: 'store',
      amazonMonth: null,
      amazonSku: null,
      productPage: 1,
      productQuery: '',
      snapshot: null,
      error: null,
      wayfairSnapshot: null,
      wayfairError: null,
      independentSnapshot: null,
      independentError: null,
      walmartSnapshot: null,
      walmartError: null,
      walmartMonth: null,
      walmartSku: null,
      fetchSeq: 0
    };
    var sessionCacheKey = 'voc-board-snapshots-v1';
    function restoreSessionSnapshots() {
      try {
        if (typeof sessionStorage === 'undefined') return;
        var saved = JSON.parse(sessionStorage.getItem(sessionCacheKey) || '{}');
        state.snapshot = saved.amazon || null;
        state.wayfairSnapshot = saved.wayfair || null;
        state.walmartSnapshot = saved.walmart || null;
        state.independentSnapshot = saved.independent || null;
        function staleError(snapshot) {
          return snapshot && (snapshot.stale || snapshot.error) ? {
            message: snapshot.error || '数据已过期，显示上次成功数据',
            last_success_at: snapshot.last_success_at || snapshot.fetched_at || null
          } : null;
        }
        state.error = staleError(state.snapshot);
        state.wayfairError = staleError(state.wayfairSnapshot);
        state.walmartError = staleError(state.walmartSnapshot);
        state.independentError = staleError(state.independentSnapshot);
      } catch (_) {}
    }
    function saveSessionSnapshots() {
      try {
        if (typeof sessionStorage === 'undefined') return;
        sessionStorage.setItem(sessionCacheKey, JSON.stringify({
          amazon: state.snapshot,
          wayfair: state.wayfairSnapshot,
          walmart: state.walmartSnapshot,
          independent: state.independentSnapshot
        }));
      } catch (_) {}
    }
    var navEl = document.getElementById('nav');
    var mainEl = document.getElementById('main');
    var bannerEl = document.getElementById('banner');
    var staleEl = document.getElementById('stale-banner');

    var pinnedProductTip = null;

    function hideProductTip(chart) {
      if (!chart) return;
      var tip = chart.querySelector('.tip.product-tip');
      if (!tip) return;
      tip.style.display = 'none';
      tip.classList.remove('pinned');
      if (pinnedProductTip === tip) pinnedProductTip = null;
    }

    function pinProductTip(tip) {
      if (!tip) return;
      unpinProductTip();
      tip.style.display = 'block';
      tip.classList.add('pinned');
      pinnedProductTip = tip;
    }

    function unpinProductTip() {
      if (pinnedProductTip) {
        pinnedProductTip.classList.remove('pinned');
        if (pinnedProductTip.style.display !== 'none') {
          pinnedProductTip.style.display = 'none';
        }
      }
      pinnedProductTip = null;
    }

    function showProductTipFromCircle(circle, pin) {
      var chart = circle.closest('[data-product-chart]');
      if (!chart) return;
      var tip = chart.querySelector('.tip.product-tip');
      if (!tip) return;
      if (pinnedProductTip && pinnedProductTip !== tip) {
        unpinProductTip();
      }
      var sku = chart.getAttribute('data-sku');
      var month = circle.getAttribute('data-month');
      tip.innerHTML = renderProductReasonTooltipHtml(activeSnapshot(), sku, month);
      requestSourceTranslations(tip);
      tip.style.display = 'block';
      if (pin) {
        pinProductTip(tip);
      } else if (pinnedProductTip !== tip) {
        tip.classList.remove('pinned');
      }
      var chartRect = chart.getBoundingClientRect();
      var circleRect = circle.getBoundingClientRect();
      var tipRect = tip.getBoundingClientRect();
      var left = circleRect.left - chartRect.left + circleRect.width + 12;
      if (left + tipRect.width > chartRect.width - 8) {
        left = circleRect.left - chartRect.left - tipRect.width - 12;
        if (left < 8) left = Math.max(8, chartRect.width - tipRect.width - 8);
      }
      tip.style.left = left + 'px';
      tip.style.top = Math.max(0, circleRect.top - chartRect.top - 10) + 'px';
    }

    function attachChartHover(root) {
      root.querySelectorAll('[data-chart] circle').forEach(function (c) {
        c.addEventListener('mouseenter', function () {
          var chart = c.closest('[data-chart]');
          if (!chart) return;
          var isProduct = chart.hasAttribute('data-product-chart');
          if (isProduct) {
            showProductTipFromCircle(c, false);
            return;
          }
          var tip = chart.querySelector('.tip');
          if (!tip) return;
          var chartType = chart.getAttribute('data-chart');
          var fmt = chartType === 'rate' ? fmtRate : fmtUnits;
          tip.style.display = 'block';
          tip.innerHTML = '<b>' + esc(c.getAttribute('data-series')) + '</b><br>' +
            esc(c.getAttribute('data-month')) + ' · ' + fmt(Number(c.getAttribute('data-value')));
        });
        c.addEventListener('mousemove', function (e) {
          var chart = c.closest('[data-chart]');
          if (!chart || chart.hasAttribute('data-product-chart')) return;
          var tip = chart.querySelector('.tip');
          if (!tip) return;
          var r = chart.getBoundingClientRect();
          tip.style.left = (e.clientX - r.left + 12) + 'px';
          tip.style.top = (e.clientY - r.top - 40) + 'px';
        });
        c.addEventListener('mouseleave', function () {
          var chart = c.closest('[data-chart]');
          if (!chart) return;
          if (chart.hasAttribute('data-product-chart')) return;
          var tip2 = chart.querySelector('.tip');
          if (tip2) tip2.style.display = 'none';
        });
        c.addEventListener('focus', function () {
          if (c.closest('[data-product-chart]')) showProductTipFromCircle(c, false);
        });
        c.addEventListener('click', function (e) {
          if (!c.closest('[data-product-chart]')) return;
          e.preventDefault();
          e.stopPropagation();
          showProductTipFromCircle(c, true);
        });
        c.addEventListener('keydown', function (e) {
          if (!c.closest('[data-product-chart]')) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            showProductTipFromCircle(c, true);
          } else if (e.key === 'Escape') {
            var chart = c.closest('[data-product-chart]');
            hideProductTip(chart);
          }
        });
      });
      root.querySelectorAll('[data-product-chart]').forEach(function (chart) {
        chart.addEventListener('mouseleave', function () {
          var tip = chart.querySelector('.tip.product-tip');
          if (tip && pinnedProductTip !== tip && !tip.matches(':hover')) hideProductTip(chart);
        });
        chart.addEventListener('focusout', function (e) {
          if (pinnedProductTip) return;
          if (chart.contains(e.relatedTarget)) return;
          var tip = chart.querySelector('.tip.product-tip');
          if (tip) tip.style.display = 'none';
        });
        chart.addEventListener('click', function (e) {
          if (e.target.closest && e.target.closest('.tip-close')) {
            e.preventDefault();
            e.stopPropagation();
            hideProductTip(chart);
          }
        });
      });
    }

    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape') return;
      unpinProductTip();
      mainEl.querySelectorAll('.tip.product-tip').forEach(function (tip) {
        tip.style.display = 'none';
        tip.classList.remove('pinned');
      });
    });

    function activeSnapshot() {
      return currentSnapshot(state);
    }

    function activeError() {
      if (state.view === 'Wayfair') return state.wayfairError;
      if (state.view === 'Independent') return state.independentError;
      if (state.view === 'Walmart') return state.walmartError;
      return state.error;
    }

    function render() {
      unpinProductTip();
      navEl.innerHTML = renderNavHtml(state);
      var snap = activeSnapshot();
      var err = activeError();
      if (!snap) {
        bannerEl.innerHTML = '<span class="live"><i></i><span>暂无数据</span></span>';
        staleEl.innerHTML = err ?
          renderStaleHtml(null, (err && err.message) || String(err)) : '';
        if (err) {
          mainEl.innerHTML = '<div class="warnbox">加载失败：' +
            esc((err && err.message) || String(err)) +
            '</div><div class="warnbox"><button data-bind="action" data-action="retry">重试</button></div>';
        } else {
          mainEl.innerHTML = '<div class="warnbox">正在加载多维表格…</div>';
        }
        return;
      }
      bannerEl.innerHTML = state.view === 'Independent'
        ? '<span class="live"><i></i><span>SHOPIFY 只读实时聚合</span></span>'
        : (state.view === 'Walmart'
          ? '<span class="live"><i></i><span>WALMART 只读实时聚合</span></span>'
          : renderBannerHtml(snap));
      if (err) {
        staleEl.innerHTML = renderStaleHtml(
          (err.last_success_at || snap.last_success_at || snap.fetched_at),
          (err.message || String(err))
        );
      } else {
        staleEl.innerHTML = '';
      }
      if (state.view === 'Independent') {
        mainEl.innerHTML = renderIndependentHtml(snap, state);
        requestSourceTranslations(mainEl);
        return;
      }
      if (state.view === 'Walmart') {
        mainEl.innerHTML = renderWalmartHtml(snap, state);
        return;
      }
      var content = state.shop ?
        renderDetailHtml(snap, state) :
        renderMatrixHtml(snap, state);
      mainEl.innerHTML = content + renderDiagnosticsHtml(snap);
      attachChartHover(mainEl);
      requestSourceTranslations(mainEl);
    }

    function validateSnapshotShape(snap) {
      if (!snap || typeof snap !== 'object') {
        throw new Error('看板数据不是对象');
      }
      if (snap.ok !== true) {
        throw new Error(snap.error || '看板数据状态异常');
      }
      if (!Array.isArray(snap.teams)) {
        throw new Error('看板 teams 必须是数组');
      }
      if (!Array.isArray(snap.months)) {
        throw new Error('看板 months 必须是数组');
      }
      snap.teams.forEach(function (team) {
        if (!team || typeof team !== 'object') {
          throw new Error('看板团队数据无效');
        }
        if (!Array.isArray(team.shops)) {
          throw new Error('看板店铺数据必须是数组');
        }
        team.shops.forEach(function (shop) {
          if (!shop || typeof shop !== 'object') {
            throw new Error('看板店铺数据无效');
          }
          if (!Array.isArray(shop.skus)) {
            throw new Error('看板 SKU 数据必须是数组');
          }
        });
      });
      return true;
    }

    function reconcileSelectedSku(newSnapshot, currentState) {
      if (!currentState.shop) return;
      var shop = findShop(newSnapshot, currentState.shop);
      var validIds = [];
      if (shop && Array.isArray(shop.skus)) {
        shop.skus.forEach(function (sku) {
          if (sku && typeof sku === 'object' && typeof sku.sku === 'string') validIds.push(sku.sku);
        });
      }
      var selected = getSkuIdentity(shop, currentState.selectedSku);
      if (!selected || validIds.indexOf(selected) < 0) selected = validIds[0] || null;
      currentState.selectedSku = selected;
    }

    function handleResponse(r) {
      if (!r.ok) {
        return r.json().then(function (data) {
          var msg = data && (data.error || data.detail || data.message);
          throw new Error(msg ? 'HTTP ' + r.status + ': ' + msg : 'HTTP ' + r.status);
        }, function () {
          throw new Error('HTTP ' + r.status);
        });
      }
      return r.json().catch(function () {
        throw new Error('看板响应不是 JSON');
      });
    }

    function fetchAmazon(refresh, allowInactive) {
      var seq = ++state.fetchSeq;
      return fetch(refresh ? '/api/bitable/board?refresh=1' : '/api/bitable/board')
        .then(handleResponse)
        .then(function (snap) {
          if (seq !== state.fetchSeq) return;
          if (!allowInactive && (state.view === 'Wayfair' || state.view === 'Independent' || state.view === 'Walmart')) return;
          validateSnapshotShape(snap);
          if (snap.platform && snap.platform !== 'Amazon') {
            var amazonError = { message: '平台数据不匹配：仅能接入Amazon数据' };
            if (state.snapshot) {
              amazonError.last_success_at = state.snapshot.last_success_at || state.snapshot.fetched_at;
            }
            state.error = amazonError;
            if (state.view === 'all' || state.view.indexOf('Team ') === 0) render();
            return;
          }
          state.snapshot = snap;
          saveSessionSnapshots();
          reconcileSelectedSku(snap, state);
          if (state.amazonMonth && (!Array.isArray(snap.months) || snap.months.indexOf(state.amazonMonth) < 0)) {
            state.amazonMonth = null;
            state.amazonSku = null;
          }
          if (state.amazonMonth) {
            var agg = aggregateAmazonSkuMonths(snap);
            var stillValid = false;
            agg.items.forEach(function (item) {
              var rec = item.months[state.amazonMonth];
              if (state.amazonSku && String(item.sku) === String(state.amazonSku) && rec && rec.numerator !== null && rec.numerator > 0) stillValid = true;
            });
            if (!stillValid) state.amazonSku = null;
          }
          if (!state.shop && !state.selectedSku && snap.teams.length) {
            var firstShop = snap.teams[0].shops && snap.teams[0].shops[0];
            if (firstShop && firstShop.skus && firstShop.skus.length) {
              state.selectedSku = firstShop.skus[0].sku;
            }
          }
          if (snap.stale || snap.error) {
            state.error = {
              message: snap.error || '数据已过期，显示上次成功数据',
              last_success_at: snap.last_success_at || snap.fetched_at || null
            };
          } else {
            state.error = null;
          }
          if (state.view === 'all' || state.view.indexOf('Team ') === 0) render();
        })
        .catch(function (err) {
          if (seq !== state.fetchSeq) return;
          if (!allowInactive && (state.view === 'Wayfair' || state.view === 'Independent' || state.view === 'Walmart')) return;
          var errorObj = { message: (err && err.message) ? err.message : String(err) };
          if (state.snapshot) {
            errorObj.last_success_at = state.snapshot.last_success_at || state.snapshot.fetched_at;
          }
          state.error = errorObj;
          if (state.view === 'all' || state.view.indexOf('Team ') === 0) render();
        });
    }

    function fetchWayfair(refresh, allowInactive) {
      var seq = ++state.fetchSeq;
      return fetch(refresh ? '/api/bitable/wayfair?refresh=1' : '/api/bitable/wayfair')
        .then(handleResponse)
        .then(function (snap) {
          if (seq !== state.fetchSeq) return;
          if (!allowInactive && state.view !== 'Wayfair') return;
          validateSnapshotShape(snap);
          if (snap.platform !== 'Wayfair') {
            var wayfairError = { message: '平台数据不匹配：仅能接入Wayfair数据' };
            if (state.wayfairSnapshot) {
              wayfairError.last_success_at = state.wayfairSnapshot.last_success_at || state.wayfairSnapshot.fetched_at;
            }
            state.wayfairError = wayfairError;
            if (state.view === 'Wayfair') render();
            return;
          }
          state.wayfairSnapshot = snap;
          saveSessionSnapshots();
          reconcileSelectedSku(snap, state);
          if (!state.shop && !state.selectedSku && snap.teams.length) {
            var firstShop = snap.teams[0].shops && snap.teams[0].shops[0];
            if (firstShop && firstShop.skus && firstShop.skus.length) {
              state.selectedSku = firstShop.skus[0].sku;
            }
          }
          if (snap.stale || snap.error) {
            state.wayfairError = {
              message: snap.error || '数据已过期，显示上次成功数据',
              last_success_at: snap.last_success_at || snap.fetched_at || null
            };
          } else {
            state.wayfairError = null;
          }
          if (state.view === 'Wayfair') render();
        })
        .catch(function (err) {
          if (seq !== state.fetchSeq) return;
          if (!allowInactive && state.view !== 'Wayfair') return;
          var errorObj = { message: (err && err.message) ? err.message : String(err) };
          if (state.wayfairSnapshot) {
            errorObj.last_success_at = state.wayfairSnapshot.last_success_at || state.wayfairSnapshot.fetched_at;
          }
          state.wayfairError = errorObj;
          if (state.view === 'Wayfair') render();
        });
    }

    function fetchIndependent(refresh, allowInactive) {
      var seq = ++state.fetchSeq;
      return fetch(refresh ? '/api/bitable/independent?refresh=1' : '/api/bitable/independent')
        .then(handleResponse)
        .then(function (snap) {
          if (seq !== state.fetchSeq || (!allowInactive && state.view !== 'Independent')) return;
          if (snap.platform !== 'Independent') throw new Error('SHOPIFY 尚未接入：平台数据不匹配');
          if (snap.ok !== true) throw new Error('SHOPIFY 尚未接入：' + (snap.error || 'SHOPIFY 数据状态异常'));
          state.independentSnapshot = snap;
          saveSessionSnapshots();
          state.independentError = snap.stale || snap.error ? {
            message: snap.error || '数据已过期，显示上次成功数据',
            last_success_at: snap.last_success_at || snap.fetched_at || null
          } : null;
          if (state.view === 'Independent') render();
        })
        .catch(function (err) {
          if (seq !== state.fetchSeq || (!allowInactive && state.view !== 'Independent')) return;
          var message = (err && err.message) ? err.message : '数据读取失败';
          if (message.indexOf('SHOPIFY') < 0) message = 'SHOPIFY 尚未接入：' + message;
          state.independentError = { message: message };
          if (state.view === 'Independent') render();
        });
    }

    function fetchWalmart(refresh, allowInactive) {
      var seq = ++state.fetchSeq;
      return fetch(refresh ? '/api/bitable/walmart?refresh=1' : '/api/bitable/walmart')
        .then(handleResponse).then(function (snap) {
          if (seq !== state.fetchSeq || (!allowInactive && state.view !== 'Walmart')) return;
          if (snap.platform !== 'Walmart') throw new Error('WALMART 平台数据不匹配');
          if (snap.ok !== true) throw new Error(snap.error || 'WALMART 数据状态异常');
          state.walmartSnapshot = snap;
          saveSessionSnapshots();
          state.walmartError = snap.stale || snap.error ? {message:snap.error || '数据已过期',last_success_at:snap.last_success_at || snap.fetched_at} : null;
          if (state.view === 'Walmart') render();
        }).catch(function (err) {
          if (seq !== state.fetchSeq || (!allowInactive && state.view !== 'Walmart')) return;
          state.walmartError = {message:(err && err.message) || 'WALMART 数据读取失败'};
          if (state.view === 'Walmart') render();
        });
    }

    function fetchView(view, refresh, allowInactive) {
      if (view === 'Wayfair') return fetchWayfair(refresh, allowInactive);
      if (view === 'Independent') return fetchIndependent(refresh, allowInactive);
      if (view === 'Walmart') return fetchWalmart(refresh, allowInactive);
      return fetchAmazon(refresh, allowInactive);
    }

    var readQueue = [];
    var activeRead = null;
    function queueRead(key, runner, background) {
      if (activeRead && activeRead.key === key && !background) return activeRead.promise;
      var queued = readQueue.find(function (job) { return job.key === key; });
      if (queued) {
        if (!background) {
          readQueue = readQueue.filter(function (job) { return job !== queued; });
          readQueue.unshift(queued);
        }
        return queued.promise;
      }
      var resolveJob;
      var job = { key: key, runner: runner, promise: new Promise(function (resolve) { resolveJob = resolve; }) };
      job.resolve = resolveJob;
      if (background) readQueue.push(job); else readQueue.unshift(job);
      pumpReads();
      return job.promise;
    }

    function pumpReads() {
      if (activeRead || !readQueue.length) return;
      activeRead = readQueue.shift();
      Promise.resolve().then(activeRead.runner).catch(function () {}).then(function () {
        var done = activeRead;
        activeRead = null;
        done.resolve();
        pumpReads();
      });
    }

    function snapshotFor(view) {
      if (view === 'Wayfair') return state.wayfairSnapshot;
      if (view === 'Independent') return state.independentSnapshot;
      if (view === 'Walmart') return state.walmartSnapshot;
      return state.snapshot;
    }

    function fetchActive(refresh, force) {
      var view = state.view;
      if (!refresh && !force && snapshotFor(view)) return Promise.resolve(snapshotFor(view));
      var key = 'board:' + view + (refresh ? ':refresh' : '');
      return queueRead(key, function () { return fetchView(view, refresh, true); }, false);
    }

    function preloadBatchRead(path) {
      return queueRead('batch:' + path, function () {
        return fetch(path, { cache: 'no-store' }).then(handleResponse).catch(function () {});
      }, true);
    }

    function preloadSections() {
      var order = ['Wayfair', 'Walmart', 'Independent'];
      var chain = Promise.resolve();
      order.forEach(function (view) {
        chain = chain.then(function () {
          if (!snapshotFor(view)) return queueRead('board:' + view, function () {
            return fetchView(view, false, true);
          }, true);
        });
      });
      chain = chain.then(function () { return preloadBatchRead('/api/batch-aftersale'); });
      chain = chain.then(function () { return preloadBatchRead('/api/batch-aftersale/status'); });
      return chain;
    }

    document.addEventListener('input', function (e) {
      var target = e.target;
      if (!target || !target.getAttribute) return;
      if (target.getAttribute('data-bind') !== 'sku-search') return;
      state.skuSearch = target.value || '';
      var shop = activeSnapshot() ? findShop(activeSnapshot(), state.shop) : null;
      var visible = [];
      var q = state.skuSearch.trim().toLocaleLowerCase();
      if (shop && Array.isArray(shop.skus)) {
        shop.skus.forEach(function (s, i) {
          if (matchesSkuSearch(s, q)) visible.push(i);
        });
      }
      var rows = mainEl.querySelectorAll('[data-bind="sku-row"]');
      rows.forEach(function (row) {
        var index = Number(row.getAttribute('data-i'));
        row.hidden = visible.indexOf(index) < 0;
      });
      var count = mainEl.querySelector('.sku-search-count');
      if (count && shop) count.textContent = visible.length + ' / ' + shop.skus.length + ' 个SKU';
      var emptyRow = mainEl.querySelector('.sku-search-empty-row');
      if (emptyRow) emptyRow.hidden = visible.length > 0;
      if (!visible.length && !emptyRow) {
        var skuList = mainEl.querySelector('.amazon-sku-list');
        if (skuList) {
          emptyRow = document.createElement('li');
          emptyRow.className = 'sku-search-empty-row nac';
          emptyRow.textContent = '没有匹配的 SKU';
          skuList.appendChild(emptyRow);
        }
      } else if (visible.length && emptyRow && emptyRow.parentNode) {
        emptyRow.parentNode.removeChild(emptyRow);
      }
    });

    document.addEventListener('submit', function (e) {
      var form = e.target && e.target.closest ? e.target.closest('[data-bind="product-search"]') : null;
      if (!form) return;
      e.preventDefault();
      var input = form.querySelector('[data-bind="product-query"]');
      state.productQuery = input ? input.value.trim() : '';
      state.productPage = 1;
      render();
    });

    document.addEventListener('click', function (e) {
      var el = e.target.closest ? e.target.closest('[data-bind]') : null;
      if (!el) return;
      var bind = el.getAttribute('data-bind');

      if (bind === 'matrix-mode') {
        var newMode = el.getAttribute('data-mode') === 'product' ? 'product' : 'store';
        if (newMode === 'product' && state.view !== 'all' && state.view !== 'Wayfair') return;
        state.matrixMode = newMode;
        state.shop = null;
        state.month = null;
        state.amazonMonth = null;
        state.amazonSku = null;
        state.productPage = 1;
        state.productQuery = '';
        state.walmartMonth = null;
        unpinProductTip();
        render();
        return;
      }
      if (bind === 'product-page') {
        var delta = Number(el.getAttribute('data-delta')) || 0;
        state.productPage = (state.productPage || 1) + delta;
        render();
        return;
      }
      if (bind === 'nav') {
        var newView = el.getAttribute('data-view') || 'all';
        if (newView !== 'all') state.matrixMode = 'store';
        state.view = newView;
        state.shop = null;
        state.month = null;
        state.amazonMonth = null;
        state.amazonSku = null;
        state.selectedSku = null;
        state.skuSearch = '';
        state.productPage = 1;
        state.productQuery = '';
        unpinProductTip();
        render();
        fetchActive(false);
        return;
      }
      if (bind === 'amazon-month') {
        if (state.view !== 'all' || state.matrixMode === 'product') return;
        var snapForMonth = activeSnapshot();
        if (!snapForMonth || isWayfairSnapshot(snapForMonth)) return;
        var clickedMonth = el.getAttribute('data-month');
        if (!Array.isArray(snapForMonth.months) || snapForMonth.months.indexOf(clickedMonth) < 0) return;
        var totalForMonth = aggregateAmazonTotal(snapForMonth);
        if (!totalForMonth || !totalForMonth.months || !totalForMonth.months[clickedMonth] ||
          !totalForMonth.months[clickedMonth].known) return;
        state.amazonMonth = clickedMonth;
        state.amazonSku = null;
        state.shop = null;
        state.month = null;
        unpinProductTip();
        render();
        return;
      }
      if (bind === 'independent-month') {
        if (state.view !== 'Independent') return;
        state.independentMonth = el.getAttribute('data-month') || null;
        state.independentSku = null;
        render();
        return;
      }
      if (bind === 'independent-sku') {
        if (state.view !== 'Independent') return;
        state.independentSku = el.getAttribute('data-sku') || null;
        render();
        return;
      }
      if (bind === 'walmart-cell') {
        if (state.view !== 'Walmart') return;
        state.shop = el.getAttribute('data-shop');
        state.walmartMonth = el.getAttribute('data-month');
        render();
        return;
      }
      if (bind === 'walmart-month') {
        if (state.view !== 'Walmart') return;
        state.walmartMonth = el.getAttribute('data-month');
        state.walmartSku = null;
        render();
        return;
      }
      if (bind === 'walmart-sku') {
        if (state.view !== 'Walmart') return;
        state.walmartSku = el.getAttribute('data-sku');
        render();
        return;
      }
      if (bind === 'walmart-back') {
        state.shop = null;
        state.walmartMonth = null;
        state.walmartSku = null;
        render();
        return;
      }
      if (bind === 'amazon-sku') {
        if (state.view !== 'all' || state.matrixMode !== 'store' || !state.amazonMonth) return;
        var snapForSku = activeSnapshot();
        if (!snapForSku || isWayfairSnapshot(snapForSku)) return;
        var forgedSku = el.getAttribute('data-sku');
        var agg = aggregateAmazonSkuMonths(activeSnapshot());
        var valid = false;
        agg.items.forEach(function (item) {
          var rec = item.months[state.amazonMonth];
          if (String(item.sku) === String(forgedSku) && rec && rec.numerator !== null && rec.numerator > 0) valid = true;
        });
        if (!valid) return;
        state.amazonSku = forgedSku;
        render();
        return;
      }
      if (bind === 'amazon-back') {
        state.amazonMonth = null;
        state.amazonSku = null;
        render();
        return;
      }
      if (bind === 'matrix-cell') {
        state.amazonMonth = null;
        state.amazonSku = null;
        state.shop = el.getAttribute('data-shop');
        state.month = el.getAttribute('data-month');
        state.skuSearch = '';
        // 设置默认选中第一个 SKU
        var shop = activeSnapshot() ? findShop(activeSnapshot(), state.shop) : null;
        if (shop && shop.skus && shop.skus.length) {
          state.selectedSku = shop.skus[0].sku;
        } else {
          state.selectedSku = null;
        }
        render();
        return;
      }
      if (bind === 'month-chip') {
        state.month = el.getAttribute('data-month');
        render();
        return;
      }
      if (bind === 'sku-row') {
        var idx = Number(el.getAttribute('data-i'));
        var shop2 = activeSnapshot() ? findShop(activeSnapshot(), state.shop) : null;
        if (shop2 && shop2.skus && idx >= 0 && idx < shop2.skus.length) {
          state.selectedSku = shop2.skus[idx].sku;
        }
        render();
        return;
      }
      if (bind === 'action') {
        var action = el.getAttribute('data-action');
        if (action === 'back') {
          state.shop = null;
          state.month = null;
          state.amazonMonth = null;
          state.amazonSku = null;
          state.skuSearch = '';
          render();
        } else if (action === 'refresh' || action === 'retry') {
          fetchActive(true);
        }
        return;
      }
    });

    restoreSessionSnapshots();
    render();
    fetchActive(false);
    preloadSections();
  }

  if (typeof document !== 'undefined') {
    initBoard();
  }

  if (typeof module !== 'undefined') {
    module.exports = {
      fmtUnits: fmtUnits,
      fmtRate: fmtRate,
      esc: esc,
      requestSourceTranslations: requestSourceTranslations,
      matchesSkuSearch: matchesSkuSearch,
      monthLabel: monthLabel,
      renderBannerHtml: renderBannerHtml,
      renderStaleHtml: renderStaleHtml,
      renderDiagnosticsHtml: renderDiagnosticsHtml,
      renderMatrixHtml: renderMatrixHtml,
      renderDetailHtml: renderDetailHtml,
      renderLineChartHtml: renderLineChartHtml,
      renderAftersaleHtml: renderAftersaleHtml,
      renderIndependentHtml: renderIndependentHtml,
      renderWalmartHtml: renderWalmartHtml,
      renderReasonsHtml: renderReasonsHtml,
      renderReasonPieHtml: renderReasonPieHtml,
      aggregateProductMonths: aggregateProductMonths,
      renderProductMonthsHtml: renderProductMonthsHtml,
      aggregateProductReasons: aggregateProductReasons,
      renderProductReasonTooltipHtml: renderProductReasonTooltipHtml,
      aggregateAmazonSkuMonths: aggregateAmazonSkuMonths,
      renderAmazonMonthDetailHtml: renderAmazonMonthDetailHtml,
      redirectStandaloneBoard: redirectStandaloneBoard
    };
  }
})();
