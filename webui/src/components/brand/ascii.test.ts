import { describe, expect, it } from "vitest"

import { CLI_FIGURE_LINES, CRATER_ROW, DENSITY, shiftDensity } from "./ascii"

describe("ascii", () => {
  it("trims the CLI figure and keeps it within 72 columns", () => {
    expect(CLI_FIGURE_LINES.length).toBeGreaterThanOrEqual(40)
    expect(CLI_FIGURE_LINES[0].trim()).not.toBe("")
    expect(CLI_FIGURE_LINES[CLI_FIGURE_LINES.length - 1].trim()).not.toBe("")
    for (const line of CLI_FIGURE_LINES) expect(line.length).toBeLessThanOrEqual(72)
  })

  it("picks a non-empty crater row", () => {
    expect(CRATER_ROW.trim().length).toBeGreaterThan(0)
  })

  it("keeps spaces and length when shifting density", () => {
    const out = shiftDensity("@ .", 0)
    expect(out).toHaveLength(3)
    expect(out[1]).toBe(" ")
  })

  it("leaves characters outside the density ramp alone and stays within it", () => {
    expect(shiftDensity("a@", 1)[0]).toBe("a")
    for (const ch of shiftDensity(CRATER_ROW, 1)) expect(DENSITY + "a").toContain(ch === " " ? " " : ch)
  })

  it("repeats every three phases", () => {
    const x = CRATER_ROW
    expect(shiftDensity(x, 3)).toBe(shiftDensity(x, 0))
  })
})
