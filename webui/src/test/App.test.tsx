import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react"
import { afterEach, describe, expect, it, vi } from "vitest"

import type { ExecutionSessionDetail, ResultCard } from "@/api/types"

import { App } from "../App"

vi.mock("@/components/terminal/TerminalPanel", () => ({
  TerminalPanel: ({ workspaceId }: { workspaceId: string }) => (
    <div aria-label="Workspace terminal">Terminal for {workspaceId}</div>
  ),
}))

const dashboard = {
  docker: { status: "connected", version: "27.1.1" },
  workspaces: [
    {
      id: "sag-commons-cli",
      project: "apache/commons-cli",
      container: "sag-commons-cli",
      stack: "Java · Maven",
      docker: { status: "running" },
      task: "Build project and run full test suite",
      build: { state: "success", tool: "Maven", time: "47.2s", note: "" },
      test: { state: "partial", pass: 312, fail: 8, skip: 0, total: 320 },
      report: "ready",
      changed: 7,
      activeSession: "CC-3",
      latestSession: "CC-3",
      updated: "just now",
    },
  ],
}

const jsonResponse = (payload: unknown) =>
  new Response(JSON.stringify(payload), {
    headers: { "Content-Type": "application/json" },
    status: 200,
  })

/** A result card the way `build_result_card` emits one: the seven rows, in
 *  order, each stating the run's own words. The tests that follow a refetch key
 *  off the Run row's detail (the run's phase and turn counts), and read this
 *  run's tests off the Official CI row's detail. */
const resultCard = (
  runCounts: string,
  thisRun = "this run: 1/1 modules built · 320 executed · 312 passed · 8 failed · 0 errors · 0 skipped",
): ResultCard => ({
  schemaVersion: 1,
  runId: "CC-3",
  verdict: "partial",
  verdictSource: "snapshot",
  rows: [
    {
      key: "ci_command",
      label: "CI command",
      status: "not supplied",
      tone: "neutral",
      headline: "no pinned CI command; the build and tests below are what the run did",
    },
    {
      key: "official_ci",
      label: "Official CI",
      status: "not compared",
      tone: "attention",
      headline: "official CI numbers not available: no official CI record was supplied for this run",
      detail: thisRun,
    },
    {
      key: "unconfirmed",
      label: "Not confirmed by SAG",
      status: "none",
      tone: "success",
      headline: "SAG confirmed each of the above from its own records.",
    },
    {
      key: "run",
      label: "Run",
      status: "ended normally",
      tone: "success",
      headline: "ended normally",
      detail: runCounts,
    },
    {
      key: "summary",
      label: "Summary",
      status: "partial",
      tone: "attention",
      headline: "derived from the lines above",
    },
    { key: "coverage", label: "Coverage", status: "not collected", tone: "neutral", headline: "not collected" },
    { key: "report", label: "Report", status: "delivered", tone: "neutral", headline: "setup-report.md" },
  ],
  stats: {},
  attention: [],
  notes: [],
})

const sessionDetail: ExecutionSessionDetail = {
  id: "CC-3",
  workspace: "sag-commons-cli",
  title: "Build project and execute full test suite",
  status: "running",
  entry: "CLI",
  start: "02:14:08",
  duration: "running · 2m 11s",
  outcome: "Build succeeds and tests are partial.",
  resultCard: resultCard("3/5 phases · 21 turns"),
  build: { state: "success", tool: "Maven", time: "47.2s", note: "clean package" },
  test: { state: "partial", pass: 312, fail: 8, skip: 0, total: 320 },
  report: "ready",
  reportDoc: {
    title: "setup-report.md",
    generated: "now",
    blocks: [{ type: "p", text: "Project builds." }],
  },
  evidence: [
    {
      source: "Test validator",
      status: "partial",
      counts: "312 / 320",
      time: "02:16",
      summary: "8 failed",
      records: [],
    },
  ],
  context: null,
  logs: ["BUILD SUCCESS"],
}

const emptyLaunchQueue = {
  default_concurrency: 4,
  summary: { queued: 0, launching: 0, running: 0, completed: 0, failed: 0 },
  batches: [],
}

describe("App", () => {
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it("fetches and renders dashboard data after loading", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input)
      if (url === "/api/project-launches") return Promise.resolve(jsonResponse(emptyLaunchQueue))
      if (url.startsWith("/api/sessions/")) return Promise.resolve(jsonResponse(sessionDetail))
      return Promise.resolve(jsonResponse(dashboard))
    })

    render(<App />)

    expect(screen.getByRole("status", { name: /loading workspaces/i })).toBeInTheDocument()
    expect(
      (await screen.findAllByRole("button", { name: /apache\/commons-cli/i })).length,
    ).toBeGreaterThan(0)
    // The docker label lives in the rail header as "docker {version}".
    expect(screen.getByText(/docker 27\.1\.1/i)).toBeInTheDocument()
  })

  it("yields to the dashboard as soon as it arrives", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input)
      if (url === "/api/project-launches") return Promise.resolve(jsonResponse(emptyLaunchQueue))
      if (url.startsWith("/api/sessions/")) return Promise.resolve(jsonResponse(sessionDetail))
      return Promise.resolve(jsonResponse(dashboard))
    })

    const { container } = render(<App />)
    expect(container.querySelector("main pre[aria-hidden]")).not.toBeNull()

    expect(
      (await screen.findAllByRole("button", { name: /apache\/commons-cli/i })).length,
    ).toBeGreaterThan(0)
    expect(container.querySelector("main pre[aria-hidden]")).toBeNull()
  })

  it("exposes a workspace-rail toggle that opens and closes the drawer", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input)
      if (url === "/api/project-launches") return Promise.resolve(jsonResponse(emptyLaunchQueue))
      if (url.startsWith("/api/sessions/")) return Promise.resolve(jsonResponse(sessionDetail))
      return Promise.resolve(jsonResponse(dashboard))
    })

    render(<App />)

    const toggle = await screen.findByRole("button", { name: /workspaces menu/i })
    expect(toggle).toHaveAttribute("aria-expanded", "false")
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute("aria-expanded", "true")
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute("aria-expanded", "false")
  })

  it("does not block the UI while a delete is in flight", async () => {
    let deleteCalls = 0
    vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = String(input)
      if (url === "/api/project-launches") return Promise.resolve(jsonResponse(emptyLaunchQueue))
      if (url.startsWith("/api/sessions/")) return Promise.resolve(jsonResponse(sessionDetail))
      if (init?.method === "DELETE") {
        deleteCalls++
        return new Promise(() => {}) // never resolves — proves the UI doesn't await it
      }
      return Promise.resolve(jsonResponse(dashboard))
    })

    render(<App />)
    fireEvent.click(await screen.findByRole("button", { name: /more/i }))
    fireEvent.click(await screen.findByRole("menuitem", { name: /delete/i }))
    fireEvent.click(await screen.findByRole("button", { name: /^Delete workspace$/i }))
    await waitFor(() => expect(deleteCalls).toBe(1))
    // Dialog closed immediately despite the DELETE never resolving (non-blocking).
    expect(screen.queryByRole("dialog", { name: /delete workspace/i })).not.toBeInTheDocument()
  })

  it("shows an unavailable state when dashboard fetch fails", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new Error("network down"))

    render(<App />)

    expect(await screen.findByText("Dashboard unavailable")).toBeInTheDocument()
    expect(screen.getByText("Error: network down")).toBeInTheDocument()
  })

  it("keeps stale dashboard data visible when refresh fails", async () => {
    let dashboardCalls = 0
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input)
      if (url === "/api/workspaces") {
        dashboardCalls++
        if (dashboardCalls === 1) return Promise.resolve(jsonResponse(dashboard))
        return Promise.reject(new Error("refresh down"))
      }
      // Auxiliary launch-queue polls are swallowed by the app.
      return Promise.reject(new Error(`unexpected fetch: ${url}`))
    })

    render(<App />)

    expect(
      (await screen.findAllByRole("button", { name: /apache\/commons-cli/i })).length,
    ).toBeGreaterThan(0)

    // The next (silent) poll fails; the rail keeps its stale rows and the footer
    // surfaces a quiet "couldn't refresh" stamp instead of a loud banner. The
    // dashboard poll runs on a 5s interval, so allow more than one cycle.
    expect(await screen.findByText(/couldn't refresh/i, undefined, { timeout: 7000 })).toBeInTheDocument()
    expect(
      screen.getAllByRole("button", { name: /apache\/commons-cli/i }).length,
    ).toBeGreaterThan(0)
    expect(screen.queryByText("Dashboard unavailable")).not.toBeInTheDocument()
  }, 10000)

  it("opens the detail pane, submits a workspace task, and renders facet sections", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input)

      if (url === "/api/workspaces") {
        return Promise.resolve(jsonResponse(dashboard))
      }

      if (url === "/api/sessions/CC-3") {
        return Promise.resolve(jsonResponse(sessionDetail))
      }

      if (url === "/api/workspaces/sag-commons-cli/tasks") {
        return Promise.resolve(
          jsonResponse({
            workspace_id: "sag-commons-cli",
            session_id: "CC-4",
            source_session: null,
            status: "queued",
          }),
        )
      }

      return Promise.reject(new Error(`unexpected fetch: ${url}`))
    })

    render(<App />)

    fireEvent.click(
      (await screen.findAllByRole("button", {
        name: /apache\/commons-cli/i,
      }))[0],
    )

    // Master-detail: header heading + result band + tab nav.
    expect(await screen.findByRole("heading", { name: "apache/commons-cli" })).toBeInTheDocument()
    expect(screen.getByRole("navigation", { name: /detail tabs/i })).toBeInTheDocument()
    // The result band states every row of the card the API served. This run's
    // tests are read inside the band's Official CI row, so the query says which
    // surface it found them on.
    expect(screen.getByText("3/5 phases · 21 turns")).toBeInTheDocument()
    const bandTests = document.querySelector('[data-row="official_ci"]') as HTMLElement
    expect(bandTests).not.toBeNull()
    expect(
      within(bandTests).getByText(
        "this run: 1/1 modules built · 320 executed · 312 passed · 8 failed · 0 errors · 0 skipped",
      ),
    ).toBeInTheDocument()
    // The Report tab swaps in the report document body.
    fireEvent.click(screen.getByRole("button", { name: /^Report/ }))
    expect(screen.getByText("Project builds.")).toBeInTheDocument()

    fireEvent.click(screen.getByRole("button", { name: "New task" }))
    expect(screen.getByRole("dialog", { name: /new task/i })).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText("Task description"), {
      target: { value: "Fix HelpFormatter line wrapping" },
    })
    fireEvent.click(screen.getByRole("button", { name: /submit task/i }))

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/workspaces/sag-commons-cli/tasks",
        expect.objectContaining({
          body: JSON.stringify({
            task: "Fix HelpFormatter line wrapping",
            source_session: "CC-3",
          }),
          method: "POST",
        }),
      )
    })
  })

  it("refreshes dashboard after submitting a workspace task", async () => {
    const initialDashboard = {
      ...dashboard,
      workspaces: [
        {
          ...dashboard.workspaces[0],
          task: "Build project and run full test suite",
          activeSession: "CC-3",
          latestSession: "CC-3",
        },
      ],
    }
    const refreshedDashboard = {
      ...dashboard,
      workspaces: [
        {
          ...dashboard.workspaces[0],
          task: "Give me a report of all tests",
          activeSession: "UI-12345678",
          latestSession: "UI-12345678",
          updated: "2026-06-06T21:13:38",
        },
      ],
    }
    const uiSessionDetail: ExecutionSessionDetail = {
      ...sessionDetail,
      id: "UI-12345678",
      title: "Give me a report of all tests",
      status: "running",
      entry: "Web UI",
      outcome: "Task is running.",
      resultCard: resultCard("1/5 phases · 4 turns"),
    }
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input)

      if (url === "/api/workspaces") {
        const workspaceCalls = fetchSpy.mock.calls.filter(
          ([calledInput]) => String(calledInput) === "/api/workspaces",
        )
        return Promise.resolve(
          jsonResponse(workspaceCalls.length === 1 ? initialDashboard : refreshedDashboard),
        )
      }

      if (url === "/api/workspaces/sag-commons-cli/tasks") {
        return Promise.resolve(
          jsonResponse({
            workspace_id: "sag-commons-cli",
            session_id: "UI-12345678",
            source_session: null,
            status: "queued",
          }),
        )
      }

      if (url === "/api/sessions/CC-3") {
        return Promise.resolve(jsonResponse(sessionDetail))
      }

      if (url === "/api/sessions/UI-12345678") {
        return Promise.resolve(jsonResponse(uiSessionDetail))
      }

      return Promise.reject(new Error(`unexpected fetch: ${url}`))
    })

    render(<App />)

    fireEvent.click(
      (await screen.findAllByRole("button", {
        name: /open workspace apache\/commons-cli/i,
      }))[0],
    )
    fireEvent.click(await screen.findByRole("button", { name: "New task" }))
    fireEvent.change(screen.getByLabelText("Task description"), {
      target: { value: "Give me a report of all tests" },
    })
    fireEvent.click(screen.getByRole("button", { name: /submit task/i }))

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        "/api/workspaces/sag-commons-cli/tasks",
        expect.objectContaining({ method: "POST" }),
      )
    })
    await waitFor(() => {
      const dashboardFetches = fetchSpy.mock.calls.filter(
        ([input]) => String(input) === "/api/workspaces",
      )
      expect(dashboardFetches).toHaveLength(2)
    })

    // The refreshed dashboard moves the latest session to UI-12345678; the
    // detail pane follows the workspace's latest session and renders its result.
    expect(await screen.findByText("1/5 phases · 4 turns")).toBeInTheDocument()
  })

  it("lists completed setup sessions alongside active workspace tasks", async () => {
    const mixedDashboard = {
      ...dashboard,
      workspaces: [
        {
          ...dashboard.workspaces[0],
          task: "Run formatter tests",
          activeSession: "UI-12345678",
          latestSession: "UI-12345678",
          sessions: [
            {
              id: "SETUP-20260606-213241",
              workspace: "sag-commons-cli",
              title: "Setup and configure the commons-cli project to be runnable",
              status: "completed",
              entry: "CLI",
              start: "2026-06-06T21:32:41",
              finish: "2026-06-06T21:35:09",
              duration: "2m 28s",
              build: "success",
              test: { state: "success", pass: 420, fail: 0, skip: 10, total: 430 },
              report: "ready",
              files: 6,
              evidence: 7,
            },
            {
              id: "UI-12345678",
              workspace: "sag-commons-cli",
              title: "Run formatter tests",
              status: "running",
              entry: "Web UI",
              start: "2026-06-06T21:48:30",
              finish: null,
              duration: "running",
              build: "none",
              test: { state: "none", pass: 0, fail: 0, skip: 0, total: 0 },
              report: "none",
              files: 0,
              evidence: 1,
            },
          ],
        },
      ],
    }
    const uiSessionDetail: ExecutionSessionDetail = {
      ...sessionDetail,
      id: "UI-12345678",
      title: "Run formatter tests",
      status: "running",
      entry: "Web UI",
      outcome: "Task is running.",
      resultCard: resultCard("1/5 phases · 4 turns"),
    }

    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input)

      if (url === "/api/workspaces") {
        return Promise.resolve(jsonResponse(mixedDashboard))
      }

      if (url === "/api/sessions/UI-12345678") {
        return Promise.resolve(jsonResponse(uiSessionDetail))
      }

      return Promise.reject(new Error(`unexpected fetch: ${url}`))
    })

    render(<App />)

    fireEvent.click(
      (await screen.findAllByRole("button", {
        name: /open workspace apache\/commons-cli/i,
      }))[0],
    )

    // The detail header's overflow menu lists every session.
    fireEvent.click(await screen.findByRole("button", { name: /more/i }))
    expect(await screen.findByRole("menuitemradio", { name: /SETUP-20260606-213241/ })).toBeInTheDocument()
    expect(screen.getByRole("menuitemradio", { name: /Setup and configure the commons-cli project to be runnable/ })).toBeInTheDocument()
    expect(screen.getByRole("menuitemradio", { name: /UI-12345678/ })).toBeInTheDocument()
    expect(screen.getByRole("menuitemradio", { name: /Run formatter tests/ })).toBeInTheDocument()
  })

  it("polls open running session details and renders fresh status", async () => {
    const updatedSessionDetail: ExecutionSessionDetail = {
      ...sessionDetail,
      status: "completed",
      duration: "2m 45s",
      outcome: "Setup completed after polling.",
      resultCard: resultCard(
        "5/5 phases · 33 turns",
        "this run: 1/1 modules built · 430 executed · 430 passed · 0 failed · 0 errors · 0 skipped",
      ),
      test: { state: "success", pass: 430, fail: 0, skip: 0, total: 430 },
    }
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input)

      if (url === "/api/workspaces") {
        return Promise.resolve(jsonResponse(dashboard))
      }

      if (url === "/api/sessions/CC-3") {
        const sessionFetches = fetchSpy.mock.calls.filter(
          ([calledInput]) => String(calledInput) === "/api/sessions/CC-3",
        )
        // First fetch is the mount load (running); the first poll returns the
        // completed detail. The merged detail pane fetches once on open, so the
        // running snapshot is served only to the initial request.
        return Promise.resolve(
          jsonResponse(sessionFetches.length <= 1 ? sessionDetail : updatedSessionDetail),
        )
      }

      return Promise.reject(new Error(`unexpected fetch: ${url}`))
    })

    render(<App />)

    fireEvent.click(
      (await screen.findAllByRole("button", {
        name: /open workspace apache\/commons-cli/i,
      }))[0],
    )

    expect(await screen.findByText("3/5 phases · 21 turns")).toBeInTheDocument()

    await new Promise((resolve) => setTimeout(resolve, 3200))

    expect(await screen.findByText("5/5 phases · 33 turns")).toBeInTheDocument()
    // The Tests tab states the freshly polled card's own Official CI line — the
    // same string the band above it states, not a second reading of the counts.
    fireEvent.click(screen.getByRole("button", { name: /^Tests/ }))
    expect(
      screen.getAllByText(
        "this run: 1/1 modules built · 430 executed · 430 passed · 0 failed · 0 errors · 0 skipped",
      ).length,
    ).toBe(2)
  }, 8000)

  it("refreshes completed session details when late metrics arrive", async () => {
    const completed = {
      ...sessionDetail,
      status: "completed",
      outcome: "Metrics are still being mirrored.",
      resultCard: resultCard("4/5 phases · 28 turns"),
      test: { state: "success", pass: 4722, fail: 0, errors: 0, skip: 0, total: 4722 },
    }
    const refreshed = {
      ...completed,
      outcome: "Late report metrics are now available.",
      resultCard: resultCard("5/5 phases · 30 turns"),
    }
    let sessionFetches = 0
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input)
      if (url === "/api/project-launches") return Promise.resolve(jsonResponse(emptyLaunchQueue))
      if (url === "/api/workspaces") return Promise.resolve(jsonResponse(dashboard))
      if (url === "/api/system") return Promise.resolve(jsonResponse({}))
      if (url === "/api/sessions/CC-3") {
        sessionFetches += 1
        return Promise.resolve(jsonResponse(sessionFetches === 1 ? completed : refreshed))
      }
      return Promise.reject(new Error(`unexpected fetch: ${url}`))
    })

    render(<App />)
    fireEvent.click((await screen.findAllByRole("button", { name: /open workspace apache\/commons-cli/i }))[0])
    expect(await screen.findByText("4/5 phases · 28 turns")).toBeInTheDocument()

    await new Promise((resolve) => setTimeout(resolve, 5200))

    expect(await screen.findByText("5/5 phases · 30 turns")).toBeInTheDocument()
  }, 9000)

  it("does not mount the terminal panel when the workspace container is not running", async () => {
    const stoppedDashboard = {
      ...dashboard,
      workspaces: [
        {
          ...dashboard.workspaces[0],
          docker: { status: "exited" },
        },
      ],
    }
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input)

      if (url === "/api/project-launches") {
        return Promise.resolve(jsonResponse(emptyLaunchQueue))
      }

      if (url === "/api/sessions/CC-3") {
        return Promise.resolve(jsonResponse(sessionDetail))
      }

      return Promise.resolve(jsonResponse(stoppedDashboard))
    })

    render(<App />)

    fireEvent.click(
      (await screen.findAllByRole("button", {
        name: /open workspace apache\/commons-cli/i,
      }))[0],
    )
    fireEvent.click(await screen.findByRole("button", { name: "Terminal" }))

    expect(
      screen.getByText("Start the workspace container before opening an interactive shell."),
    ).toBeInTheDocument()
    expect(screen.queryByLabelText("Workspace terminal")).not.toBeInTheDocument()
  })

  it("draws the empty states in the display face; only the select prompt carries the figure", async () => {
    const mockWith = (payload: unknown) =>
      vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
        const url = String(input)
        if (url === "/api/project-launches") return Promise.resolve(jsonResponse(emptyLaunchQueue))
        return Promise.resolve(jsonResponse(payload))
      })

    mockWith({ ...dashboard, workspaces: [] })
    const first = render(<App />)
    const title = await screen.findByText("Select a workspace")
    expect(title).toHaveClass("font-display")
    expect(screen.getByText("Pick a workspace from the rail, or launch a new setup.")).toBeInTheDocument()
    const figure = first.container.querySelector('img[src*="figure-"]')
    expect(figure).not.toBeNull()
    expect(figure).toHaveAttribute("alt", "")
    expect(figure?.getAttribute("srcset")).toContain("figure-320.webp 1x, ")
    expect(figure?.getAttribute("srcset")).toContain("figure-640.webp 2x")
    cleanup()
    vi.restoreAllMocks()

    const { latestSession: _l, activeSession: _a, ...bare } = dashboard.workspaces[0]
    mockWith({ ...dashboard, workspaces: [bare] })
    const second = render(<App />)
    const none = await screen.findByText("This workspace has no execution session yet.")
    expect(none).toHaveClass("font-display")
    expect(second.container.querySelector('img[src*="figure-"]')).toBeNull()
  })

  it("deletes a workspace from the detail pane and refetches", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = String(input)
      const method = (init?.method ?? "GET").toUpperCase()

      if (url === "/api/workspaces" && method === "GET") {
        return Promise.resolve(jsonResponse(dashboard))
      }

      if (url === "/api/sessions/CC-3") {
        return Promise.resolve(jsonResponse(sessionDetail))
      }

      if (url === "/api/workspaces/sag-commons-cli" && method === "DELETE") {
        return Promise.resolve(
          jsonResponse({
            workspace_id: "sag-commons-cli",
            container_removed: true,
            queue_items_removed: 1,
            status: "deleted",
          }),
        )
      }

      if (url === "/api/project-launches") {
        return Promise.resolve(jsonResponse(emptyLaunchQueue))
      }

      return Promise.reject(new Error(`unexpected fetch: ${method} ${url}`))
    })

    render(<App />)

    // The rail auto-selects the only workspace; delete from the detail header
    // overflow menu.
    fireEvent.click(await screen.findByRole("button", { name: /more/i }))
    fireEvent.click(await screen.findByRole("menuitem", { name: /delete/i }))

    fireEvent.click(screen.getByRole("button", { name: "Delete workspace" }))

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith("/api/workspaces/sag-commons-cli", {
        method: "DELETE",
      })
    })

    await waitFor(() => {
      const dashboardGets = fetchSpy.mock.calls.filter(
        ([calledInput, calledInit]) =>
          String(calledInput) === "/api/workspaces" &&
          (calledInit?.method ?? "GET").toUpperCase() === "GET",
      )
      expect(dashboardGets.length).toBeGreaterThanOrEqual(2)
    })
  })
})
