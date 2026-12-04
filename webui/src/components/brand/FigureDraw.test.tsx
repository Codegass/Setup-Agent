import { act, cleanup, render } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { restoreTestMatchMedia } from "@/test/setup"

import { FigureDraw } from "./FigureDraw"

const LINES = Array.from({ length: 40 }, (_, i) => `line ${i + 1} ####`)

function shownLines(container: HTMLElement): number {
  const pre = container.querySelector("pre")
  return (pre?.textContent ?? "").split("\n").filter((l) => l.trim() !== "").length
}

function mockReducedMotion(matches: boolean) {
  window.matchMedia = ((query: string) => ({
    matches,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  })) as unknown as typeof window.matchMedia
}

describe("FigureDraw", () => {
  beforeEach(() => {
    vi.useFakeTimers()
    mockReducedMotion(false)
  })
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    restoreTestMatchMedia()
  })

  it("is about half drawn at 600ms", () => {
    const { container } = render(<FigureDraw lines={LINES} />)
    act(() => {
      vi.advanceTimersByTime(600)
    })
    const n = shownLines(container)
    expect(n).toBeGreaterThanOrEqual(LINES.length * 0.4)
    expect(n).toBeLessThanOrEqual(LINES.length * 0.6)
  })

  it("is fully drawn at 1200ms", () => {
    const { container } = render(<FigureDraw lines={LINES} />)
    act(() => {
      vi.advanceTimersByTime(1200)
    })
    expect(shownLines(container)).toBe(LINES.length)
  })

  it("keeps the layout stable with one text row per line", () => {
    const { container } = render(<FigureDraw lines={LINES} />)
    expect(container.querySelector("pre")?.textContent?.split("\n")).toHaveLength(LINES.length)
    expect(container.querySelector("pre")).toHaveAttribute("aria-hidden", "true")
    expect(container.querySelector('[role="status"]')).toHaveTextContent("Loading workspaces…")
  })

  it("draws everything at once under reduced motion", () => {
    mockReducedMotion(true)
    const { container } = render(<FigureDraw lines={LINES} />)
    expect(shownLines(container)).toBe(LINES.length)
  })
})
