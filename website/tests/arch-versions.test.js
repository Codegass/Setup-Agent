// The version switch in the nav: v0.3.0 (the ICSE-NIER '26 paper's design and
// data) is the default, v0.4.0 (one model with an advisor, under development)
// is one click away. The switch and the panel tabs are named radio groups
// switched by CSS, so both versions work without JavaScript.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const root = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
const css = fs.readFileSync(path.join(root, 'css', 'style.css'), 'utf8');
const mainJs = fs.readFileSync(path.join(root, 'js', 'main.js'), 'utf8');

// Top-level section markers look like `<!-- NAME -->` at the start of a line.
function segment(name) {
  const start = html.indexOf(`\n<!-- ${name} -->`);
  assert.ok(start >= 0, `missing <!-- ${name} --> marker`);
  const rest = html.slice(start + 1);
  const next = rest.slice(1).search(/\n<!-- [A-Z][A-Z ]+ -->/);
  return next < 0 ? rest : rest.slice(0, next + 1);
}

// The element whose opening tag matches `openRe`, up to its balanced close.
function element(src, openRe) {
  const m = src.match(openRe);
  assert.ok(m, `${openRe} not found`);
  const tag = m[0].match(/^<(\w+)/)[1];
  const tags = new RegExp(`<${tag}\\b[^>]*>|</${tag}>`, 'g');
  tags.lastIndex = m.index;
  let depth = 0;
  let t;
  while ((t = tags.exec(src))) {
    depth += t[0].startsWith('</') ? -1 : 1;
    if (depth === 0) return src.slice(m.index, tags.lastIndex);
  }
  assert.fail(`${openRe} is not closed`);
}

function inputTag(src, id) {
  const m = src.match(new RegExp(`<input[^>]*\\bid="${id}"[^>]*>`));
  assert.ok(m, `input #${id} not found`);
  return m[0];
}

function text(fragment) {
  return fragment
    .replace(/<[^>]*>/g, ' ')
    .replace(/&middot;/g, '·')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/\s+/g, ' ')
    .trim();
}

function metaContent(attr, name) {
  const m = html.match(new RegExp(`<meta[^>]*${attr}="${name}"[^>]*content="([^"]*)"`, 'i'));
  assert.ok(m, `meta ${name} not found`);
  return m[1];
}

const nav = segment('NAV');
const arch = segment('ARCHITECTURE');
const view040 = element(arch, /<div class="arch-view v-040"[^>]*>/);
const view030 = element(arch, /<div class="arch-view v-030"[^>]*>/);
const gs = segment('GET STARTED');
const intro040 = element(gs, /<p class="hero-sub v-040"[^>]*>/);
const intro030 = element(gs, /<p class="hero-sub v-030"[^>]*>/);
const features = segment('FEATURES');
const featItems = [];
for (let rest = features, i; (i = rest.search(/<div class="feat-item"/)) >= 0;) {
  const item = element(rest.slice(i), /<div class="feat-item"[^>]*>/);
  featItems.push(item);
  rest = rest.slice(i + item.length);
}
// Cards that describe the design come in both versions: the model, the
// container and the tools (cards 1, 2 and 5).
const VERSIONED_CARDS = [0, 1, 4];
const feat040 = VERSIONED_CARDS.map((i) => element(featItems[i], /<div class="v-040"[^>]*>/));
const feat030 = VERSIONED_CARDS.map((i) => element(featItems[i], /<div class="v-030"[^>]*>/));

const results = segment('RESULTS');
const finding = segment('KEY FINDING');
const results040 = element(results, /<div class="gc col-full results-pending v-040"[^>]*>/);

// The paper's Results and key finding, as they were before the switch.
const PAPER_RESULTS = `  <div class="gc col-full section-label">
    <small>Evaluation Results &middot; 15 Apache Projects &middot; 180 Runs</small>
  </div>
  <div class="gc stat">
    <div class="stat-num">84.4%</div>
    <div class="stat-label">Build Success Rate</div>
    <div class="stat-detail">o4-mini + GPT-4.1-mini configuration</div>
  </div>
  <div class="gc stat">
    <div class="stat-num">5.5&times;</div>
    <div class="stat-label">Cost Reduction</div>
    <div class="stat-detail">vs. GPT-5+GPT-5 with higher accuracy</div>
  </div>
  <div class="gc stat">
    <div class="stat-num">12.09</div>
    <div class="stat-label">Think-to-Act Ratio</div>
    <div class="stat-detail">Validates the dual-model separation</div>
  </div>
  <div class="gc stat">
    <div class="stat-num">48.4%</div>
    <div class="stat-label">Test Execution Rate</div>
    <div class="stat-detail">Average across all configurations</div>
  </div>
`;
const PAPER_FINDING = `  <div class="gc finding">
    <blockquote>"Role specialization beats raw capacity — pairing a chain-of-thought Thinking Model with a smaller Action Model achieves higher success at 5.5&times; lower cost than uniformly applying powerful models."</blockquote>
    <div class="finding-attr">Core Finding &middot; SAG Paper &middot; ICSE-NIER '26</div>
  </div>
`;
const PAPER_DESCRIPTION = "An open-source dual-model LLM agent for autonomous end-to-end Java project configuration. ICSE-NIER '26.";

const PANELS_040 = ['overview', 'advisor', 'docker', 'record'];
const PANELS_030 = ['overview', 'dual', 'docker', 'verify'];

test('the nav switch defaults to v0.3.0', () => {
  const v030 = inputTag(nav, 'ver-030');
  const v040 = inputTag(nav, 'ver-040');
  for (const tag of [v030, v040]) {
    assert.match(tag, /type="radio"/);
    assert.match(tag, /name="sag-version"/);
  }
  assert.match(v030, /\bchecked\b/);
  assert.doesNotMatch(v040, /\bchecked\b/);
  assert.match(nav, /<label class="ver-opt" for="ver-030">v0\.3\.0<\/label>/);
  const l040 = element(nav, /<label class="ver-opt" for="ver-040">/);
  assert.match(text(l040), /^v0\.4\.0 under development dev$/, 'long and short labels');
  // the static version text is gone
  assert.ok(!nav.includes('SAG v0.3.0'));
});

test('the switch lives in the nav and nowhere else', () => {
  assert.equal((html.match(/name="sag-version"/g) || []).length, 2);
  assert.equal((html.match(/class="ver-switch"/g) || []).length, 1);
  const end = element(nav, /<div class="gc nav-end"[^>]*>/);
  assert.ok(end.includes('id="ver-030"') && end.includes('id="ver-040"'), 'both radios in .nav-end');
  for (const name of ['HERO', 'GET STARTED', 'RESULTS', 'KEY FINDING', 'FEATURES', 'ARCHITECTURE', 'FOOTER']) {
    assert.ok(!segment(name).includes('ver-switch'), `${name} has no switch`);
  }
});

test('the switch and both tab groups are named radio groups', () => {
  const groups = [
    [element(nav, /<div class="ver-switch"[^>]*>/), 'sag-version', ['ver-030', 'ver-040']],
    [element(view040, /<div class="arch-tabs"[^>]*>/), 'arch-040', PANELS_040.map((n) => `a4-${n}`)],
    [element(view030, /<div class="arch-tabs"[^>]*>/), 'arch-030', PANELS_030.map((n) => `a3-${n}`)],
  ];
  for (const [group, name, ids] of groups) {
    const open = group.match(/^<div[^>]*>/)[0];
    assert.match(open, /role="radiogroup"/);
    assert.match(open, /aria-label="[^"]+"/, `${name} group has a name`);
    // every radio of the group, and only those, sits inside it
    assert.deepEqual((group.match(/<input[^>]*>/g) || []).map((t) => t.match(/id="([^"]+)"/)[1]), ids);
    for (const id of ids) assert.match(inputTag(group, id), new RegExp(`name="${name}"`));
  }
});

test('the 0.4.0 view has four panels, the overview checked by default', () => {
  PANELS_040.forEach((name, i) => {
    const tag = inputTag(view040, `a4-${name}`);
    assert.match(tag, /type="radio"/);
    assert.match(tag, /name="arch-040"/);
    if (i === 0) assert.match(tag, /\bchecked\b/);
    else assert.doesNotMatch(tag, /\bchecked\b/);
    assert.match(view040, new RegExp(`<label class="arch-tab" for="a4-${name}">`));
    assert.match(view040, new RegExp(`<div id="p4-${name}" class="arch-panel"`));
    if (i > 0) assert.match(css, new RegExp(`\\.arch-tabs:has\\(#a4-${name}:checked\\) ~ #p4-${name}`));
  });
  // the overview shows by a plain rule, so it stays visible without :has
  assert.match(css, /(^|\n)#p4-overview,\s*#p-overview\s*\{\s*display:\s*block;?\s*\}/);
  assert.match(css, /\.arch-tabs:has\(#a4-overview:not\(:checked\)\) ~ #p4-overview/);
});

test('the 0.3.0 · paper view keeps the four paper panels', () => {
  PANELS_030.forEach((name, i) => {
    const tag = inputTag(view030, `a3-${name}`);
    assert.match(tag, /name="arch-030"/);
    if (i === 0) assert.match(tag, /\bchecked\b/);
    else assert.doesNotMatch(tag, /\bchecked\b/);
    assert.match(view030, new RegExp(`<label class="arch-tab" for="a3-${name}">`));
    assert.match(view030, new RegExp(`<div id="p-${name}" class="arch-panel"`));
    if (i > 0) assert.match(css, new RegExp(`\\.arch-tabs:has\\(#a3-${name}:checked\\) ~ #p-${name}`));
  });
  assert.match(css, /\.arch-tabs:has\(#a3-overview:not\(:checked\)\) ~ #p-overview/);
  assert.ok(view030.includes('12.09 thinking-to-action token ratio'));
  assert.ok(view030.includes('Hallucination-Resistant by Design'));
  assert.ok(!view040.includes('id="p-'), 'paper panels live only in the 0.3.0 view');
});

test('the old JS tab mechanism is gone', () => {
  assert.ok(!html.includes('onclick='), 'no inline handlers');
  assert.ok(!html.includes('showTab'));
  assert.ok(!mainJs.includes('showTab'));
  assert.doesNotMatch(css, /\.arch-panel\.active|\.arch-tab\.active/);
});

test('v0.3.0 shows by default; without :has v0.4.0 never shows', () => {
  // A plain rule hides every 0.4.0 alternate; only :has reveals one.
  assert.match(css, /(^|\n)\.v-040\s*\{\s*display:\s*none;?\s*\}/);
  assert.doesNotMatch(css, /(^|\n)\.v-030\s*\{\s*display:\s*none/, '0.3.0 is not hidden by default');
  assert.match(css, /body:has\(#ver-040:checked\) \.v-040\s*\{\s*display:\s*block/);
  assert.match(css, /body:has\(#ver-040:checked\) \.v-030\s*\{\s*display:\s*none/);
  assert.doesNotMatch(css, /#ver-030:checked/, 'nothing keys on the default radio');
  assert.doesNotMatch(css, /:not\(:has\(/, 'a :not(:has()) rule would show both versions without :has');
  // without :has the paper panels stack, the tabs hide, and the switch offers v0.3.0 only
  const fallback = css.match(/@supports not selector\(:has\(\*\)\)\s*\{([\s\S]*?)\n\}/);
  assert.ok(fallback, 'a no-:has fallback block');
  assert.match(fallback[1], /\.arch-view \.arch-panel\s*\{\s*display:\s*block/);
  assert.match(fallback[1], /\.arch-view \.arch-tabs,\s*\.ver-switch label\[for="ver-040"\]\s*\{\s*display:\s*none/);
});

test('v0.4.0 has no results yet; the paper Results and key finding stay as they were', () => {
  const wrap = element(results, /<div class="v-030 paper-results"[^>]*>/);
  assert.ok(wrap.includes(PAPER_RESULTS), 'paper Results markup unchanged');
  assert.match(css, /(^|\n)\.paper-results\s*\{\s*display:\s*contents;?\s*\}/);
  assert.ok(finding.includes(PAPER_FINDING), 'key finding markup unchanged');
  assert.match(finding, /<div class="g reveal v-030">\n  <div class="gc finding">/);

  const pending = text(results040);
  assert.match(pending, /53 Java projects/);
  assert.match(pending, /Claude Code and OpenCode/);
  assert.doesNotMatch(pending.replace(/0\.4\.0/g, '').replace(/\b53\b/g, ''), /\d/, 'no number beyond 53');
  const label = element(results, /<div class="gc col-full section-label v-040"[^>]*>/);
  assert.match(text(label), /v0\.4\.0 · Under development/);
  assert.doesNotMatch(text(label).replace(/0\.4\.0/g, ''), /\d/);
});

test('choosing v0.4.0 says "Under development" in each swapped section', () => {
  assert.match(text(element(arch, /<p class="ver-note dev-note"[^>]*>/)), /^v0\.4\.0 · Under development .*code on main.*not released yet/);
  assert.match(text(element(results, /<div class="gc col-full section-label v-040"[^>]*>/)), /Under development/);
  assert.match(text(element(features, /<small class="v-040"[^>]*>/)), /v0\.4\.0 · Under development/);
});

test('Get started and the design Features cards come in both versions', () => {
  assert.ok(text(intro030).startsWith('Not a Dockerfile generator. An autonomous dual-model agent'));
  assert.match(text(intro040), /optional advisor/i);

  // still six cards, so the grid's nth-child borders hold
  assert.equal(featItems.length, 6);
  VERSIONED_CARDS.forEach((card, k) => {
    const item = featItems[card];
    assert.equal((item.match(/<div class="v-0[34]0"/g) || []).length, 2, `card ${card + 1} has two versions`);
  });
  featItems.forEach((item, i) => {
    if (!VERSIONED_CARDS.includes(i)) assert.ok(!/v-0[34]0/.test(item), `card ${i + 1} is not versioned`);
  });

  // the 0.3.0 versions keep the old cards
  assert.match(feat030[0], /Dual-Model ReAct Engine/);
  assert.match(feat030[1], /Container-Native Isolation[\s\S]*Zero host pollution/);
  assert.match(feat030[2], /Focused Tool Set[\s\S]*Six intent-driven tools/);

  // the 0.4.0 versions tell the one-model story
  assert.match(text(feat040[0]), /advisor/i);
  assert.match(text(feat040[1]), /runs on your machine/);
  assert.doesNotMatch(text(feat040[1]), /entirely within|host pollution/i);
  const tools = text(feat040[2]);
  assert.match(tools, /\beight\b/i);
  for (const t of ['project', 'build', 'bash', 'file_io', 'search', 'advisor', 'phase', 'report']) {
    assert.match(tools, new RegExp(`\\b${t}\\b`), `the tools card names ${t}`);
  }
  assert.doesNotMatch(tools, /\bsix\b/i);
});

test('the meta descriptions follow the default v0.3.0', () => {
  assert.equal(metaContent('name', 'description'), PAPER_DESCRIPTION);
  assert.equal(metaContent('property', 'og:description'), PAPER_DESCRIPTION);
  assert.equal(metaContent('name', 'twitter:description'), PAPER_DESCRIPTION);
});

const RETIRED = [
  'sealed', 'canonical', 'claimed', 'quarantined', 'subject', 'snapshot',
  'metrics-v2', 'verdict-bearing', 'promoting',
  'dual model', 'dual-model', 'thinking model', 'action model', 'react loop',
];

test('0.4.0 copy uses none of the retired words', () => {
  // The one line that names the paper's earlier design may say "thinking model".
  const notes = view040.match(/<p class="ver-note paper-note"[^>]*>[\s\S]*?<\/p>/g) || [];
  assert.equal(notes.length, 1, 'one paper note in the 0.4.0 view');
  assert.match(text(notes[0]), /separate thinking model/);
  assert.doesNotMatch(notes[0], /dual|action model/i);

  const copies = {
    'the 0.4.0 view': view040.replace(notes[0], ''),
    'the 0.4.0 intro': intro040,
    'the 0.4.0 Results': results.match(/<div class="gc[^"]*v-040"[\s\S]*?<\/div>/g).join(' '),
    'the 0.4.0 finding': element(html, /<div class="g reveal v-040"[^>]*>/),
    'the 0.4.0 Features label': element(features, /<small class="v-040"[^>]*>/),
  };
  feat040.forEach((card, k) => { copies[`0.4.0 Features card ${VERSIONED_CARDS[k] + 1}`] = card; });
  for (const [where, src] of Object.entries(copies)) {
    const words = text(src);
    for (const w of RETIRED) {
      // whole words only: "subject" must not trip on "subjective"
      const re = new RegExp(`\\b${w.replace(/[-]/g, '\\$&').replace(/ /g, '\\s+')}\\b`, 'i');
      assert.doesNotMatch(words, re, `${where} says "${w}"`);
    }
  }
});

test('the retired-word check matches whole words', () => {
  const re = (w) => new RegExp(`\\b${w.replace(/[-]/g, '\\$&').replace(/ /g, '\\s+')}\\b`, 'i');
  assert.doesNotMatch('a subjective view', re('subject'));
  assert.match('the subject of a run', re('subject'));
  assert.match('a Dual-Model agent', re('dual-model'));
  assert.match('the Thinking\nModel', re('thinking model'));
});

test('the switch and the tabs show a visible keyboard focus', () => {
  // each radio sits right before its label
  for (const id of ['ver-030', 'ver-040']) {
    assert.match(nav, new RegExp(`<input[^>]*id="${id}"[^>]*><label[^>]*for="${id}"`), `#${id} precedes its label`);
  }
  for (const id of [...PANELS_040.map((n) => `a4-${n}`), ...PANELS_030.map((n) => `a3-${n}`)]) {
    assert.match(arch, new RegExp(`<input[^>]*id="${id}"[^>]*><label[^>]*for="${id}"`), `#${id} precedes its label`);
  }
  assert.match(css, /\.ver-switch \.vh-radio:focus-visible \+ \.ver-opt\s*\{[^}]*outline:\s*2px solid/);
  assert.match(css, /\.arch-tabs \.vh-radio:focus-visible \+ \.arch-tab\s*\{[^}]*outline:\s*2px solid/);
  assert.match(css, /\.ver-switch \.vh-radio:checked \+ \.ver-opt/);
  assert.match(css, /\.arch-tabs \.vh-radio:checked \+ \.arch-tab/);
});

test('the bidi arrows turn vertical when the boxes stack', () => {
  for (const id of ['p4-advisor', 'p4-docker']) {
    const panel = element(view040, new RegExp(`<div id="${id}"[^>]*>`));
    const bidi = element(panel, /<div class="dia-bidi dia-bidi-wrap"[^>]*>/);
    assert.equal((bidi.match(/class="dir-h"/g) || []).length, 2, `${id}: two sideways arrows`);
    assert.equal((bidi.match(/class="dir-v"/g) || []).length, 2, `${id}: two vertical arrows`);
    assert.match(bidi, /<span class="dir-v">&darr;<\/span>/);
    assert.match(bidi, /<span class="dir-v">&uarr;<\/span>/);
  }
  assert.match(css, /(^|\n)\.dir-v\s*\{\s*display:\s*none;?\s*\}/);
  assert.match(css, /@media \(max-width: 640px\)\s*\{[^@]*\.dir-h\s*\{\s*display:\s*none;?\s*\}[^@]*\.dir-v\s*\{\s*display:\s*inline;?\s*\}/);
});

test('0.4.0 copy and the descriptions speak of Java projects only', () => {
  const descriptions = ['description', 'og:description', 'twitter:description'].map((n) =>
    metaContent(n.startsWith('og:') ? 'property' : 'name', n));
  for (const d of descriptions) assert.match(d, /\bJava\b/);
  const copies = [view040, intro040, results040, ...feat040, ...descriptions];
  for (const src of copies) {
    assert.doesNotMatch(text(src), /\bpython\b|\bpytest\b/i);
  }
  // the 0.3.0 paper copy is untouched
  assert.ok(view030.includes('Bash · Maven · Gradle') || view030.includes('Bash &middot; Maven &middot; Gradle'));
});
