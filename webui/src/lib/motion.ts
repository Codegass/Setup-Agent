import { useEffect, useRef, useState } from "react"

const REDUCED_MOTION_QUERY = "(prefers-reduced-motion: reduce)"

function reducedMotionNow(): boolean {
  if (typeof window === "undefined" || typeof window.matchMedia !== "function") return false
  return window.matchMedia(REDUCED_MOTION_QUERY).matches
}

/** True when the user asked the OS for reduced motion. False where matchMedia is missing (jsdom). */
export function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState<boolean>(reducedMotionNow)

  useEffect(() => {
    if (typeof window === "undefined" || typeof window.matchMedia !== "function") return
    const query = window.matchMedia(REDUCED_MOTION_QUERY)
    const onChange = (event: MediaQueryListEvent) => setReduced(event.matches)
    setReduced(query.matches)
    query.addEventListener?.("change", onChange)
    return () => query.removeEventListener?.("change", onChange)
  }, [])

  return reduced
}

/** Eases an integer from 0 (first mount) or from the value currently shown up to `target`. */
export function useCountUp(target: number, durationMs = 400): number {
  const reduced = usePrefersReducedMotion()
  const [shown, setShown] = useState(0)
  const shownRef = useRef(0)

  useEffect(() => {
    if (reduced) return
    const from = shownRef.current
    if (from === target) return
    const start = performance.now()
    let frame = 0
    const tick = (now: number) => {
      const t = Math.min(1, Math.max(0, (now - start) / durationMs))
      const eased = 1 - (1 - t) * (1 - t) * (1 - t)
      const value = t >= 1 ? target : Math.round(from + (target - from) * eased)
      shownRef.current = value
      setShown(value)
      if (t < 1) frame = requestAnimationFrame(tick)
    }
    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [target, durationMs, reduced])

  return reduced ? target : shown
}
