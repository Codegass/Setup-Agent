import { beforeEach, describe, expect, it } from "vitest"
import { detectLandings } from "@/lib/landing"
import { nextMockDashboard, resetMock } from "./mockDashboard"

const ws = (d: ReturnType<typeof nextMockDashboard>, id: string) =>
  d.workspaces.find((w) => w.id === id)!

describe("mock dashboard", () => {
  beforeEach(() => resetMock())

  it("keeps mock-landing live for three polls, then finishes it green", () => {
    const polls = Array.from({ length: 5 }, () => nextMockDashboard())
    expect(polls.slice(0, 3).every((d) => ws(d, "mock-landing").activeSession)).toBe(true)
    expect(ws(polls[3], "mock-landing").activeSession).toBeNull()
    expect(ws(polls[3], "mock-landing").result?.verdict).toBe("success")
  })

  it("lands mock-landing exactly at the fourth poll", () => {
    let seen = new Set<string>()
    const landings: string[][] = []
    for (let i = 0; i < 6; i++) {
      const r = detectLandings(nextMockDashboard(), seen)
      seen = r.seenLive
      landings.push(r.landed)
    }
    expect(landings.map((l) => l.join(","))).toEqual(["", "", "", "mock-landing", "", ""])
  })

  it("never lands the failed or attention workspaces; shapes the five rows", () => {
    let seen = new Set<string>()
    for (let i = 0; i < 6; i++) {
      const d = nextMockDashboard()
      const r = detectLandings(d, seen)
      seen = r.seenLive
      expect(r.landed).not.toContain("mock-failed")
      expect(r.landed).not.toContain("mock-attention")
      expect(d.workspaces.map((w) => w.id)).toEqual([
        "mock-landing", "mock-failed", "mock-attention", "mock-running", "mock-empty",
      ])
      expect(d.workspaces.every((w) => !w.latestSession)).toBe(true)
      expect(ws(d, "mock-running").activeSession).toBeTruthy()
      expect(ws(d, "mock-attention").result?.tests?.failed).toBe(2)
      expect(ws(d, "mock-failed").result?.verdict).toBe("failed")
    }
  })
})
