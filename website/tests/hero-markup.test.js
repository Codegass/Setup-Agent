const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');

// Top-level section markers look like `<!-- HERO -->` at the start of a line.
function segment(name) {
  const start = html.indexOf(`\n<!-- ${name} -->`);
  assert.ok(start >= 0, `missing <!-- ${name} --> marker`);
  const rest = html.slice(start + 1);
  const next = rest.slice(1).search(/\n<!-- [A-Z][A-Z ]+ -->/);
  return next < 0 ? rest : rest.slice(0, next + 1);
}

function elementById(src, id) {
  const m = src.match(new RegExp(`<(\\w+)[^>]*\\bid="${id}"[^>]*>`));
  assert.ok(m, `#${id} not found`);
  const tag = m[1];
  const from = m.index;
  const close = src.indexOf(`</${tag}>`, from);
  assert.ok(close > from, `#${id} is not closed`);
  return { tag, open: m[0], outer: src.slice(from, close + tag.length + 3) };
}

const INSTALL_COMMANDS = [
  'git clone https://github.com/Codegass/Setup-Agent.git && cd Setup-Agent && uv sync',
  'uv run sag project https://github.com/apache/commons-cli.git',
  'uv run sag ui --port 8765',
];

test('static markup is complete', () => {
  const hero = segment('HERO');

  assert.ok(hero.includes("Open Source &middot; ICSE-NIER '26 &middot; Rio de Janeiro"));
  assert.match(hero, /class="[^"]*\bhero-title\b[^"]*"/);
  assert.match(hero, /<span class="roman">Automating<\/span>/);
  assert.match(hero, /<span class="italic">the first step\.<\/span>/);
  // conference line sits above the title
  assert.ok(hero.indexOf('ICSE-NIER') < hero.indexOf('hero-title'));

  const cmd = elementById(hero, 'hero-cmd');
  assert.equal(cmd.tag, 'code');
  assert.ok(cmd.outer.includes('uv run sag project &lt;repo-url&gt;'));

  const fig = elementById(hero, 'hero-figure');
  assert.equal(fig.tag, 'picture');
  assert.doesNotMatch(fig.open, /\bhidden\b|aria-hidden|display:\s*none/);
  const img = fig.outer.match(/<img[^>]*>/);
  assert.ok(img, '#hero-figure has an <img>');
  assert.match(img[0], /\balt="A young climber with a staff stepping over a moon crater"/);
  assert.match(img[0], /\bsrcset="[^"]+"/);
  assert.match(img[0], /\bwidth="\d+"/);
  assert.match(img[0], /\bheight="\d+"/);
  assert.doesNotMatch(img[0], /\bhidden\b|aria-hidden|display:\s*none/);
  assert.match(fig.outer, /<source[^>]*media="\(max-width: 640px\)"[^>]*figure-mobile-780\.webp/);

  const ascii = elementById(hero, 'hero-ascii');
  assert.equal(ascii.tag, 'pre');
  assert.match(ascii.open, /aria-hidden="true"/);
  assert.match(ascii.open, /\bhidden\b(?!-)/);
  assert.match(ascii.outer, /^<pre[^>]*><\/pre>$/, '#hero-ascii starts empty');

  assert.ok(!hero.includes('hero-sub'), 'intro paragraph moved out of the hero');
  assert.ok(!hero.includes('install-step'), 'install steps moved out of the hero');
});

test('get started keeps the three install steps', () => {
  const gs = segment('GET STARTED');
  assert.ok(html.indexOf('<!-- GET STARTED -->') > html.indexOf('<!-- HERO -->'));
  assert.match(gs, />Get started</);
  assert.match(gs, /class="hero-sub\b/);

  const steps = gs.split(/<div class="install-step">/).slice(1);
  assert.equal(steps.length, 3);
  steps.forEach((step, i) => {
    assert.equal((step.match(/<button class="cp"/g) || []).length, 1, `step ${i + 1} has one COPY button`);
    const m = step.match(/<div class="cmd"><code><span>([^<]*)<\/span><\/code><\/div>/);
    assert.ok(m, `step ${i + 1} has a .cmd`);
    const text = m[1].replace(/&amp;/g, '&');
    assert.equal(text, INSTALL_COMMANDS[i]);
  });
});

test('nav brand is the wordmark image', () => {
  const nav = segment('NAV');
  assert.match(nav, /<a class="gc nav-brand"[^>]*>\s*<img[^>]*src="assets\/brand\/wordmark\.svg"[^>]*alt="SAG — Setup Agent"/);
  assert.ok(!nav.includes('Setup<br>Agent'));
});
