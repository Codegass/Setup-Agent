/**
 * SAG Website — Main JavaScript
 */

// Architecture tab switching
function showTab(event, name) {
  document.querySelectorAll('.arch-panel').forEach(function(p) {
    p.classList.remove('active');
  });
  document.querySelectorAll('.arch-tab').forEach(function(t) {
    t.classList.remove('active');
  });
  document.getElementById('p-' + name).classList.add('active');
  if (event && event.currentTarget) {
    event.currentTarget.classList.add('active');
  } else {
    var btn = document.querySelector('.arch-tab[data-tab="' + name + '"]');
    if (btn) btn.classList.add('active');
  }
}

// Copy-to-clipboard for command blocks and bibtex
document.addEventListener('DOMContentLoaded', function() {
  document.querySelectorAll('.cp').forEach(function(btn) {
    btn.addEventListener('click', function() {
      // In the install layout the button is a sibling of .cmd under
      // .install-step, so closest('.cmd') would not find it — fall back to
      // looking for a .cmd inside the surrounding .install-step wrapper.
      var step = btn.closest('.install-step');
      var container = btn.closest('.cmd')
        || btn.closest('.bibtex')
        || (step && step.querySelector('.cmd'));
      if (!container) return;

      var text;
      if (container.classList.contains('cmd')) {
        var span = container.querySelector('span');
        text = span ? span.textContent.trim() : '';
      } else {
        var clone = container.cloneNode(true);
        var btnClone = clone.querySelector('.cp');
        if (btnClone) btnClone.remove();
        text = clone.textContent.trim();
      }

      navigator.clipboard.writeText(text).then(function() {
        btn.textContent = 'COPIED';
        setTimeout(function() { btn.textContent = 'COPY'; }, 2000);
      });
    });
  });

  // Terminal typing animation
  initTerminalAnimation();
});


// ── Terminal typing animation ──────────────────────────────────────
//
// delay = pause BEFORE this line renders (simulates work happening)
// type:  "cmd"    → typed char-by-char   "output" → instant line   "pause" → blank line

var TERMINAL_LINES = [
  // User types the command
  { text: '$ uv run sag project https://github.com/apache/commons-cli.git', cls: 'p', type: 'cmd', delay: 500 },

  // Phase 1 — clone + analyze (~3s of "work")
  { text: '───────────────────────────────────────────',              cls: 'd', type: 'output', delay: 400 },
  { text: 'Phase 1: Project Preparing',                              cls: 'd', type: 'output', delay: 200 },
  { text: '  cloning repository...',                                 cls: '',  type: 'output', delay: 300 },
  { text: '  analyzing project structure',                           cls: '',  type: 'output', delay: 1800 },
  { text: '  detected: Java/Maven (JDK 11+)',                        cls: '',  type: 'output', delay: 800 },
  { text: '',                                                        cls: '',  type: 'pause',  delay: 300 },

  // Phase 2 — dependency resolution (~4s, resolver takes time)
  { text: 'Phase 2: Dependency Resolving',                           cls: 'd', type: 'output', delay: 200 },
  { text: '  java version mismatch → upgrading to JDK 11',          cls: '',  type: 'output', delay: 1200 },
  { text: '  resolving transitive dependencies',                     cls: '',  type: 'output', delay: 2400 },
  { text: '  ✓ dependencies resolved',                               cls: 'g', type: 'output', delay: 400 },
  { text: '',                                                        cls: '',  type: 'pause',  delay: 300 },

  // Phase 3 — build + test (longest, ~6s)
  { text: 'Phase 3: Executing & Reporting',                          cls: 'd', type: 'output', delay: 200 },
  { text: '  mvn clean install',                                     cls: '',  type: 'output', delay: 400 },
  { text: '  BUILD SUCCESS',                                         cls: 'g', type: 'output', delay: 3500 },
  { text: '  parsing surefire-reports/*.xml',                        cls: '',  type: 'output', delay: 800 },
  { text: '  tests: 847 passed, 0 failed',                          cls: '',  type: 'output', delay: 1000 },
  { text: '',                                                        cls: '',  type: 'pause',  delay: 300 },

  // Phase 4 — report (quick wrap-up)
  { text: 'Phase 4: Report Generation',                              cls: 'd', type: 'output', delay: 200 },
  { text: '  writing setup-report-commons-cli.md',                   cls: '',  type: 'output', delay: 1000 },
  { text: '  ✓ Setup completed in 4m 23s',                           cls: 'g', type: 'output', delay: 600 },
];

var CHAR_INTERVAL  = 18;   // ms per character when typing a command
var RESTART_DELAY  = 3000; // pause before looping
var TERMINAL_VISIBLE_ROWS = 15;

function initTerminalAnimation() {
  var pre = document.getElementById('demo-pre');
  if (!pre) return;
  pre.textContent = '';
  runTerminal(pre, initMiniWorkbench(document, window));
}

// Cursor helpers
function addCursor(pre) {
  removeCursor(pre);
  var cur = document.createElement('span');
  cur.className = 'cursor';
  pre.appendChild(cur);
}
function removeCursor(pre) {
  var old = pre.querySelector('.cursor');
  if (old) old.remove();
}

// Keep the view pinned to the bottom.
function scrollToBottom(pre) {
  pre.scrollTop = pre.scrollHeight;
}

function trimTerminalRows(pre, maxRows) {
  var rows = pre.querySelectorAll('.terminal-row');

  while (rows.length > maxRows) {
    rows[0].remove();
    rows = pre.querySelectorAll('.terminal-row');
  }
}

function syncTerminalViewport(pre) {
  trimTerminalRows(pre, TERMINAL_VISIBLE_ROWS);
  scrollToBottom(pre);
}

// `hooks` (optional) follows the script: onReset() before the first line and
// on every restart, onStep(index, entry) right after each line is on screen
// (a command once it is fully typed). Anything kept in step with the terminal
// listens here rather than running a clock of its own.
function runTerminal(pre, hooks) {
  var lineIndex = 0;
  hooks = hooks || {};
  function reset() { if (hooks.onReset) hooks.onReset(); }
  function shown(index, entry) { if (hooks.onStep) hooks.onStep(index, entry); }

  reset();
  addCursor(pre);

  function nextLine() {
    if (lineIndex >= TERMINAL_LINES.length) {
      removeCursor(pre);
      setTimeout(function() {
        pre.innerHTML = '';
        lineIndex = 0;
        reset();
        addCursor(pre);
        nextLine();
      }, RESTART_DELAY);
      return;
    }

    var index = lineIndex;
    var entry = TERMINAL_LINES[index];
    lineIndex++;

    if (entry.type === 'pause') {
      // Wait, then show blank line
      setTimeout(function() {
        removeCursor(pre);
        appendBlankLine(pre);
        addCursor(pre);
        syncTerminalViewport(pre);
        shown(index, entry);
        nextLine();
      }, entry.delay);
      return;
    }

    // Wait the delay BEFORE rendering (simulates work)
    setTimeout(function() {
      if (entry.type === 'cmd') {
        typeCommand(pre, entry, function() {
          shown(index, entry);
          nextLine();
        });
      } else {
        removeCursor(pre);
        appendLine(pre, entry);
        addCursor(pre);
        syncTerminalViewport(pre);
        shown(index, entry);
        nextLine();
      }
    }, entry.delay);
  }

  nextLine();
}

// Type out a command character by character
function typeCommand(pre, entry, callback) {
  removeCursor(pre);
  var row = document.createElement('span');
  row.className = 'terminal-row';
  var span = document.createElement('span');
  if (entry.cls) span.className = entry.cls;
  row.appendChild(span);
  pre.appendChild(row);
  addCursor(pre);

  var chars = entry.text.split('');
  var i = 0;

  function typeNext() {
    if (i < chars.length) {
      removeCursor(pre);
      span.textContent += chars[i];
      i++;
      addCursor(pre);
      syncTerminalViewport(pre);
      setTimeout(typeNext, CHAR_INTERVAL);
    } else {
      removeCursor(pre);
      addCursor(pre);
      syncTerminalViewport(pre);
      callback();
    }
  }

  typeNext();
}

// Append a full line instantly
function appendLine(pre, entry) {
  var row = document.createElement('span');
  row.className = 'terminal-row';
  var span = document.createElement('span');
  if (entry.cls) span.className = entry.cls;
  span.textContent = entry.text;
  row.appendChild(span);
  pre.appendChild(row);
}

function appendBlankLine(pre) {
  var row = document.createElement('span');
  row.className = 'terminal-row terminal-row-blank';
  pre.appendChild(row);
}

// ── Mini Workbench beside the terminal ─────────────────────────────
//
// The same run as the Web UI shows it. index.html holds the finished run;
// with JS and motion allowed the panel follows the terminal through
// runTerminal's hooks, so the two can never drift apart.

// What each line of the script means for the Workbench, found by its text
// (never by its position, so lines can be added or moved freely).
var WORKBENCH_MARKERS = {
  start: /^\$ uv run sag project\b/,
  deps: /✓ dependencies resolved\b/,
  build: /\bBUILD SUCCESS\b/,
  tests: /\btests:\s*(\d+)\s+passed,\s*(\d+)\s+failed\b/,
  done: /✓ Setup completed\b/,
};

// The Workbench state after the given terminal lines (their text) are shown.
function workbenchState(texts) {
  var s = { status: 'idle', deps: 'waiting', build: 'waiting', tests: 'waiting', passed: 0, total: 0 };
  texts.forEach(function(text) {
    var m = WORKBENCH_MARKERS;
    var counts = m.tests.exec(text);
    if (m.start.test(text)) {
      s.status = 'running';
      s.deps = 'running';
    } else if (m.deps.test(text)) {
      s.deps = 'done';
      s.build = 'running';
    } else if (m.build.test(text)) {
      s.build = 'success';
      s.tests = 'running';
    } else if (counts) {
      s.tests = 'passed';
      s.passed = Number(counts[1]);
      s.total = s.passed + Number(counts[2]);
    } else if (m.done.test(text)) {
      s.status = 'success';
    }
  });
  return s;
}

// One step of the Workbench's crater strip: every ramp character moves up or
// down one density step in a repeating three-step wave (as CraterStrip does).
var WORKBENCH_DENSITY = ' .:-=+*#%@';
function shiftDensity(line, phase) {
  var out = '';
  for (var i = 0; i < line.length; i++) {
    var at = WORKBENCH_DENSITY.indexOf(line[i]);
    if (at <= 0) {
      out += line[i];
      continue;
    }
    var step = ((phase + i) % 3 + 3) % 3 - 1;
    out += WORKBENCH_DENSITY[Math.min(9, Math.max(1, at + step))];
  }
  return out;
}

var WORKBENCH_TEXT = {
  status: { idle: 'Queued', running: 'Running', success: 'Success' },
  deps: { waiting: 'waiting', running: 'resolving', done: 'resolved' },
  build: { waiting: 'waiting', running: 'building', success: 'success' },
  tests: { waiting: 'waiting', running: 'running', passed: 'passed' },
};
var STRIP_INTERVAL = 180; // ms per crater-strip step while the run is live
var COUNT_UP_MS = 600;    // the test count climbs to its total in this time

// Returns the terminal hooks that drive the panel, or null to leave the
// finished markup alone (no panel, no-JS fallback, reduced motion).
function initMiniWorkbench(doc, win) {
  var panel = doc.querySelector('.mwb');
  var root = doc.documentElement;
  var reduced = win.matchMedia && win.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (!panel || !root.classList.contains('js') || reduced || !win.requestAnimationFrame) return null;

  function field(name) { return panel.querySelector('[data-mwb="' + name + '"]'); }
  var strip = panel.querySelector('.mwb-strip');
  var fill = panel.querySelector('.mwb-testbar-fill');
  var landing = panel.querySelectorAll('.mwb-row, .mwb-card');
  var craterRow = strip.textContent;
  var shown = [];
  var state = null;
  var stripTimer = 0;
  var countFrame = 0;

  function count(n, total) { return n + '/' + total; }

  function stopStrip() {
    clearInterval(stripTimer);
    stripTimer = 0;
    strip.textContent = craterRow;
  }

  function startStrip() {
    var phase = 0;
    stripTimer = setInterval(function() {
      phase++;
      strip.textContent = shiftDensity(craterRow, phase);
    }, STRIP_INTERVAL);
  }

  function countUp(total, passed) {
    var start = Date.now();
    function tick() {
      var t = Math.min(1, (Date.now() - start) / COUNT_UP_MS);
      var eased = 1 - Math.pow(1 - t, 3);
      field('count').textContent = count(Math.round(passed * eased), total);
      countFrame = t < 1 ? win.requestAnimationFrame(tick) : 0;
    }
    countFrame = win.requestAnimationFrame(tick);
  }

  function render(next, prev) {
    panel.setAttribute('data-status', next.status);
    panel.setAttribute('data-deps', next.deps);
    panel.setAttribute('data-build', next.build);
    panel.setAttribute('data-tests', next.tests);
    field('status').textContent = WORKBENCH_TEXT.status[next.status];
    field('deps').textContent = WORKBENCH_TEXT.deps[next.deps];
    field('build').textContent = WORKBENCH_TEXT.build[next.build];
    field('tests').textContent = WORKBENCH_TEXT.tests[next.tests];
    field('result').textContent = next.status === 'success'
      ? 'success ' + count(next.passed, next.total)
      : 'no result';
    fill.style.width = next.total ? (100 * next.passed / next.total) + '%' : '0%';

    if (next.tests === 'passed' && (!prev || prev.tests !== 'passed')) {
      countUp(next.total, next.passed);
    } else if (next.tests !== 'passed') {
      field('count').textContent = '—';
    }
    if (next.status === 'running' && !stripTimer) startStrip();
    if (next.status !== 'running' && stripTimer) stopStrip();
    if (next.status === 'success' && prev && prev.status === 'running') {
      Array.prototype.forEach.call(landing, function(el) { el.classList.add('mwb-landing'); });
    }
  }

  return {
    onReset: function() {
      if (countFrame) win.cancelAnimationFrame(countFrame);
      countFrame = 0;
      stopStrip();
      Array.prototype.forEach.call(landing, function(el) { el.classList.remove('mwb-landing'); });
      shown = [];
      state = workbenchState(shown);
      render(state, null);
    },
    onStep: function(index, entry) {
      shown.push(entry.text);
      var next = workbenchState(shown);
      render(next, state);
      state = next;
    },
  };
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    TERMINAL_LINES: TERMINAL_LINES,
    TERMINAL_VISIBLE_ROWS: TERMINAL_VISIBLE_ROWS,
    trimTerminalRows: trimTerminalRows,
    runTerminal: runTerminal,
    workbenchState: workbenchState,
    shiftDensity: shiftDensity,
  };
}
