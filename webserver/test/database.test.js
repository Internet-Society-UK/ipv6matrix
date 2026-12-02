'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');
const createQueryRenderer = require('../database');

function response() {
  return { code: 200, status(code) { this.code = code; return this; } };
}

test('connection failure returns 503 without exposing database details', () => {
  const error = new Error('secret credentials and internal hostname');
  const pool = { getConnection(callback) { callback(error); } };
  const res = response();
  let logged;
  const renderQuery = createQueryRenderer(pool, (req, result, rows) => {
    assert.equal(result.code, 503);
    assert.deepEqual(rows, [{ error: 'Database temporarily unavailable' }]);
  }, { error(message, detail) { logged = detail; } });
  renderQuery({}, res, 'SELECT 1', []);
  assert.equal(logged, error);
});

test('query failure releases the connection and returns a generic 500', () => {
  let released = 0;
  const connection = {
    query(sql, values, callback) { callback(new Error('internal SQL and schema')); },
    release() { released++; },
  };
  const res = response();
  const renderQuery = createQueryRenderer({ getConnection(callback) { callback(null, connection); } },
    (req, result, rows) => {
      assert.equal(released, 1);
      assert.equal(result.code, 500);
      assert.deepEqual(rows, [{ error: 'Unable to retrieve data' }]);
    }, { error() {} });
  renderQuery({}, res, 'SELECT ?', ['fixture']);
  assert.equal(released, 1);
});

test('successful asynchronous query retains its connection until completion', async () => {
  let released = 0;
  let finish;
  const connection = {
    query(sql, values, callback) {
      assert.equal(sql, 'SELECT ?');
      assert.deepEqual(values, ['fixture']);
      finish = callback;
    },
    release() { released++; },
  };
  const nest = ['date'];
  let rendered;
  const renderQuery = createQueryRenderer({ getConnection(callback) { callback(null, connection); } },
    (req, res, rows, columns) => { rendered = rows; assert.equal(columns, nest); });
  renderQuery({}, response(), 'SELECT ?', ['fixture'], nest);
  assert.equal(released, 0);
  finish(null, [{ date: '2026-12-02' }]);
  assert.equal(released, 1);
  assert.deepEqual(rendered, [{ date: '2026-12-02' }]);
});

test('a later request succeeds after a database connection outage', () => {
  let attempts = 0;
  const connection = { query(sql, values, callback) { callback(null, [{ value: 1 }]); }, release() {} };
  const pool = { getConnection(callback) { callback(attempts++ === 0 ? new Error('offline') : null, connection); } };
  const statuses = [];
  const renderQuery = createQueryRenderer(pool, (req, res) => statuses.push(res.code), { error() {} });
  renderQuery({}, response(), 'SELECT 1', []);
  renderQuery({}, response(), 'SELECT 1', []);
  assert.deepEqual(statuses, [503, 200]);
});
