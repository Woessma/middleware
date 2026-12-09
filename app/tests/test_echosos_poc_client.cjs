const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {resolve} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const html = readFileSync(resolve(__dirname, '../HTML/echosos-poc-notfall-test.html'), 'utf8');

test('manual JSON action is hidden for patient mode and available for EchoSOS input', () => {
  const start = html.indexOf('function updateSubmitState()');
  const end = html.indexOf('function renderProgress()');
  const elements = {
    inputMode: {value: 'patient', disabled: false},
    outputLanguage: {value: 'de', disabled: false},
    submit: {hidden: false, disabled: false},
    sourceUrl: {value: '', files: []},
    sourceFile: {value: '', files: []},
    searchPatients: {disabled: false},
    clear: {disabled: false}
  };
  const context = vm.createContext({
    $: id => elements[id],
    selectedPatient: null,
    requestInProgress: false
  });
  vm.runInContext(html.slice(start, end), context);

  context.updateSubmitState();
  assert.equal(elements.submit.hidden, true);

  elements.inputMode.value = 'echosos';
  elements.sourceUrl.value = 'https://eid.echosos.com/#synthetic';
  context.updateSubmitState();
  assert.equal(elements.submit.hidden, false);
  assert.equal(elements.submit.disabled, false);
});

test('selecting a patient automatically runs the POC request', async () => {
  const start = html.indexOf('async function selectPatientAndLoad(patient)');
  const end = html.indexOf('function renderPatients(patients, truncated)');
  const calls = [];
  const context = vm.createContext({
    requestInProgress: false,
    selectPatient: patient => calls.push(['select', patient.id]),
    runWithProgress: async (message, action) => {
      calls.push(['progress', message]);
      await action();
    },
    readLogobject: async () => calls.push(['read'])
  });
  vm.runInContext(html.slice(start, end), context);

  await context.selectPatientAndLoad({id: 'synthetic-patient'});
  assert.deepEqual(calls, [
    ['select', 'synthetic-patient'],
    ['progress', 'FHIR-Akte und POC-JSON werden abgerufen…'],
    ['read']
  ]);
});

test('a unique MPI match automatically loads its POC JSON once', async () => {
  const start = html.indexOf('async function searchPatients()');
  const end = html.indexOf('function chooseEchoPatient(candidates)');
  const calls = [];
  const context = vm.createContext({
    window: {keycloakAuthHeaders: () => ({Authorization: 'Bearer synthetic'})},
    searchParameters: () => new URLSearchParams('family=Example'),
    patientSearchEndpoint: '/patients',
    AbortController,
    setTimeout,
    clearTimeout,
    URLSearchParams,
    fetch: async url => {
      calls.push(['search', url]);
      return {
        ok: true,
        status: 200,
        text: async () => JSON.stringify({
          patients: [{id: 'synthetic-patient'}],
          truncated: false
        })
      };
    },
    renderPatients: () => {},
    selectedPatient: null,
    $: () => ({hidden: false}),
    updateSubmitState: () => {},
    selectPatient: patient => calls.push(['select', patient.id]),
    setProgressMessage: message => calls.push(['progress', message]),
    readLogobject: async () => calls.push(['read']),
    show: () => {}
  });
  vm.runInContext(html.slice(start, end), context);

  await context.searchPatients();
  assert.deepEqual(calls.map(call => call[0]), ['search', 'select', 'progress', 'read']);
});

test('POC requests send the selected language without changing the request body', async () => {
  const start = html.indexOf('async function requestLogobject(body, contentType, confirmation');
  const end = html.indexOf('async function readLogobject()');
  const calls = [];
  const context = vm.createContext({
    window: {keycloakAuthHeaders: () => ({Authorization: 'Bearer synthetic'})},
    $: () => ({value: 'fr'}),
    endpoint: '/echosos/poc-notfall-logobject',
    encodeURIComponent,
    fetch: async (url, options) => {
      calls.push({url, options});
      return {json: async () => ({})};
    }
  });
  vm.runInContext(html.slice(start, end), context);
  await context.requestLogobject('synthetic input', 'text/plain');
  assert.equal(calls[0].url, '/echosos/poc-notfall-logobject?language=fr');
  assert.equal(calls[0].options.body, 'synthetic input');
});
