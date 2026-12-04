import type { DashboardResponse } from "@/api/types"
import { needsAttention } from "@/pages/dashboardAttention"

/** Which workspaces just finished green after being watched live. Only a run
 *  seen with an active session can land, so a page opened on a finished run
 *  stays quiet. `seenLive` is the caller's memory between polls. */
export function detectLandings(
  next: DashboardResponse,
  seenLive: ReadonlySet<string>,
): { landed: string[]; seenLive: Set<string> } {
  const seen = new Set(seenLive)
  const landed: string[] = []
  for (const w of next.workspaces) {
    if (w.activeSession) {
      seen.add(w.id)
      continue
    }
    if (!seen.has(w.id)) continue
    if (!w.result) continue
    if (w.result.verdict === "success" && !needsAttention(w)) landed.push(w.id)
    seen.delete(w.id)
  }
  return { landed, seenLive: seen }
}
