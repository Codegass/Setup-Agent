import cliFigure from "@/assets/brand/cli-figure.txt?raw"
import craterAscii from "@/assets/brand/crater-ascii.txt?raw"

export const DENSITY = " .:-=+*#%@"

function trimBlankEnds(lines: string[]): string[] {
  let start = 0
  let end = lines.length
  while (start < end && lines[start].trim() === "") start += 1
  while (end > start && lines[end - 1].trim() === "") end -= 1
  return lines.slice(start, end)
}

export const CLI_FIGURE_LINES: string[] = trimBlankEnds(cliFigure.split(/\r?\n/))

function inkCount(line: string): number {
  return line.replace(/\s/g, "").length
}

export const CRATER_ROW: string = craterAscii
  .split(/\r?\n/)
  .reduce((best, line) => (inkCount(line) > inkCount(best) ? line : best), "")

/** Moves each ramp character up or down one step in a repeating three-step wave. */
export function shiftDensity(line: string, phase: number): string {
  let out = ""
  for (let i = 0; i < line.length; i += 1) {
    const ch = line[i]
    const at = DENSITY.indexOf(ch)
    if (at <= 0) {
      out += ch
      continue
    }
    const step = ((((phase + i) % 3) + 3) % 3) - 1
    out += DENSITY[Math.min(9, Math.max(1, at + step))]
  }
  return out
}
