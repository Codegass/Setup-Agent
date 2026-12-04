import { readFileSync } from "node:fs"
import { resolve } from "node:path"

import { describe, expect, it } from "vitest"

import { contrast, readTokens, toOklch } from "./color"

const css = readFileSync(resolve(__dirname, "../styles.css"), "utf-8")

const palette = {
  paper: "#F7F2E8",
  ink: "#261D35",
  iris: "#544083",
  lilac: "#C5B4D7",
  amber: "#F4A458",
  robe: "#FFF6E7",
} as const

const statuses = ["idle", "running", "success", "failed", "attention"] as const

const hueGap = (a: number, b: number) => {
  const d = Math.abs(a - b) % 360
  return d > 180 ? 360 - d : d
}

describe.each([":root", ".dark"] as const)("%s colours", (selector) => {
  const t = readTokens(css, selector)
  const ratio = (fg: string, bg: string) => contrast(t[fg], t[bg], t.background)

  it.each(["background", "card", "muted", "reading"])("foreground reads on %s", (bg) => {
    expect(ratio("foreground", bg)).toBeGreaterThanOrEqual(4.5)
  })

  it.each(["background", "card"])("muted-foreground reads on %s", (bg) => {
    expect(ratio("muted-foreground", bg)).toBeGreaterThanOrEqual(4.5)
  })

  it("primary-foreground reads on primary", () => {
    expect(ratio("primary-foreground", "primary")).toBeGreaterThanOrEqual(4.5)
  })

  it.each(statuses)("status-%s reads on its soft tint and on card", (s) => {
    expect(ratio(`status-${s}`, `status-${s}-soft`)).toBeGreaterThanOrEqual(4.5)
    expect(ratio(`status-${s}`, "card")).toBeGreaterThanOrEqual(4.5)
  })

  it("advisor reads on advisor-soft", () => {
    expect(ratio("advisor", "advisor-soft")).toBeGreaterThanOrEqual(4.5)
  })

  it("code-foreground reads on code-surface", () => {
    expect(ratio("code-foreground", "code-surface")).toBeGreaterThanOrEqual(4.5)
  })

  it("border shows against card", () => {
    expect(contrast(t.card, t.border, t.card)).toBeGreaterThanOrEqual(1.2)
  })

  it("keeps the brand palette verbatim", () => {
    for (const [name, hex] of Object.entries(palette)) {
      expect(t[`brand-${name}`]).toBe(hex)
    }
  })

  it("attention is a deep ochre, well apart from amber in lightness", () => {
    const [attentionL] = toOklch(t["status-attention"])
    const [amberL] = toOklch(palette.amber)
    expect(Math.abs(attentionL - amberL)).toBeGreaterThanOrEqual(0.15)
  })

  it("running sits on a different hue from primary", () => {
    const [, , runningH] = toOklch(t["status-running"])
    const [, , primaryH] = toOklch(t.primary)
    expect(hueGap(runningH, primaryH)).toBeGreaterThanOrEqual(25)
  })
})

describe("brand roles", () => {
  it("light mode is paper, ink and iris", () => {
    const t = readTokens(css, ":root")
    expect(t.background).toBe(palette.paper)
    expect(t.foreground).toBe(palette.ink)
    expect(t.primary).toBe(palette.iris)
  })

  it("dark mode's primary is lilac", () => {
    expect(readTokens(css, ".dark").primary).toBe(palette.lilac)
  })

  it("registers the amber and reading colours with Tailwind", () => {
    expect(css).toContain("--color-brand-amber: var(--brand-amber);")
    expect(css).toContain("--color-reading: var(--reading);")
  })
})
