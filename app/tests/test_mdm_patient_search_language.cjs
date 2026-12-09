const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {resolve} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const html = readFileSync(resolve(__dirname, '../HTML/mdm-patient-search.html'), 'utf8');
const script = html.slice(html.indexOf('    function codingDisplay('), html.indexOf('    function observationValue('));

function clinicalView(fetch) {
  const statuses = [];
  const rendered = [];
  const context = vm.createContext({
    outputLanguage: {value: 'fr'},
    translationCache: new Map(),
    codesToTranslate: null,
    translationGeneration: 0,
    translationStatus: {},
    AbortController, setTimeout, clearTimeout, fetch,
    console: {warn() {}},
    setStatus: (target, message, error = false) => statuses.push({message, error}),
    renderClinicalView: (result, payload) => {
      rendered.push(payload.concepts.map(concept => context.codingDisplay(concept)));
    }
  });
  vm.runInContext(script, context);
  return {context, statuses, rendered};
}

const snomed = code => ({
  text: 'Original',
  coding: [{system: 'http://snomed.info/sct', code}],
});

test('translates displayed SNOMED terms using only codes, preserving the original data', async () => {
  const calls = [];
  const {context, rendered} = clinicalView(async (url, options) => {
    calls.push({url, body: JSON.parse(options.body)});
    return {ok: true, json: async () => ({
      parameter: [{name: 'display', valueString: 'Traduit'}]
    })};
  });
  const payload = {concepts: [snomed('195967001'), snomed('195967001'), {text: 'Freitext'}]};
  const original = JSON.stringify(payload);
  await context.renderClinicalInLanguage({}, payload);
  assert.deepEqual(rendered, [['Original', 'Original', 'Freitext'], ['Traduit', 'Traduit', 'Freitext']]);
  assert.equal(JSON.stringify(payload), original);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/terminology/CodeSystem/$lookup');
  assert.deepEqual(calls[0].body.parameter[0].valueCoding, {
    system: 'http://snomed.info/sct',
    version: 'http://snomed.info/sct/2011000195101',
    code: '195967001',
  });
  assert.equal(calls[0].body.parameter[1].valueCode, 'fr');
  await context.renderClinicalInLanguage({}, payload);
  assert.equal(calls.length, 1);
});

test('reports unavailable translations and keeps original text', async () => {
  const {context, statuses, rendered} = clinicalView(async () => ({ok: false, status: 502}));
  await context.renderClinicalInLanguage({}, {concepts: [snomed('195967001')]});
  assert.deepEqual(rendered.at(-1), ['Original']);
  assert.equal(statuses.at(-1).error, true);
  assert.match(statuses.at(-1).message, /Originale bleiben erhalten/);
});

test('ignores a late response from a previous language', async () => {
  let finishFrench;
  const {context, rendered} = clinicalView((url, options) => {
    const language = JSON.parse(options.body).parameter[1].valueCode;
    if (language === 'fr') {
      return new Promise(resolve => {
        finishFrench = () => resolve({ok: true, json: async () => ({
          parameter: [{name: 'display', valueString: 'Français'}]
        })});
      });
    }
    return Promise.resolve({ok: true, json: async () => ({
      parameter: [{name: 'display', valueString: 'Italiano'}]
    })});
  });
  const payload = {concepts: [snomed('195967001')]};
  const french = context.renderClinicalInLanguage({}, payload);
  context.outputLanguage.value = 'it';
  await context.renderClinicalInLanguage({}, payload);
  finishFrench();
  await french;
  assert.deepEqual(rendered.at(-1), ['Italiano']);
  assert.equal(rendered.length, 3);
});

test('language changes rerender the current chart without re-fetching it', () => {
  const start = html.indexOf('    outputLanguage.addEventListener("change"');
  const end = html.indexOf('\n  </script>', start);
  let listener;
  const calls = [];
  const chart = {result: {}, payload: {}};
  const context = vm.createContext({
    outputLanguage: {addEventListener: (event, callback) => { listener = callback; }},
    currentClinicalView: chart,
    translationGeneration: 0,
    renderClinicalInLanguage: (result, payload) => {
      calls.push({result, payload});
      return Promise.resolve();
    },
  });
  vm.runInContext(html.slice(start, end), context);
  listener();
  assert.deepEqual(calls, [{result: chart.result, payload: chart.payload}]);
});

test('real clinical rendering translates a SNOMED condition without changing the FHIR bundle', async () => {
  function element() {
    return {
      children: [], textContent: '', className: '',
      appendChild(child) { this.children.push(child); },
      append(...children) { this.children.push(...children); },
      set innerHTML(value) { this.children = []; },
    };
  }
  const elements = new Map();
  const document = {
    createElement: element,
    getElementById: id => {
      if (!elements.has(id)) elements.set(id, element());
      return elements.get(id);
    },
  };
  const context = vm.createContext({
    document, outputLanguage: {value: 'en'},
    translationCache: new Map(), codesToTranslate: null, translationGeneration: 0,
    translationStatus: {}, AbortController, setTimeout, clearTimeout,
    setStatus() {}, console: {warn() {}},
    fetch: async () => ({ok: true, json: async () => ({
      parameter: [{name: 'display', valueString: 'Asthma'}]
    })}),
  });
  const start = html.indexOf('    function codingDisplay(');
  const end = html.indexOf('    function renderResults(', start);
  vm.runInContext(html.slice(start, end), context);
  const payload = {
    sources: [],
    bundle: {entry: [{resource: {resourceType: 'Condition', code: snomed('195967001')}}]},
  };
  const original = JSON.stringify(payload);
  await context.renderClinicalInLanguage({name: 'Synthetic', goldenId: 'test'}, payload);
  function text(node) {
    return [node.textContent, ...node.children.map(text)].join(' ');
  }
  assert.match(text(elements.get('fetch-clinical')), /Asthma/);
  assert.equal(JSON.stringify(payload), original);
});

test('patient-search inline script compiles', () => {
  const inlineScript = html.match(/<script>\s*([\s\S]*?)<\/script>/)[1];
  assert.doesNotThrow(() => new vm.Script(inlineScript));
});

test('a late patient fetch cannot replace a newer clinical view', async () => {
  const pending = new Map();
  const elements = new Map();
  const context = vm.createContext({
    chartGeneration: 0, translationGeneration: 0, currentClinicalView: null,
    fetchSection: {}, fetchStatus: {}, translationStatus: {},
    window: {keycloakAuthHeaders: () => ({Authorization: 'Bearer synthetic'})},
    document: {getElementById: id => {
      if (!elements.has(id)) elements.set(id, {style: {}});
      return elements.get(id);
    }},
    setStatus() {}, esc: value => String(value),
    renderClinicalInLanguage: async () => {},
    requestJson: url => new Promise(resolve => {
      pending.set(url.includes('/first/') ? 'first' : 'second', resolve);
    }),
  });
  const start = html.indexOf('    async function fetchEverything(');
  const end = html.indexOf('    outputLanguage.addEventListener("change"', start);
  vm.runInContext(html.slice(start, end), context);
  const first = context.fetchEverything({name: 'First', goldenId: 'first'}, ['intern']);
  const second = context.fetchEverything({name: 'Second', goldenId: 'second'}, ['intern']);
  pending.get('second')({sources: [], bundle: {entry: []}});
  await second;
  pending.get('first')({sources: [], bundle: {entry: []}});
  await first;
  assert.equal(context.currentClinicalView.result.name, 'Second');
  assert.match(elements.get('fetch-title').textContent, /Second/);
});
