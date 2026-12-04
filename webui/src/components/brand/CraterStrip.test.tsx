import { act, cleanup, render } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { CraterStrip } from "./CraterStrip"

function mockReducedMotion(matches: boolean) {
  window.matchMedia = ((query: string) => ({
    matches,
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
  })) as unknown as typeof window.matchMedia
}

describe("CraterStrip", () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    // @ts-expect-error restore jsdom default (no matchMedia)
    delete window.matchMedia
  })

  it("moves while active", () => {
    const { container } = render(<CraterStrip active />)
    const before = container.textContent
    act(() => {
      vi.advanceTimersByTime(180)
    })
    expect(container.textContent).not.toBe(before)
  })

  it("stays still under reduced motion", () => {
    mockReducedMotion(true)
    const { container } = render(<CraterStrip active />)
    const before = container.textContent
    act(() => {
      vi.advanceTimersByTime(1000)
    })
    expect(container.textContent).toBe(before)
  })

  it("renders nothing when inactive", () => {
    const { container } = render(<CraterStrip active={false} />)
    expect(container).toBeEmptyDOMElement()
  })
})
