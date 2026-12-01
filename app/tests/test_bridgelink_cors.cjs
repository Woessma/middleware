const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {resolve} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const xml = readFileSync(resolve(__dirname, '../../bridgelink/api_route_dispatcher.xml'), 'utf8');
const decode = value => value.replace(/&lt;/g, '<').replace(/&gt;/g, '>')
  .replace(/&apos;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, '&');
const scripts = Array.from(xml.matchAll(/<script>([\s\S]*?)<\/script>/g), m => decode(m[1]));
const auth = scripts.find(script => script.includes('return omniLinkJwtAuthenticate();'));
const response = scripts.find(script => script.includes('function setClientResponse'));
const hapiImportResponse = scripts.find(script =>
  script.includes("channelMap.put('hapiStatusCode', statusText)")
);
assert.ok(auth);
assert.ok(response);
assert.ok(hapiImportResponse);

function hapiResponse(body, status = '200') {
  const values = new Map([['responseTarget', 'hapi']]);
  const headers = new Map();
  const context = vm.createContext({
    channelMap: {
      get: key => values.get(key),
      put: (key, value) => values.set(key, value),
      remove: key => values.delete(key)
    },
    connectorMap: new Map([['responseStatusCode', status]]),
    responseMap: {put: (key, value) => headers.set(key, value)},
    response: {getMessage: () => body},
    logger: {error: () => {}, info: () => {}, warn: () => {}}
  });
  vm.runInContext(`(function(){${hapiImportResponse}})()`, context);
  vm.runInContext(`(function(){${response}})()`, context);
  return {body: context.msg, status: headers.get('responseStatusCode')};
}

function authenticate(method, headers, jwtResult, uri = '/v1/cda/convert') {
  let jwtCalls = 0;
  const context = vm.createContext({
    sourceMap: new Map([
      ['method', method], ['uri', uri],
      ['headers', {getHeader: name => headers[name] || null}]
    ]),
    omniLinkJwtAuthenticate: () => { jwtCalls++; return jwtResult; }
  });
  const result = vm.runInContext(`(function(){${auth}})()`, context);
  return {result, jwtCalls};
}

test('only approved-origin GET/POST preflights bypass JWT', () => {
  for (const method of ['GET', 'POST']) {
    assert.deepEqual(authenticate('OPTIONS', {
      Origin: 'https://middleware.local.omnilink.ch',
      'Access-Control-Request-Method': method
    }, false), {result: true, jwtCalls: 0});
  }
  for (const headers of [
    {}, {Origin: 'https://evil.invalid', 'Access-Control-Request-Method': 'POST'},
    {Origin: 'https://middleware.local.omnilink.ch', 'Access-Control-Request-Method': 'DELETE'}
  ]) {
    assert.deepEqual(authenticate('OPTIONS', headers, true), {result: false, jwtCalls: 0});
  }
});

test('public JWKS GET bypasses JWT, matching routing path normalization', () => {
  for (const uri of [
    '/v1/.well-known/jwks.json',
    '/v1/.well-known/jwks.json?refresh=1',
    '/V1/.WELL-KNOWN/JWKS.JSON'
  ]) {
    assert.deepEqual(authenticate('GET', {}, false, uri),
      {result: true, jwtCalls: 0});
  }
});

test('other paths and methods retain JWT authentication', () => {
  for (const [method, uri] of [
    ['POST', '/v1/.well-known/jwks.json'],
    ['HEAD', '/v1/.well-known/jwks.json'],
    ['DELETE', '/v1/.well-known/jwks.json'],
    ['GET', '/v1/.well-known/jwks.json/'],
    ['GET', '/v1/.well-known/jwks.json/extra'],
    ['GET', '/v1/.well-known/%6awks.json'],
    ['GET', '/v1/cda/convert'],
    ['GET', ''],
    ['POST', '/v1/cda/import']
  ]) {
    for (const jwtResult of [false, true]) {
      assert.deepEqual(authenticate(method, {}, jwtResult, uri),
        {result: jwtResult, jwtCalls: 1});
    }
  }
});

test('protected actual requests retain original JWT authentication', () => {
  for (const method of ['POST', 'GET', 'DELETE']) {
    for (const jwtResult of [false, true]) {
      assert.deepEqual(authenticate(method, {
        Origin: 'https://middleware.local.omnilink.ch',
        'Access-Control-Request-Method': 'POST'
      }, jwtResult), {result: jwtResult, jwtCalls: 1});
    }
  }
});

test('preflight response is empty 204 instead of falling through to HAPI', () => {
  const statuses = new Map();
  const context = vm.createContext({
    channelMap: new Map([['corsPreflight', 'true'], ['responseTarget', 'none']]),
    responseMap: {put: (key, value) => statuses.set(key, value)},
    logger: {error: assert.fail, warn: assert.fail}
  });
  vm.runInContext(response, context);
  assert.equal(context.msg, '');
  assert.equal(statuses.get('responseStatusCode'), '204');
});

test('successful HAPI transaction response is forwarded unchanged', () => {
  const body = JSON.stringify({
    resourceType: 'Bundle',
    type: 'transaction-response',
    entry: [{response: {status: '200 OK'}}]
  });
  assert.deepEqual(hapiResponse(body), {body, status: '200'});
});

test('HTTP 200 HAPI responses with embedded entry errors fail closed without retry claims', () => {
  const responses = [
    {
      resourceType: 'Bundle',
      type: 'batch-response',
      entry: [
        {response: {status: '201 Created'}},
        {response: {
          status: '503 Service Unavailable',
          outcome: {
            resourceType: 'OperationOutcome',
            issue: [{severity: 'error', code: 'exception'}]
          }
        }}
      ]
    },
    {
      resourceType: 'Bundle',
      type: 'transaction-response',
      entry: [{response: {
        status: '200 OK',
        outcome: {
          resourceType: 'OperationOutcome',
          issue: [{severity: 'fatal', code: 'exception'}]
        }
      }}]
    },
    {
      resourceType: 'Bundle',
      type: 'batch-response',
      entry: [{resource: {
        resourceType: 'OperationOutcome',
        issue: [{severity: 'error', code: 'exception'}]
      }, response: {status: '200 OK'}}]
    },
    {resourceType: 'OperationOutcome', issue: [{severity: 'error', code: 'exception'}]}
  ];
  for (const payload of responses) {
    const result = hapiResponse(JSON.stringify(payload));
    assert.equal(result.status, '502');
    assert.equal(JSON.parse(result.body).resourceType, 'OperationOutcome');
    assert.match(JSON.parse(result.body).issue[0].diagnostics, /Do not retry automatically/);
    assert.match(JSON.parse(result.body).issue[0].diagnostics, /commit status is unknown/);
  }
});

test('listener response headers allow only exact workbench origin and expected headers', () => {
  const block = xml.match(/<responseHeaders class="linked-hash-map">([\s\S]*?)<\/responseHeaders>/)[1];
  assert.match(block, /https:\/\/middleware\.local\.omnilink\.ch/);
  assert.match(block, /GET, POST, OPTIONS/);
  assert.match(block, /Authorization, Content-Type, Accept/);
  assert.doesNotMatch(block, /\*|Access-Control-Allow-Credentials/);
});
