import * as React from "react"

import { useCountUp } from "@/lib/motion"
import { cn } from "@/lib/utils"

export interface TestBarProps extends React.HTMLAttributes<HTMLDivElement> {
  pass: number
  fail: number
  total: number
}

function percent(value: number, total: number): string {
  return `${Math.max(0, Math.min(100, (value / total) * 100))}%`
}

export function TestBar({ pass, fail, total, className, ...props }: TestBarProps) {
  const shownPass = useCountUp(pass)
  const shownFail = useCountUp(fail)
  const shownTotal = useCountUp(total)
  // Bars mount empty and grow to their share on the next frame; later changes ease in place.
  const [grown, setGrown] = React.useState(false)
  React.useEffect(() => {
    const frame = requestAnimationFrame(() => setGrown(true))
    return () => cancelAnimationFrame(frame)
  }, [])

  if (total <= 0) {
    return <span className="text-muted-foreground">—</span>
  }

  return (
    <div className={cn("flex items-center gap-2", className)} {...props}>
      <div
        aria-label={`${pass} passed, ${fail} failed, ${total} total`}
        className="flex h-1.5 w-20 overflow-hidden rounded-full bg-muted"
        role="img"
      >
        <div
          className="h-full bg-status-success transition-[width] duration-500 ease-out"
          style={{ width: grown ? percent(pass, total) : "0%" }}
        />
        <div
          className="h-full bg-status-failed transition-[width] duration-500 ease-out"
          style={{ width: grown ? percent(fail, total) : "0%" }}
        />
      </div>
      <span className="font-mono text-[11px] text-muted-foreground">
        <span className="text-status-success">{shownPass}</span>
        {fail ? <span className="text-status-failed"> / {shownFail}</span> : null}{" "}
        <span className="text-muted-foreground">· {shownTotal}</span>
      </span>
    </div>
  )
}
