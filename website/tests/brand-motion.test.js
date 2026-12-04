const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// Same loading pattern as terminal-buffer.test.js: the stubs keep the DOM
// bootstrap inert (the document is still "loading" and never fires events).
function loadBrandScript() {
  const source = fs.readFileSync(path.join(__dirname, '..', 'js', 'brand.js'), 'utf8');
  const context = {
    document: {
      readyState: 'loading',
      addEventListener() {},
      getElementById() { return null; },
      querySelector() { return null; },
      querySelectorAll() { return []; },
    },
    module: { exports: {} },
    setTimeout() {},
    clearTimeout() {},
  };

  vm.runInNewContext(source, context);
  return context.module.exports;
}

test('scramble keeps spaces and newlines', () => {
  const { scrambleFrame } = loadBrandScript();
  const out = scrambleFrame('a b\nc', 0, () => 0.5);

  assert.equal(out.length, 5);
  assert.equal(out[1], ' ');
  assert.equal(out[3], '\n');
});

test('scramble settles at progress 1', () => {
  const { scrambleFrame } = loadBrandScript();
  const target = '  .:-=\n+*#%@ x';

  assert.equal(scrambleFrame(target, 1, () => 0.99), target);
  assert.equal(scrambleFrame(target, 1.5, () => 0), target);
});

test('scramble settles left to right', () => {
  const { DENSITY, scrambleFrame } = loadBrandScript();
  const target = 'abcdefghij';
  const out = scrambleFrame(target, 0.5, () => 0.5);

  assert.equal(out.length, target.length);
  assert.equal(out.slice(0, 5), target.slice(0, 5));
  for (const ch of out.slice(5)) {
    assert.ok(DENSITY.includes(ch) && ch !== ' ', `${JSON.stringify(ch)} is a non-space density glyph`);
  }
});

test('timeline sums to about 2.5s', () => {
  const { introTimeline } = loadBrandScript();
  const t = introTimeline(false);
  const sum = t.scrambleMs + t.crossfadeMs + t.titleMs + t.typeMs;

  assert.ok(sum >= 2300 && sum <= 2700, `sum is ${sum}`);
  for (const key of ['crossfadeMs', 'titleMs', 'typeMs']) {
    assert.ok(t.scrambleMs > t[key], `scrambleMs is longer than ${key}`);
  }
});

test('reduced motion has no timeline', () => {
  const { introTimeline } = loadBrandScript();
  const t = introTimeline(true);

  assert.equal(t.scrambleMs, 0);
  assert.equal(t.crossfadeMs, 0);
  assert.equal(t.titleMs, 0);
  assert.equal(t.typeMs, 0);
});
