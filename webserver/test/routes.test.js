'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const vm = require('node:vm');
const test = require('node:test');

// Load the real route module with only the external database boundary replaced.
function routes(rows = []) {
  const calls = [];
  const connection = {
    query(text, values, callback) { calls.push({ text, values }); callback(null, rows); },
    release() {},
  };
  const filename = path.join(__dirname, '../routes/data.js');
  const realRequire = createRequire(filename);
  const module = { exports: {} };
  vm.runInNewContext(fs.readFileSync(filename, 'utf8'), {
    module, console,
    require(name) {
      if (name === 'mysql') return { createPool: () => ({ getConnection: callback => callback(null, connection) }) };
      if (name === '../config/dbConfig.json') return {};
      return realRequire(name);
    },
  }, { filename });
  let map;
  module.exports({ map(value) { map = value['/:format(data|json|xml|html|csv)']; } });
  return { map, calls };
}

function response() {
  return { code: 200, status(code) { this.code = code; return this; }, json(value) { this.body = JSON.parse(JSON.stringify(value)); } };
}

test('all summary routes preserve nested JSON responses', () => {
  const { map, calls } = routes([{ date: '2026-12-02', hosts: 5 }]);
  for (const endpoint of ['hosts', 'domains', 'reach', 'dualstack', 'ping', 'path']) {
    const res = response();
    map['/' + endpoint]['/?'].get({ params: { format: 'json' }, query: {} }, res);
    assert.equal(res.code, 200);
    assert.deepEqual(res.body, { '2026-12-02': { hosts: 5 } });
  }
  assert.equal(calls.length, 6);
});

test('country route groups by country and binds its filter', () => {
  const { map, calls } = routes([{ date: '2026-12-02', country: 'GB', hosts: 5 }]);
  const res = response();
  map['/country-:country']['/?'].get({ params: { format: 'json', country: 'GB' }, query: {} }, res);
  assert.deepEqual(res.body, { '2026-12-02': { GB: { hosts: 5 } } });
  assert.deepEqual(Array.from(calls[0].values), ['GB']);
});

test('invalid summary filters return 400 before acquiring a database connection', () => {
  const { map, calls } = routes();
  const res = response();
  map['/hosts']['/?'].get({ params: { format: 'json' }, query: { 'min-sample': 'NaN' } }, res);
  assert.equal(res.code, 400);
  assert.equal(calls.length, 0);
  assert.deepEqual(res.body, [{ error: 'min-sample must be a non-negative integer' }]);
});

test('domain lookup binds its literal value without double escaping', () => {
  const { map, calls } = routes([{ date: '2026-12-02', domain: 'fixture.com', country: 'GB' }]);
  const res = response();
  const domain = "fixture' OR 1=1 --";
  map['/domain-:domain']['/?'].get({ params: { format: 'json', domain }, query: {} }, res);
  assert.equal(calls[0].text, 'SELECT * FROM Domains WHERE domain = ? ORDER BY date');
  assert.deepEqual(Array.from(calls[0].values), [domain]);
});

test('domain search retains its prefix limit and flat list response', () => {
  const { map, calls } = routes([{ domain: 'fixture.com' }]);
  const res = response();
  map['/domain']['/search-:search']['/?'].get({ params: { format: 'json', search: 'fixture' }, query: {} }, res);
  assert.ok(calls[0].text.endsWith('LIMIT 20'));
  assert.deepEqual(Array.from(calls[0].values), ['fixture%']);
  assert.deepEqual(res.body, ['fixture.com']);
});
