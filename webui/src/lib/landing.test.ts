import { describe, expect, it } from "vitest"

import type { DashboardResponse, WorkspaceSummary } from "@/api/types"
import { detectLandings } from "./landing"

function ws(overrides: Partial<WorkspaceSummary>): WorkspaceSummary {
  return {
    id: "w1", project: "o/w1", container: "sag-w1", stack: "Java · Maven",
    docker: { status: "running", image: "sag/base" }, task: "t",
    build: { state: "success", tool: "Maven", time: "1s", note: "" },
    test: { state: "pass", pass: 10, fail: 0, skip: 0, total: 10 },
    report: "ready", changed: 0, updated: "now", activeSession: null, ...overrides,
  } as WorkspaceSummary
}

function dash(...workspaces: WorkspaceSummary[]): DashboardResponse {
  return { workspaces } as unknown as DashboardResponse
}

const success = {
  verdict: "success",
  ciCommand: { status: "passed", headline: "1 of 1 steps passed" },
  task: { status: "complete", completed: 1, required: 1 },
  tests: { executed: 10, passed: 10, failed: 0, errors: 0, skipped: 0 },
  ci: { status: "compared" },
} as unknown as WorkspaceSummary["result"]

const live = (extra: Partial<WorkspaceSummary> = {}) => ws({ activeSession: "s1", ...extra })

describe("detectLandings", () => {
  it("never-live success does not land", () => {
    const out = detectLandings(dash(ws({ result: success })), new Set())
    expect(out.landed).toEqual([])
  })

  it("live then success lands", () => {
    const a = detectLandings(dash(live()), new Set())
    expect(a.seenLive.has("w1")).toBe(true)
    const b = detectLandings(dash(ws({ result: success })), a.seenLive)
    expect(b.landed).toEqual(["w1"])
    expect(b.seenLive.has("w1")).toBe(false)
  })

  it("waits for the result card", () => {
    const a = detectLandings(dash(live()), new Set())
    const b = detectLandings(dash(ws({ result: null })), a.seenLive)
    expect(b.landed).toEqual([])
    expect(b.seenLive.has("w1")).toBe(true)
    const c = detectLandings(dash(ws({ result: success })), b.seenLive)
    expect(c.landed).toEqual(["w1"])
  })

  it("does not celebrate a run that needs attention", () => {
    const a = detectLandings(dash(live()), new Set())
    const red = { ...success, tests: { executed: 10, passed: 9, failed: 1, errors: 0, skipped: 0 } } as WorkspaceSummary["result"]
    const b = detectLandings(dash(ws({ result: red })), a.seenLive)
    expect(b.landed).toEqual([])
    expect(b.seenLive.has("w1")).toBe(false)
  })

  it("lands once", () => {
    const a = detectLandings(dash(live()), new Set())
    const next = dash(ws({ result: success }))
    const b = detectLandings(next, a.seenLive)
    expect(detectLandings(next, b.seenLive).landed).toEqual([])
  })
})
