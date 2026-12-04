// Colour helpers for the contrast tests. They read the token values straight
// out of styles.css, so a palette change is measured the way the browser
// paints it: oklch -> OKLab -> linear sRGB -> gamma sRGB (clipped to gamut),
// then WCAG 2.x relative luminance.

export type Rgba = [number, number, number, number]

const clamp01 = (x: number) => Math.min(1, Math.max(0, x))

const toGamma = (c: number) =>
  c <= 0.0031308 ? 12.92 * c : 1.055 * Math.pow(c, 1 / 2.4) - 0.055

const toLinear = (c: number) =>
  c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4)

function oklabToLinearSrgb(L: number, a: number, b: number): [number, number, number] {
  const l = Math.pow(L + 0.3963377774 * a + 0.2158037573 * b, 3)
  const m = Math.pow(L - 0.1055613458 * a - 0.0638541728 * b, 3)
  const s = Math.pow(L - 0.0894841775 * a - 1.291485548 * b, 3)
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ]
}

function linearSrgbToOklab(r: number, g: number, b: number): [number, number, number] {
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ]
}

const parseNumber = (token: string, percentScale: number) =>
  token.endsWith("%") ? (parseFloat(token) / 100) * percentScale : parseFloat(token)

/** Gamma-encoded sRGB in 0-1 plus alpha, from `oklch(L C H / A%)` or `#RRGGBB`. */
export function parseColor(css: string): Rgba {
  const value = css.trim()
  const hex = /^#([0-9a-f]{6})$/i.exec(value)
  if (hex) {
    const n = parseInt(hex[1], 16)
    return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255, 1]
  }
  const ok = /^oklch\(\s*([^\s/]+)\s+([^\s/]+)\s+([^\s/]+)\s*(?:\/\s*([^\s)]+)\s*)?\)$/i.exec(value)
  if (ok) {
    const L = parseNumber(ok[1], 1)
    const C = parseNumber(ok[2], 0.4)
    const H = (parseFloat(ok[3]) * Math.PI) / 180
    const alpha = ok[4] === undefined ? 1 : parseNumber(ok[4], 1)
    const [r, g, b] = oklabToLinearSrgb(L, C * Math.cos(H), C * Math.sin(H))
    return [clamp01(toGamma(r)), clamp01(toGamma(g)), clamp01(toGamma(b)), alpha]
  }
  throw new Error(`Unsupported colour: ${css}`)
}

/** OKLab lightness and a/b axes of an opaque colour, as painted (clipped to sRGB). */
export function toOklab(css: string): [number, number, number] {
  const [r, g, b] = parseColor(css)
  return linearSrgbToOklab(toLinear(r), toLinear(g), toLinear(b))
}

/** OKLCH lightness, chroma and hue (degrees) of an opaque colour. */
export function toOklch(css: string): [number, number, number] {
  const [L, a, bb] = toOklab(css)
  const hue = ((Math.atan2(bb, a) * 180) / Math.PI + 360) % 360
  return [L, Math.hypot(a, bb), hue]
}

/** Euclidean distance between two opaque colours in OKLab (ΔE_ok). */
export function deltaEOk(x: string, y: string): number {
  const [L1, a1, b1] = toOklab(x)
  const [L2, a2, b2] = toOklab(y)
  return Math.hypot(L1 - L2, a1 - a2, b1 - b2)
}

function over(top: Rgba, base: Rgba): Rgba {
  const a = top[3]
  return [
    top[0] * a + base[0] * (1 - a),
    top[1] * a + base[1] * (1 - a),
    top[2] * a + base[2] * (1 - a),
    1,
  ]
}

function luminance([r, g, b]: Rgba): number {
  return 0.2126 * toLinear(r) + 0.7152 * toLinear(g) + 0.0722 * toLinear(b)
}

/**
 * WCAG 2.x contrast ratio. A translucent `bg` is first composited over `base`
 * (default white); a translucent `fg` is then composited over that background.
 */
export function contrast(fg: string, bg: string, base = "#FFFFFF"): number {
  const baseRgba = parseColor(base)
  const bgRgba = over(parseColor(bg), baseRgba)
  const fgRgba = over(parseColor(fg), bgRgba)
  const [hi, lo] = [luminance(fgRgba), luminance(bgRgba)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

function blockDeclarations(css: string, selector: string): Record<string, string> {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
  const block = new RegExp(`(?:^|\\n)${escaped}\\s*\\{([^}]*)\\}`).exec(css)
  if (!block) throw new Error(`No ${selector} block`)
  const body = block[1].replace(/\/\*[\s\S]*?\*\//g, "")
  const out: Record<string, string> = {}
  for (const match of body.matchAll(/--([\w-]+)\s*:\s*([^;]+);/g)) {
    out[match[1]] = match[2].trim()
  }
  return out
}

/**
 * Custom properties in effect under `selector`, keyed without the leading
 * `--`. `.dark` inherits everything `:root` sets and overrides the rest, as
 * the cascade does. `var(--x)` references are resolved.
 */
export function readTokens(css: string, selector: ":root" | ".dark"): Record<string, string> {
  const raw =
    selector === ":root"
      ? blockDeclarations(css, ":root")
      : { ...blockDeclarations(css, ":root"), ...blockDeclarations(css, ".dark") }
  const resolve = (value: string, depth = 0): string => {
    if (depth > 10) throw new Error(`var() cycle at ${value}`)
    const ref = /^var\(--([\w-]+)\)$/.exec(value)
    if (!ref) return value
    const next = raw[ref[1]]
    if (next === undefined) throw new Error(`Undefined token --${ref[1]}`)
    return resolve(next, depth + 1)
  }
  const out: Record<string, string> = {}
  for (const [name, value] of Object.entries(raw)) out[name] = resolve(value)
  return out
}
