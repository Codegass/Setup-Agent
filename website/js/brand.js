/**
 * SAG Website — moonstep motion
 *
 * The hero intro (the character figure settles into the painted figure,
 * the italic line is written out, the command is typed), sections rising
 * in on scroll, and the crater pattern in the right margin.
 *
 * Everything starts from the finished markup: the hidden start states live
 * in style.css under `.js` and outside reduced motion, and any failure here
 * puts the page straight into its final state.
 */

var DENSITY = ' .:-=+*#%@';
var FIGURE_URL = 'assets/brand/cli-figure.txt';
var FETCH_LIMIT_MS = 1200;   // give up on the character figure after this
var WATCHDOG_SLACK_MS = 1500; // extra time before forcing the final state
var PARALLAX = -0.08;

// One frame of the scramble: positions before `progress` (as a share of the
// text) show the target, the rest a random non-space density glyph. Spaces
// and newlines always stay as they are.
function scrambleFrame(target, progress, rand) {
  if (progress >= 1) return target;
  var glyphs = DENSITY.slice(1);
  var out = '';
  for (var i = 0; i < target.length; i++) {
    var ch = target[i];
    if (ch === ' ' || ch === '\n' || i / target.length < progress) {
      out += ch;
    } else {
      var k = Math.floor(rand() * glyphs.length);
      out += glyphs[Math.min(Math.max(k, 0), glyphs.length - 1)];
    }
  }
  return out;
}

// Stage lengths of the intro, played one after another (about 2.5s).
function introTimeline(reduced) {
  if (reduced) return { scrambleMs: 0, crossfadeMs: 0, titleMs: 0, typeMs: 0 };
  return { scrambleMs: 1100, crossfadeMs: 400, titleMs: 500, typeMs: 500 };
}

function prefersReducedMotion(win) {
  return !!(win.matchMedia && win.matchMedia('(prefers-reduced-motion: reduce)').matches);
}

// ── Hero intro ─────────────────────────────────────────────────────

function runIntro(doc, win) {
  var root = doc.documentElement;
  var ascii = doc.getElementById('hero-ascii');
  var cmd = doc.getElementById('hero-cmd');
  var cmdText = cmd ? cmd.textContent : '';
  var t = introTimeline(prefersReducedMotion(win));
  var total = t.scrambleMs + t.crossfadeMs + t.titleMs + t.typeMs;
  var timers = [];
  var frame = 0;
  var finished = false;
  var typed = null; // text node the typer writes into, once typing starts

  function later(fn, ms) { timers.push(setTimeout(fn, ms)); }

  // The final state: the markup as written, nothing hidden or clipped.
  function finish() {
    if (finished) return;
    finished = true;
    timers.forEach(clearTimeout);
    if (frame && win.cancelAnimationFrame) win.cancelAnimationFrame(frame);
    root.classList.remove('intro-fade', 'intro-title', 'intro-type');
    root.classList.add('intro-done');
    if (ascii) {
      ascii.hidden = true;
      ascii.textContent = '';
    }
    if (typed) typed.data = cmdText;
  }

  if (!ascii || !cmd || total === 0 || doc.hidden ||
      !win.fetch || !win.requestAnimationFrame || !root.classList) {
    finish();
    return;
  }

  root.style.setProperty('--intro-crossfade', t.crossfadeMs + 'ms');
  root.style.setProperty('--intro-title', t.titleMs + 'ms');

  // Throttled or paused frames must never leave the hero half drawn.
  later(finish, FETCH_LIMIT_MS + total + WATCHDOG_SLACK_MS);
  var fetchLimit = setTimeout(finish, FETCH_LIMIT_MS);
  timers.push(fetchLimit);
  doc.addEventListener('visibilitychange', function() {
    if (doc.hidden) finish();
  });

  win.fetch(FIGURE_URL)
    .then(function(res) {
      if (!res.ok) throw new Error('figure ' + res.status);
      return res.text();
    })
    .then(function(text) {
      if (finished) return;
      clearTimeout(fetchLimit);
      scramble(text.replace(/\s+$/, ''));
    })
    .catch(finish);

  function scramble(target) {
    // Wall-clock start, so a late or sparse first frame cannot stretch it.
    var start = Date.now();
    ascii.hidden = false;
    ascii.textContent = scrambleFrame(target, 0, Math.random);

    function step() {
      if (finished) return;
      var progress = (Date.now() - start) / t.scrambleMs;
      ascii.textContent = scrambleFrame(target, progress, Math.random);
      if (progress < 1) {
        frame = win.requestAnimationFrame(step);
      } else {
        frame = 0;
        crossfade();
      }
    }
    frame = win.requestAnimationFrame(step);
  }

  // Fade only to a painted figure: wait for the picture's <img> to load and
  // decode (a failed decode fades anyway). The watchdog still caps the wait.
  function crossfade() {
    var img = doc.querySelector('#hero-figure img');
    var ready = (!img || !img.decode || (img.complete && img.naturalWidth))
      ? Promise.resolve()
      : img.decode();
    ready.then(fade, fade);
  }

  function fade() {
    if (finished) return;
    root.classList.add('intro-fade');
    later(function() {
      ascii.hidden = true;
      ascii.textContent = '';
      writeTitle();
    }, t.crossfadeMs);
  }

  function writeTitle() {
    root.classList.add('intro-title');
    later(typeCommand, t.titleMs);
  }

  function typeCommand() {
    var cursor = doc.createElement('span');
    cursor.className = 'hero-cursor';
    cursor.setAttribute('aria-hidden', 'true');
    typed = doc.createTextNode('');
    cmd.textContent = '';
    cmd.appendChild(typed);
    cmd.appendChild(cursor);
    root.classList.add('intro-type');

    var start = Date.now();
    function next() {
      if (finished) return;
      var share = (Date.now() - start) / t.typeMs;
      var count = Math.min(cmdText.length, Math.ceil(share * cmdText.length));
      typed.data = cmdText.slice(0, count);
      if (count < cmdText.length) {
        later(next, t.typeMs / cmdText.length);
      } else {
        finish();
      }
    }
    next();
  }
}

// ── Scroll reveal ──────────────────────────────────────────────────

function initReveal(doc, win) {
  var items = Array.prototype.slice.call(doc.querySelectorAll('.reveal'));
  if (!items.length) return;

  if (!win.IntersectionObserver || prefersReducedMotion(win)) {
    items.forEach(function(el) { el.classList.add('in'); });
    return;
  }

  var observer = new win.IntersectionObserver(function(entries) {
    entries.forEach(function(entry) {
      if (!entry.isIntersecting) return;
      entry.target.classList.add('in');
      observer.unobserve(entry.target);
    });
  });
  items.forEach(function(el) { observer.observe(el); });
}

// ── Crater margin parallax ─────────────────────────────────────────

function initCraterParallax(doc, win) {
  var crater = doc.querySelector('.crater-margin');
  if (!crater || !win.requestAnimationFrame || prefersReducedMotion(win)) return;

  var pending = false;
  function apply() {
    pending = false;
    crater.style.transform = 'translateY(' + (win.scrollY * PARALLAX).toFixed(1) + 'px)';
  }
  win.addEventListener('scroll', function() {
    if (pending) return;
    pending = true;
    win.requestAnimationFrame(apply);
  }, { passive: true });
  apply();
}

function initBrandMotion() {
  var root = document.documentElement;
  // The head script's fallback already showed the page as written.
  if (!root.classList.contains('js')) return;
  // Tells the head script's fallback that the intro has started.
  window.sagMotion = true;
  try {
    runIntro(document, window);
    initReveal(document, window);
    initCraterParallax(document, window);
  } catch (err) {
    // Back to the no-JS page rather than leave anything hidden.
    root.classList.remove('js');
    root.classList.add('no-js');
    throw err;
  }
}

// brand.js sits at the end of <body>, so the hero, the sections and the
// crater are already parsed: start now rather than on DOMContentLoaded,
// which would also wait for main.js.
if (typeof document !== 'undefined' && document.addEventListener) {
  if (document.readyState !== 'loading' || document.getElementById('hero-cmd')) {
    initBrandMotion();
  } else {
    document.addEventListener('DOMContentLoaded', initBrandMotion);
  }
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    DENSITY: DENSITY,
    scrambleFrame: scrambleFrame,
    introTimeline: introTimeline,
  };
}
