import { useEffect, useState } from "react"

import { usePrefersReducedMotion } from "@/lib/motion"

import { CRATER_ROW, shiftDensity } from "./ascii"

/** One line of crater texture that drifts while a run is live. */
export function CraterStrip({ active }: { active: boolean }) {
  const reduced = usePrefersReducedMotion()
  const [phase, setPhase] = useState(0)
  const animate = active && !reduced

  useEffect(() => {
    if (!animate) return
    const id = window.setInterval(() => setPhase((p) => p + 1), 180)
    return () => window.clearInterval(id)
  }, [animate])

  if (!active) return null
  return (
    <span
      aria-hidden="true"
      data-crater-strip=""
      className="hidden min-w-0 max-w-[160px] select-none overflow-hidden whitespace-pre font-mono text-[8px] leading-none text-muted-foreground md:block"
    >
      {animate ? shiftDensity(CRATER_ROW, phase) : CRATER_ROW}
    </span>
  )
}
