import { useEffect, useState } from "react"

import { usePrefersReducedMotion } from "@/lib/motion"

/** Draws the figure top to bottom while the first dashboard fetch is in flight. */
export function FigureDraw({ lines, durationMs = 1200 }: { lines: string[]; durationMs?: number }) {
  const reduced = usePrefersReducedMotion()
  const total = lines.length
  const [shown, setShown] = useState(0)

  useEffect(() => {
    if (reduced) return
    const stepMs = 30
    let elapsed = 0
    const id = setInterval(() => {
      elapsed += stepMs
      const t = Math.min(1, elapsed / durationMs)
      setShown(Math.round(total * t))
      if (t >= 1) clearInterval(id)
    }, stepMs)
    return () => clearInterval(id)
  }, [reduced, durationMs, total])

  const count = reduced ? total : shown
  // Undrawn rows stay as empty lines so the block never changes height.
  const text = lines.map((line, i) => (i < count ? line : "")).join("\n")

  return (
    <div className="flex h-full w-full items-center justify-center overflow-hidden p-6" role="status">
      <span className="sr-only">Loading workspaces…</span>
      <pre
        aria-hidden="true"
        className="m-0 font-mono text-[8px] leading-[1.1] text-muted-foreground"
      >
        {text}
      </pre>
    </div>
  )
}
