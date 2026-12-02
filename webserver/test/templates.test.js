'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const pug = require('pug');

test('client debug flag does not collide with the Pug compiler debug option', () => {
  const template = path.join(__dirname, '../views/about.pug');
  const locals = { title: 'IPv6Matrix', label: 'About', navLinks: [] };
  const development = pug.renderFile(template, { ...locals, clientDebug: true });
  const production = pug.renderFile(template, { ...locals, clientDebug: false });
  assert.ok(development.includes('window.DEBUG = true'));
  assert.ok(!production.includes('window.DEBUG'));
});
