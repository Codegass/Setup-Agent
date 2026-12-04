import type {
  DashboardResponse,
  SystemSummary,
  TestSummary,
  WorkspaceResult,
  WorkspaceSummary,
} from "@/api/types"

/** Dev only: `/?mock` swaps the API for five scripted workspaces so every brand
 *  moment (loading figure, crater line, landing sweep, the two reds) can be seen
 *  without a backend. Production builds fold `import.meta.env.DEV` to false at
 *  the call site in client.ts, so none of this ships. */
export function mockEnabled(): boolean {
  return import.meta.env.DEV && new URLSearchParams(location.search).has("mock")
}

let step = 0

export function resetMock(): void {
  step = 0
}

const LIVE_POLLS = 3

function tests(pass: number, fail: number): TestSummary {
  return { state: fail ? "failed" : "success", pass, fail, skip: 0, total: pass + fail }
}

function workspace(
  id: string,
  over: Partial<WorkspaceSummary> & { result?: WorkspaceResult | null },
): WorkspaceSummary {
  const docker = { status: "running" }
  return {
    id,
    project: id,
    container: `sag-${id}`,
    stack: "maven",
    docker,
    task: "build and test",
    build: { state: "success", tool: "mvn", time: "1m", note: "" },
    test: tests(12, 0),
    report: "none",
    changed: 0,
    activeSession: null,
    updated: "just now",
    ...over,
  }
}

const green: WorkspaceResult = {
  verdict: "success",
  ciCommand: { status: "passed", headline: "3 of 3 steps passed" },
  task: { status: "complete", completed: 3, required: 3 },
  tests: { executed: 12, passed: 12, failed: 0, errors: 0, skipped: 0 },
  ci: { status: "compared" },
}

export function nextMockDashboard(): DashboardResponse {
  const poll = step++
  const landingLive = poll < LIVE_POLLS
  return {
    docker: { status: "running" },
    workspaces: [
      workspace("mock-landing", {
        activeSession: landingLive ? "mock-s1" : null,
        result: landingLive ? null : green,
      }),
      workspace("mock-failed", {
        build: { state: "failure", tool: "mvn", time: "40s", note: "" },
        test: tests(0, 0),
        result: {
          verdict: "failed",
          ciCommand: { status: "failed", headline: "1 of 3 steps passed" },
          task: { status: "incomplete", completed: 1, required: 3 },
          tests: null,
          ci: { status: "not compared" },
        },
      }),
      workspace("mock-attention", {
        test: tests(10, 2),
        result: {
          ...green,
          tests: { executed: 12, passed: 10, failed: 2, errors: 0, skipped: 0 },
        },
      }),
      workspace("mock-running", { activeSession: "mock-s4", result: null }),
      workspace("mock-empty", {
        docker: { status: "created" },
        build: "none",
        test: { state: "none", pass: 0, fail: 0, skip: 0, total: 0 },
        result: null,
      }),
    ],
  }
}

export function mockSystem(): SystemSummary {
  return {
    dockerDiskUsed: 12.4e9,
    dockerReclaimable: 3.1e9,
    memUsed: 6.2e9,
    memTotal: 16e9,
    cpuLoad: 0.42,
  }
}
