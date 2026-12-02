'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const { buildSummary } = require('../queries');

test('every summary uses the expected table and a stable date order', () => {
  const tables = { hosts: 'HostData', domains: 'DomainPenetration', reach: 'Reachability', dualstack: 'HostData', ping: 'HostData', path: 'HostData', country: 'HostData' };
  for (const [summary, table] of Object.entries(tables)) {
    const query = buildSummary(summary);
    assert.ok(query.text.includes(`FROM \`${table}\``));
    assert.ok(query.text.endsWith('ORDER BY `date`'));
    assert.deepEqual(query.values, []);
  }
});

test('country, list filters, and minimum sample are bound separately', () => {
  const query = buildSummary('hosts', { group: 'country', country: "GB' OR 1=1 --" },
    { types: 'WWW,MX', tlds: 'com,uk', 'min-sample': '100' });
  assert.deepEqual(query.values, ["GB' OR 1=1 --", 'WWW', 'MX', 'com', 'uk', 100]);
  assert.ok(!query.text.includes('OR 1=1'));
  assert.ok(query.text.includes('GROUP BY `date`, `country` HAVING `hosts` >= ?'));
});

test('rejects request-controlled identifiers and nonexistent group columns', () => {
  for (const [name, group] of [['hosts', 'country; DROP TABLE Domains'], ['domains', 'type'], ['reach', 'type']]) {
    assert.throws(() => buildSummary(name, { group }), { status: 400 });
  }
  assert.throws(() => buildSummary('__proto__'), { status: 400 });
});

test('rejects malformed filters rather than throwing or querying the database', () => {
  for (const filters of [{ types: ['WWW'] }, { tlds: { value: 'com' } }, { tlds: 'com,' }, { tlds: Array(102).fill('com').join(',') }]) {
    assert.throws(() => buildSummary('hosts', {}, filters), { status: 400 });
  }
  assert.throws(() => buildSummary('reach', {}, { types: 'WWW' }), { status: 400 });
});

test('minimum sample rejects negative, nonfinite, unsafe, and structured values', () => {
  for (const value of ['-1', 'NaN', 'Infinity', '1.5', '', '9007199254740992', ['10']]) {
    assert.throws(() => buildSummary('hosts', {}, { 'min-sample': value }), { status: 400 });
  }
  assert.deepEqual(buildSummary('hosts', {}, { 'min-sample': '0' }).values, [0]);
});

test('ping and path minimum samples refer to measured host counts', () => {
  assert.ok(buildSummary('ping').text.includes('SUM(`pinghosts`) AS `hosts`'));
  assert.ok(buildSummary('path').text.includes('SUM(`pathhosts`) AS `hosts`'));
});
