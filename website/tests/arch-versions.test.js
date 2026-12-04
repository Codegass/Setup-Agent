// The version switch: 0.4.0 (one model with an advisor) is the default view,
// 0.3.0 · paper keeps the design from the ICSE-NIER '26 paper. The switch is
// CSS only (radio inputs), so both views work without JavaScript.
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

const arch = segment('ARCHITECTURE');
const view040 = element(arch, /<div class="arch-view v-040"[^>]*>/);
const view030 = element(arch, /<div class="arch-view v-030"[^>]*>/);
const gs = segment('GET STARTED');
const intro040 = element(gs, /<p class="hero-sub v-040"[^>]*>/);
const intro030 = element(gs, /<p class="hero-sub v-030"[^>]*>/);
const features = segment('FEATURES');
const feat040 = element(features, /<div class="v-040"[^>]*>/);
const feat030 = element(features, /<div class="v-030"[^>]*>/);

const PANELS_040 = ['overview', 'advisor', 'docker', 'record'];
const PANELS_030 = ['overview', 'dual', 'docker', 'verify'];

test('the version switch defaults to 0.4.0', () => {
  const v040 = inputTag(arch, 'ver-040');
  const v030 = inputTag(arch, 'ver-030');
  for (const tag of [v040, v030]) {
    assert.match(tag, /type="radio"/);
    assert.match(tag, /name="sag-version"/);
  }
  assert.match(v040, /\bchecked\b/);
  assert.doesNotMatch(v030, /\bchecked\b/);
  assert.match(arch, /<label[^>]*for="ver-040"[^>]*>0\.4\.0<\/label>/);
  assert.match(arch, /<label[^>]*for="ver-030"[^>]*>0\.3\.0 &middot; paper<\/label>/);
  // the radios precede both views, so `~` rules reach them without :has
  assert.ok(arch.indexOf('id="ver-030"') < arch.indexOf(view040));
  assert.ok(arch.indexOf(view040) < arch.indexOf(view030), '0.4.0 view comes first');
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
    assert.match(css, new RegExp(`#a4-${name}:checked ~ #p4-${name}`));
  });
});

test('the 0.3.0 · paper view keeps the four paper panels', () => {
  PANELS_030.forEach((name, i) => {
    const tag = inputTag(view030, `a3-${name}`);
    assert.match(tag, /name="arch-030"/);
    if (i === 0) assert.match(tag, /\bchecked\b/);
    else assert.doesNotMatch(tag, /\bchecked\b/);
    assert.match(view030, new RegExp(`<label class="arch-tab" for="a3-${name}">`));
    assert.match(view030, new RegExp(`<div id="p-${name}" class="arch-panel"`));
    assert.match(css, new RegExp(`#a3-${name}:checked ~ #p-${name}`));
  });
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

test('without :has the 0.4.0 copy shows and 0.3.0 stays hidden', () => {
  // A plain rule hides every 0.3.0 alternate; only :has or `~` reveal one.
  assert.match(css, /(^|\n)\.v-030\s*\{\s*display:\s*none;?\s*\}/);
  assert.match(css, /body:has\(#ver-030:checked\) \.v-030/);
  assert.match(css, /body:has\(#ver-030:checked\) \.v-040/);
  assert.match(css, /#ver-030:checked ~ \.v-030/);
  assert.match(css, /#ver-030:checked ~ \.v-040/);
  assert.doesNotMatch(css, /:not\(:has\(/, 'a :not(:has()) rule would show both versions without :has');
});

test('Get started and the first Features card come in both versions', () => {
  assert.ok(gs.indexOf(intro040) < gs.indexOf(intro030), '0.4.0 intro first');
  assert.ok(text(intro030).startsWith('Not a Dockerfile generator. An autonomous dual-model agent'));
  assert.match(text(intro040), /advisor/i);

  const firstItem = element(features, /<div class="feat-item"[^>]*>/);
  assert.ok(firstItem.includes(feat040) && firstItem.includes(feat030), 'both live in the first card');
  assert.ok(firstItem.indexOf(feat040) < firstItem.indexOf(feat030), '0.4.0 card first');
  assert.match(feat030, /Dual-Model ReAct Engine/);
  assert.match(text(feat040), /advisor/i);
  // still six cards, so the grid's nth-child borders hold
  assert.equal((features.match(/<div class="feat-item"/g) || []).length, 6);
});

test('the meta descriptions tell the 0.4.0 story', () => {
  const d = metaContent('name', 'description');
  assert.equal(metaContent('property', 'og:description'), d);
  assert.equal(metaContent('name', 'twitter:description'), d);
  assert.match(d, /one model with an advisor/);
  assert.match(d, /ICSE-NIER '26/);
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
    'the 0.4.0 Features card': feat040,
    'the meta description': metaContent('name', 'description'),
  };
  for (const [where, src] of Object.entries(copies)) {
    const words = text(src).toLowerCase().replace(/\s+/g, ' ');
    for (const w of RETIRED) {
      assert.ok(!words.includes(w), `${where} says "${w}"`);
    }
  }
});

test('the switch and the tabs show a visible keyboard focus', () => {
  assert.match(css, /#ver-040:focus-visible ~ \.ver-switch label\[for="ver-040"\]/);
  assert.match(css, /#ver-030:focus-visible ~ \.ver-switch label\[for="ver-030"\]/);
  for (const name of PANELS_040) {
    assert.match(css, new RegExp(`#a4-${name}:focus-visible ~ \\.arch-tabs label\\[for="a4-${name}"\\]`));
  }
  for (const name of PANELS_030) {
    assert.match(css, new RegExp(`#a3-${name}:focus-visible ~ \\.arch-tabs label\\[for="a3-${name}"\\]`));
  }
});
