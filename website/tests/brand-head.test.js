const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const root = path.join(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
const css = fs.readFileSync(path.join(root, 'css', 'style.css'), 'utf8');

const BRAND_FILES = [
  'favicon.svg', 'favicon.ico', 'app-180.png', 'share-card.png',
  'wordmark.svg', 'wordmark-reverse.svg',
  'figure-560.webp', 'figure-1120.webp', 'figure-mobile-780.webp',
  'crater-ascii.svg', 'cli-figure.txt',
];
const SHARE = 'https://www.setupagent.work/assets/brand/share-card.png';

function metaContent(attr, name) {
  const re = new RegExp(`<meta[^>]*${attr}="${name}"[^>]*content="([^"]*)"`, 'i');
  const m = html.match(re);
  return m && m[1];
}

test('head links the moonstep icons', () => {
  assert.match(html, /<link[^>]*rel="icon"[^>]*href="assets\/brand\/favicon\.svg"/);
  assert.match(html, /<link[^>]*rel="apple-touch-icon"[^>]*href="assets\/brand\/app-180\.png"/);
});

test('share card meta uses absolute URLs', () => {
  assert.ok(metaContent('property', 'og:image').startsWith(SHARE));
  assert.ok(metaContent('name', 'twitter:image').startsWith(SHARE));
  assert.equal(metaContent('name', 'twitter:card'), 'summary_large_image');
});

test('stylesheet uses the brand palette and fonts', () => {
  assert.ok(css.includes('--paper: #F7F2E8'));
  for (const old of ['#2563eb', 'Playfair Display', 'Space Mono']) {
    assert.ok(!css.includes(old), `${old} should be gone`);
  }
  assert.match(css, /--display: 'STIX Two Text', Georgia, serif/);
  assert.match(css, /--mono: 'Source Code Pro', ui-monospace, monospace/);
});

test('brand assets exist and figures stay small', () => {
  for (const f of BRAND_FILES) {
    assert.ok(fs.existsSync(path.join(root, 'assets', 'brand', f)), `${f} missing`);
  }
  const total = ['figure-560.webp', 'figure-1120.webp', 'figure-mobile-780.webp']
    .reduce((n, f) => n + fs.statSync(path.join(root, 'assets', 'brand', f)).size, 0);
  assert.ok(total <= 300 * 1024, `figures total ${total} bytes`);
});
