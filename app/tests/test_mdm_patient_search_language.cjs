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

const loinc = code => ({
  text: 'Original LOINC',
  coding: [{system: 'http://loinc.org', code}],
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

test('translates LOINC and SNOMED separately and caches repeated LOINC codes', async () => {
  const calls = [];
  const {context, rendered} = clinicalView(async (url, options) => {
    const body = JSON.parse(options.body);
    calls.push(body);
    const coding = body.parameter[0].valueCoding;
    return {ok: true, json: async () => ({
      parameter: [{name: 'display', valueString: coding.system === 'http://loinc.org'
        ? 'Pression artérielle' : 'Asthme'}]
    })};
  });
  const payload = {concepts: [loinc('8480-6'), loinc('8480-6'), snomed('195967001')]};
  const original = JSON.stringify(payload);
  await context.renderClinicalInLanguage({}, payload);
  assert.deepEqual(rendered.at(-1), ['Pression artérielle', 'Pression artérielle', 'Asthme']);
  assert.equal(JSON.stringify(payload), original);
  assert.equal(calls.length, 2);
  const loincRequest = calls.find(call => call.parameter[0].valueCoding.system === 'http://loinc.org');
  assert.deepEqual(loincRequest.parameter[0].valueCoding, {system: 'http://loinc.org', code: '8480-6'});
  assert.equal(loincRequest.parameter[1].valueCode, 'fr');
});

test('rejects a LOINC server fallback in a different language', async () => {
  const {context, statuses, rendered} = clinicalView(async () => ({ok: true, json: async () => ({
    parameter: [
      {name: 'display', valueString: 'Systolic blood pressure'},
      {name: 'warning', valueString: "There is no display in the language 'fr'; display is in the default language 'en-US'"},
      {name: 'designation', part: [
        {name: 'language', valueCode: 'en-US'}, {name: 'value', valueString: 'Systolic blood pressure'}
      ]},
    ],
  })}));
  await context.renderClinicalInLanguage({}, {concepts: [loinc('8480-6')]});
  assert.deepEqual(rendered.at(-1), ['Original LOINC']);
  assert.equal(statuses.at(-1).error, true);
});

test('uses a matching regional LOINC designation when the server reports a fallback', async () => {
  const {context, rendered} = clinicalView(async () => ({ok: true, json: async () => ({
    parameter: [
      {name: 'display', valueString: 'Systolischer Blutdruck'},
      {name: 'warning', valueString: "There is no display in the language 'de'; display is in the default language 'de-DE'"},
      {name: 'designation', part: [
        {name: 'language', valueCode: 'de-DE'}, {name: 'value', valueString: 'Systolischer Blutdruck'}
      ]},
    ],
  })}));
  context.outputLanguage.value = 'de';
  await context.renderClinicalInLanguage({}, {concepts: [loinc('8480-6')]});
  assert.deepEqual(rendered.at(-1), ['Systolischer Blutdruck']);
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

test('CVX-derived and source SNOMED vaccine displays remain separate and keep the bundle unchanged', async () => {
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
  const requests = [];
  const context = vm.createContext({
    document, outputLanguage: {value: 'en'},
    translationCache: new Map(), codesToTranslate: null, translationGeneration: 0,
    translationStatus: {}, AbortController, setTimeout, clearTimeout,
    setStatus() {}, console: {warn() {}},
    fetch: async (url, options) => {
      requests.push(JSON.parse(options.body));
      return {ok: true, json: async () => ({
        parameter: [{name: 'display', valueString: 'Influenza vaccine'}]
      })};
    },
  });
  vm.runInContext(html.slice(html.indexOf('    function codingDisplay('),
    html.indexOf('    function renderResults(')), context);
  const tag = source => ({tag: [{system: 'https://example.test/mdm-source', display: source}]});
  const payload = {
    sources: [],
    vaccineDisplayMappings: [{entryIndex: 0, cvxCodes: ['141'], snomedCode: '346524008'}],
    bundle: {entry: [
      {resource: {resourceType: 'Immunization', meta: tag('Epic'), occurrenceDateTime: '2020-01-01',
        lotNumber: 'test-lot', vaccineCode: {text: 'Epic original', coding: [
          {system: 'http://hl7.org/fhir/sid/cvx', code: '141'},
        ]}}},
      {resource: {resourceType: 'Immunization', meta: tag('VACD'), occurrenceDateTime: '2020-01-01',
        lotNumber: 'test-lot', vaccineCode: snomed('346524008')}},
    ]},
  };
  const original = JSON.stringify(payload.bundle);
  await context.renderClinicalInLanguage({name: 'Synthetic', goldenId: 'test'}, payload);
  const section = elements.get('fetch-clinical').children.find(
    child => child.children[0]?.textContent === 'Impfungen'
  );
  const rows = section.children[1].children[0].children[1].children;
  assert.equal(rows.length, 2);
  assert.equal(rows[0].children[1].textContent, 'Influenza vaccine');
  assert.equal(rows[1].children[1].textContent, 'Influenza vaccine');
  assert.equal(rows[0].children[5].textContent, 'Epic');
  assert.equal(rows[1].children[5].textContent, 'VACD');
  assert.match(rows[0].children[6].textContent, /CVX 141 → SNOMED 346524008/);
  assert.equal(rows[1].children[6].textContent, '');
  assert.equal(requests.length, 1);
  assert.equal(JSON.stringify(payload.bundle), original);
});

test('known allergy reactions are translated once while distinct details and the bundle are preserved', async () => {
  function element() {
    return {
      children: [], textContent: '', className: '',
      appendChild(child) { this.children.push(child); },
      append(...children) { this.children.push(...children); },
      set innerHTML(value) { this.children = []; },
    };
  }
  const elements = new Map();
  const context = vm.createContext({
    document: {
      createElement: element,
      getElementById: id => {
        if (!elements.has(id)) elements.set(id, element());
        return elements.get(id);
      },
    },
    outputLanguage: {value: 'de'},
    translationCache: new Map(), codesToTranslate: null, translationGeneration: 0,
    translationStatus: {}, AbortController, setTimeout, clearTimeout,
    setStatus() {}, console: {warn() {}},
    fetch: async () => { throw new Error('No coded terminology lookup expected'); },
  });
  vm.runInContext(html.slice(html.indexOf('    function codingDisplay('),
    html.indexOf('    function renderResults(')), context);
  const payload = {
    sources: [],
    allergyDisplayTranslations: {
      hives: {de: 'Nesselsucht', en: 'Hives', fr: 'Urticaire', it: 'Orticaria'},
      iodine: {de: 'Jod', en: 'Iodine', fr: 'Iode', it: 'Iodio'},
    },
    bundle: {entry: [
      {resource: {resourceType: 'AllergyIntolerance', code: {text: 'Iodine'}, reaction: [{
        manifestation: [{text: 'Hives', coding: [
          {system: 'http://snomed.info/sct', code: 'Hives', display: 'Hives'},
        ]}],
        description: 'hives',
      }]}},
      {resource: {resourceType: 'AllergyIntolerance', code: {text: 'Other'}, reaction: [{
        manifestation: [{text: 'Unknown reaction'}],
        description: 'Additional clinical detail',
      }]}},
    ]},
  };
  const original = JSON.stringify(payload.bundle);
  for (const [language, expected] of Object.entries({
    de: 'Nesselsucht', en: 'Hives', fr: 'Urticaire', it: 'Orticaria',
  })) {
    context.outputLanguage.value = language;
    await context.renderClinicalInLanguage({name: 'Synthetic', goldenId: 'test'}, payload);
    const section = elements.get('fetch-clinical').children.find(
      child => child.children[0]?.textContent === 'Allergien und Unverträglichkeiten'
    );
    const rows = section.children[1].children[0].children[1].children;
    assert.equal(rows[0].children[1].textContent, expected);
    assert.equal(rows[1].children[1].textContent, 'Unknown reaction · Additional clinical detail');
  }
  assert.equal(JSON.stringify(payload.bundle), original);
});

test('per-source vaccine mapping indexes follow the aggregated bundle', async () => {
  const elements = new Map();
  const captured = [];
  const context = vm.createContext({
    chartGeneration: 0, translationGeneration: 0, currentClinicalView: null,
    fetchSection: {}, fetchStatus: {}, translationStatus: {},
    window: {keycloakAuthHeaders: () => ({Authorization: 'Bearer synthetic'})},
    document: {getElementById: id => {
      if (!elements.has(id)) elements.set(id, {style: {}});
      return elements.get(id);
    }},
    setStatus() {}, esc: value => String(value),
    renderClinicalInLanguage: async (result, payload) => captured.push(payload),
    requestJson: async url => url.includes('sources=first') ? {
      sources: [], bundle: {entry: [{resource: {resourceType: 'Patient'}}]},
    } : {
      sources: [], bundle: {entry: [{resource: {resourceType: 'Immunization'}}]},
      vaccineDisplayMappings: [{entryIndex: 0, cvxCodes: ['141'], snomedCode: '346524008'}],
    },
  });
  const start = html.indexOf('    async function fetchEverything(');
  const end = html.indexOf('    outputLanguage.addEventListener("change"', start);
  vm.runInContext(html.slice(start, end), context);
  await context.fetchEverything({name: 'Synthetic', goldenId: 'test'}, ['first', 'second']);
  assert.equal(captured[0].vaccineDisplayMappings[0].entryIndex, 1);
  assert.equal(captured[0].bundle.entry[1].resource.resourceType, 'Immunization');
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
