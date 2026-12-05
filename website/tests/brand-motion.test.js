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

// Walks style.css by brace counting and returns every style rule with the
// at-rule preludes (e.g. `@media ...`) it sits inside.
function cssRules(source) {
  const css = source.replace(/\/\*[\s\S]*?\*\//g, '');
  const rules = [];
  const stack = [];
  let preludeStart = 0;
  for (let i = 0; i < css.length; i++) {
    const ch = css[i];
    if (ch === '{') {
      stack.push({ prelude: css.slice(preludeStart, i).trim(), bodyStart: i + 1 });
      preludeStart = i + 1;
    } else if (ch === '}') {
      const block = stack.pop();
      assert.ok(block, `unbalanced "}" at offset ${i}`);
      if (!block.prelude.startsWith('@')) {
        rules.push({
          selector: block.prelude,
          body: css.slice(block.bodyStart, i),
          parents: stack.map((b) => b.prelude),
        });
      }
      preludeStart = i + 1;
    } else if (ch === ';' && (!stack.length || stack[stack.length - 1].prelude.startsWith('@'))) {
      preludeStart = i + 1; // end of an at-statement such as @import
    }
  }
  assert.equal(stack.length, 0, 'unbalanced "{" in style.css');
  return rules;
}

test('every .js hidden start state waits for no-preference motion', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', 'css', 'style.css'), 'utf8');
  const MOTION = '@media screen and (prefers-reduced-motion: no-preference)';
  const HIDDEN = [
    /(^|;)\s*opacity:\s*0\s*(;|$)/,
    /clip-path:\s*inset\(\s*0\s+100%/,
    /visibility:\s*hidden/,
  ];
  const hidden = cssRules(css).filter((r) =>
    r.selector.split(',').some((s) => s.trim().startsWith('.js')) &&
    HIDDEN.some((re) => re.test(r.body.trim())));

  assert.ok(hidden.length >= 4, `found only ${hidden.length} .js start states`);
  for (const rule of hidden) {
    assert.ok(rule.parents.includes(MOTION),
      `"${rule.selector}" hides content outside ${MOTION}`);
  }
});

test('the demo Workbench moves only with no-preference motion', () => {
  const css = fs.readFileSync(path.join(__dirname, '..', 'css', 'style.css'), 'utf8');
  const MOTION = '@media screen and (prefers-reduced-motion: no-preference)';
  const moving = cssRules(css).filter((r) =>
    r.selector.includes('.mwb') &&
    /(^|;)\s*(opacity:\s*0|animation|transition)\b/.test(r.body.trim()));

  assert.ok(moving.length >= 3, `found only ${moving.length} moving .mwb rules`);
  for (const rule of moving) {
    assert.ok(rule.selector.split(',').every((s) => s.trim().startsWith('.js')),
      `"${rule.selector}" moves without JS`);
    assert.ok(rule.parents.includes(MOTION),
      `"${rule.selector}" moves outside ${MOTION}`);
  }
});
