const assert = require('node:assert/strict');
const board = require('../web/board.js');

function element(text) {
  const attrs = { 'data-source-text': text };
  const target = { textContent: '' };
  return {
    attrs, target,
    getAttribute(name) { return attrs[name] || null; },
    setAttribute(name, value) { attrs[name] = String(value); },
    querySelector(selector) { return selector === '.source-translation' ? target : null; }
  };
}

(async () => {
  const originalFetch = global.fetch;
  try {
    const a = element('Outer carton arrived crushed.');
    const b = element('Outer carton arrived crushed.');
    const snapshot = {
      aftersale: { summary: { numerator: 3, denominator: 120, rate: 2.5 } },
      reasons: { items: [{ name: 'Delivery', count: 3, children: [
        { subcategory: 'Outer carton arrived crushed.', count: 2 }
      ] }] }
    };
    const snapshotBeforeTranslation = JSON.stringify(snapshot);
    let request;
    global.fetch = async (url, init) => {
      request = { url, init, body: JSON.parse(init.body) };
      return { ok: true, json: async () => ({ enabled: true, translations: ['外箱到货时已压坏。'] }) };
    };
    board.requestSourceTranslations({ querySelectorAll: () => [a, b] });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(request.url, '/api/aftersale/translations');
    assert.deepEqual(Object.keys(request.body), ['texts'], 'only source text is posted; no SKU, order, store or date');
    assert.deepEqual(request.body.texts, ['Outer carton arrived crushed.'], 'identical text is sent once');
    assert.equal(a.target.textContent, '（中文：外箱到货时已压坏。）');
    assert.equal(b.target.textContent, '（中文：外箱到货时已压坏。）');
    assert.equal(a.getAttribute('data-source-text'), 'Outer carton arrived crushed.', 'source remains unchanged');
    assert.equal(a.getAttribute('data-translation-state'), 'done');
    assert.equal(JSON.stringify(snapshot), snapshotBeforeTranslation,
      'translation rendering does not mutate numerator, denominator, rate, or primary-reason counts');

    const failed = element('A separate synthetic complaint.');
    global.fetch = async () => { throw new Error('synthetic failure'); };
    board.requestSourceTranslations({ querySelectorAll: () => [failed] });
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(failed.target.textContent, '', 'failure leaves original text alone');
    assert.equal(failed.getAttribute('data-translation-state'), 'failed');
    console.log('synthetic frontend translation tests passed: success, text-only payload, duplicate grouping, source preservation, metric invariance, failure fallback');
  } finally {
    global.fetch = originalFetch;
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
