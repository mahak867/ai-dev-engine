'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { safeRelative, eventLine, askMessages, jobReport, isFinished, MAX_CONTEXT } = require('../lib/util');

test('only relative paths inside the chosen folder are written', () => {
  assert.equal(safeRelative('backend/app.py'), 'backend/app.py');
  assert.equal(safeRelative('backend\\app.py'), 'backend/app.py');
  assert.equal(safeRelative('./a/./b.txt'), 'a/b.txt');
  for (const bad of ['../x', 'a/../../x', '/etc/passwd', 'C:/Windows/x', 'c:x', '.git/config', '', 'a\0b', 42]) {
    assert.equal(safeRelative(bad), null, String(bad));
  }
});

test('progress lines name the agent and the model', () => {
  assert.equal(eventLine({ agent: 'Coder', status: 'running', msg: 'Writing  code', model: 'groq/qwen3.8-27b' }),
    'Coder (qwen3.8-27b): Writing code');
  assert.equal(eventLine({ agent: 'Coder', status: 'dialogue', msg: 'x' }), '');
  assert.equal(eventLine(null), '');
});

test('ask includes the code, cut to fit', () => {
  const [m] = askMessages(' Why? ', { code: 'x'.repeat(MAX_CONTEXT + 50), fileName: 'a.py', language: 'python' });
  assert.match(m.content, /^Why\?\n\nFrom a\.py:\n```python\n/);
  assert.match(m.content, /\(cut\)\n```$/);
  assert.equal(askMessages('hi')[0].content, 'hi');
});

test('job report lists the plan, new files and the reviewer', () => {
  const md = jobReport({ instruction: 'add mul', summary: 'Adds mul', steps: ['add mul'], files: ['calc.py', 't.py'],
    created: ['t.py'], review: ['Looks fine'], held: ['.env'], models: { Coder: 'groq/qwen3.8-27b' } });
  assert.match(md, /# APEX: add mul/);
  assert.match(md, /`t\.py` \(new\)/);
  assert.match(md, /## Reviewer\n- Looks fine/);
  assert.match(md, /hold a secret: \.env/);
});

test('finished states', () => {
  assert.ok(isFinished('done') && isFinished('error') && isFinished('rejected'));
  assert.ok(!isFinished('running') && !isFinished('starting'));
});
