const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// Same loading pattern as terminal-buffer.test.js. `timers` collects every
// setTimeout so a test can step the terminal runner by hand.
function loadMainScript() {
  const source = fs.readFileSync(path.join(__dirname, '..', 'js', 'main.js'), 'utf8');
  const timers = [];
  const context = {
    document: {
      addEventListener() {},
      getElementById() { return null; },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      createElement: createFakeElement,
    },
    module: { exports: {} },
    navigator: { clipboard: { writeText() { return Promise.resolve(); } } },
    setTimeout(fn) { timers.push(fn); return timers.length; },
  };

  vm.runInNewContext(source, context);
  return Object.assign({ timers }, context.module.exports);
}

// Just enough of an element for the terminal runner: children, class names,
// text, and the three queries it makes.
function createFakeElement() {
  const el = {
    className: '',
    children: [],
    parent: null,
    scrollTop: 0,
    scrollHeight: 0,
    _text: '',
    get textContent() {
      return this._text + this.children.map((c) => c.textContent).join('');
    },
    set textContent(value) { this._text = value; this.children = []; },
    set innerHTML(value) { this._text = value; this.children = []; },
    appendChild(child) { child.parent = this; this.children.push(child); return child; },
    remove() {
      if (this.parent) this.parent.children = this.parent.children.filter((c) => c !== this);
    },
    all() { return this.children.flatMap((c) => [c].concat(c.all())); },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
    querySelectorAll(sel) {
      const cls = sel.replace(/^\./, '');
      return this.all().filter((c) => c.className.split(' ').includes(cls));
    },
  };
  return el;
}

// The script up to and including the first line whose text contains
// `marker`. Found by text, so adding a line to the script moves nothing here.
function upTo(lines, marker) {
  const at = lines.findIndex((line) => line.text.includes(marker));
  assert.ok(at >= 0, `the terminal script has a line with ${JSON.stringify(marker)}`);
  return lines.slice(0, at + 1).map((line) => line.text);
}

test('before the command the Workbench is idle and empty', () => {
  const { workbenchState } = loadMainScript();
  const s = workbenchState([]);

  assert.equal(s.status, 'idle');
  assert.equal(s.deps, 'waiting');
  assert.equal(s.build, 'waiting');
  assert.equal(s.tests, 'waiting');
  assert.equal(s.passed, 0);
  assert.equal(s.total, 0);
});

test('the typed command starts the run', () => {
  const { workbenchState, TERMINAL_LINES } = loadMainScript();
  const s = workbenchState(upTo(TERMINAL_LINES, '$ uv run sag project'));

  assert.equal(s.status, 'running');
  assert.equal(s.deps, 'running');
  assert.equal(s.build, 'waiting');
});

test('dependencies are done only at "dependencies resolved"', () => {
  const { workbenchState, TERMINAL_LINES } = loadMainScript();

  // The line just before mentions dependencies too; it must not count.
  assert.equal(workbenchState(upTo(TERMINAL_LINES, 'resolving transitive dependencies')).deps, 'running');

  const s = workbenchState(upTo(TERMINAL_LINES, 'dependencies resolved'));
  assert.equal(s.status, 'running');
  assert.equal(s.deps, 'done');
  assert.equal(s.build, 'running');
});

test('BUILD SUCCESS turns the build green', () => {
  const { workbenchState, TERMINAL_LINES } = loadMainScript();
  const s = workbenchState(upTo(TERMINAL_LINES, 'BUILD SUCCESS'));

  assert.equal(s.build, 'success');
  assert.equal(s.tests, 'running');
  assert.equal(s.status, 'running');
});

test('the tests line fills the bar to 847 of 847', () => {
  const { workbenchState, TERMINAL_LINES } = loadMainScript();
  const s = workbenchState(upTo(TERMINAL_LINES, 'tests: 847 passed'));

  assert.equal(s.tests, 'passed');
  assert.equal(s.passed, 847);
  assert.equal(s.total, 847);
  assert.equal(s.status, 'running');
});

test('"Setup completed" ends the run in success', () => {
  const { workbenchState, TERMINAL_LINES } = loadMainScript();
  const s = workbenchState(upTo(TERMINAL_LINES, 'Setup completed'));

  assert.equal(s.status, 'success');
  assert.equal(s.deps, 'done');
  assert.equal(s.build, 'success');
  assert.equal(s.tests, 'passed');
  assert.equal(s.passed, 847);
});

test('the mapping keys off line text, not positions', () => {
  const { workbenchState, TERMINAL_LINES } = loadMainScript();
  const texts = TERMINAL_LINES.map((line) => line.text);
  // Extra lines (one with words close to a marker) and a different count.
  const edited = ['# a new first line', ''].concat(texts.map((text) =>
    text.includes('tests: 847 passed') ? '  tests: 12 passed, 1 failed' : text));
  edited.splice(edited.findIndex((t) => t.includes('BUILD SUCCESS')), 0,
    '  waiting for BUILD output', '  no dependencies resolved yet?');

  assert.equal(workbenchState(edited.slice(0, 2)).status, 'idle');
  const done = workbenchState(edited);
  assert.equal(done.status, 'success');
  assert.equal(done.build, 'success');
  assert.equal(done.passed, 12);
  assert.equal(done.total, 13);
});

test('the finished markup is the final state of the script', () => {
  const { workbenchState, TERMINAL_LINES } = loadMainScript();
  const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
  const s = workbenchState(TERMINAL_LINES.map((line) => line.text));
  const panel = html.match(/<div class="mwb"[^>]*>/);

  assert.ok(panel, 'index.html has the mini Workbench panel');
  assert.match(panel[0], /aria-label="[^"]+"/);
  assert.match(panel[0], new RegExp(`data-status="${s.status}"`));
  assert.match(panel[0], new RegExp(`data-deps="${s.deps}"`));
  assert.match(panel[0], new RegExp(`data-build="${s.build}"`));
  assert.match(panel[0], new RegExp(`data-tests="${s.tests}"`));
  assert.match(html, new RegExp(`data-mwb="count">${s.passed}/${s.total}<`));
  assert.match(html, /class="mwb-strip" aria-hidden="true"/);
});

test('the runner reports every step as it is shown, and resets on restart', () => {
  const { runTerminal, TERMINAL_LINES, timers } = loadMainScript();
  const pre = createFakeElement();
  const calls = [];
  runTerminal(pre, {
    onReset() { calls.push('reset'); },
    onStep(index, entry) {
      // Called in the same tick that put the line on screen.
      const rows = pre.querySelectorAll('terminal-row');
      const last = rows[rows.length - 1];
      calls.push(index);
      assert.equal(entry, TERMINAL_LINES[index]);
      assert.equal(last.textContent, entry.type === 'pause' ? '' : entry.text);
    },
  });

  let guard = 0;
  while (calls.filter((c) => c === 'reset').length < 2 || calls[calls.length - 1] === 'reset') {
    assert.ok(timers.length, 'the runner keeps scheduling');
    timers.shift()();
    assert.ok(++guard < 10000, 'the loop restarts');
  }

  const indices = TERMINAL_LINES.map((_, i) => i);
  assert.deepEqual(calls, ['reset'].concat(indices, ['reset', 0]));
});

test('the crater strip shifts density but keeps spaces and length', () => {
  const { shiftDensity } = loadMainScript();
  const row = '+*#% .:-=@';
  const out = shiftDensity(row, 1);

  assert.equal(out.length, row.length);
  assert.equal(out[4], ' ');
  assert.notEqual(out, row);
  assert.equal(shiftDensity(row, 3), shiftDensity(row, 0));
});
