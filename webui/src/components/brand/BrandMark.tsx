/** Moonstep mark, SAG wordmark and the Workbench label for the nav bar. */
export function BrandMark({ dark }: { dark: boolean }) {
  return (
    <div className="flex shrink-0 items-center gap-2">
      <img alt="" className="h-6 w-6 shrink-0" height={24} src="/brand/mark-small.svg" width={24} />
      <img
        alt="SAG"
        className="h-4 w-auto shrink-0"
        height={16}
        src={dark ? "/brand/wordmark-reverse.svg" : "/brand/wordmark.svg"}
      />
      <span aria-hidden="true" className="h-4 w-px bg-border" />
      <span className="font-mono text-[11px] uppercase tracking-[0.14em] text-muted-foreground">
        WORKBENCH
      </span>
    </div>
  )
}
