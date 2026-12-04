import { act, renderHook } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { restoreTestMatchMedia } from "@/test/setup"

import { useCountUp } from "./motion"

function mockReducedMotion(matches: boolean) {
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches,
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  })) as unknown as typeof window.matchMedia
}

describe("useCountUp", () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ["requestAnimationFrame", "cancelAnimationFrame", "performance"] })
    mockReducedMotion(false)
  })
  afterEach(() => {
    vi.useRealTimers()
    restoreTestMatchMedia()
  })

  it("count-up reaches the target", () => {
    const { result } = renderHook(() => useCountUp(120))
    expect(result.current).toBeLessThan(120)
    act(() => {
      vi.advanceTimersByTime(400)
    })
    expect(result.current).toBe(120)
  })

  it("count-up honours reduced motion", () => {
    mockReducedMotion(true)
    const { result } = renderHook(() => useCountUp(120))
    expect(result.current).toBe(120)
  })

  it("count-up restarts from the shown value", () => {
    const { result, rerender } = renderHook(({ n }) => useCountUp(n), { initialProps: { n: 10 } })
    act(() => {
      vi.advanceTimersByTime(400)
    })
    expect(result.current).toBe(10)
    rerender({ n: 20 })
    const seen: number[] = []
    for (let i = 0; i < 25; i++) {
      act(() => {
        vi.advanceTimersByTime(16)
      })
      seen.push(result.current)
    }
    act(() => {
      vi.advanceTimersByTime(400)
    })
    expect(result.current).toBe(20)
    expect(seen.every((v) => v >= 10 && v <= 20)).toBe(true)
  })
})

describe("test setup", () => {
  it("answers reduced motion and nothing else", () => {
    expect(window.matchMedia("(prefers-reduced-motion: reduce)").matches).toBe(true)
    expect(window.matchMedia("(prefers-color-scheme: dark)").matches).toBe(false)
  })

  it("shows a count-up's final value on the first render", () => {
    const { result } = renderHook(() => useCountUp(120))
    expect(result.current).toBe(120)
  })
})
