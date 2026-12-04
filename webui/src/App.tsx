import { Menu } from "lucide-react"
import { useCallback, useEffect, useRef, useState } from "react"

import {
  deleteWorkspace as deleteWorkspaceRequest,
  fetchDashboard,
  fetchLaunchQueue,
  fetchSession,
  fetchSystem,
  submitProjectBatch,
  submitTask,
} from "@/api/client"
import type {
  DashboardResponse,
  ExecutionSessionDetail,
  LaunchBatchResult,
  LaunchQueueState,
  SubmitTaskResponse,
  SystemSummary,
} from "@/api/types"
import { Button } from "@/components/common/Button"
import { Card } from "@/components/common/Card"
import { isLiveSessionStatus } from "@/components/common/status"
import { NavBar } from "@/components/NavBar"
import { Tooltip } from "@/components/ui/tooltip"
import { FigureDraw } from "@/components/brand/FigureDraw"
import { CLI_FIGURE_LINES } from "@/components/brand/ascii"
import { LaunchSetupsDialog } from "@/components/launch/LaunchSetupsDialog"
import { RailSkeleton } from "@/pages/RailSkeleton"
import { WorkspaceRail } from "@/pages/WorkspaceRail"
import { sortByAttentionFirst } from "@/pages/dashboardAttention"
import { DetailPane } from "@/pages/detail/DetailPane"
import { detectLandings } from "@/lib/landing"
import { DASHBOARD_POLL_MS, SESSION_DETAIL_POLL_MS } from "@/lib/polling"
import { readStored, writeStored } from "@/lib/safeStorage"
import { cn } from "@/lib/utils"

const LAUNCH_HIGHLIGHT_MS = 8000
const LANDING_MS = 1000

export function App() {
  const [dashboard, setDashboard] = useState<DashboardResponse | null>(null)
  const [system, setSystem] = useState<SystemSummary | null>(null)
  const [dashboardError, setDashboardError] = useState<string | null>(null)
  const [routeError, setRouteError] = useState<string | null>(null)
  const [sessionDetails, setSessionDetails] = useState<Record<string, ExecutionSessionDetail>>({})
  const [sessionErrors, setSessionErrors] = useState<Record<string, string>>({})
  const [loading, setLoading] = useState(true)
  const [launchQueue, setLaunchQueue] = useState<LaunchQueueState | null>(null)
  const [launchDialogOpen, setLaunchDialogOpen] = useState(false)
  const [launchNotice, setLaunchNotice] = useState<string | null>(null)
  const [highlightedWorkspaces, setHighlightedWorkspaces] = useState<string[]>([])
  const [landedWorkspaces, setLandedWorkspaces] = useState<string[]>([])
  const seenLive = useRef<ReadonlySet<string>>(new Set())
  const [lastUpdatedAt, setLastUpdatedAt] = useState<number | null>(null)
  const [selectedWorkspaceId, setSelectedWorkspaceId] = useState<string | null>(null)
  const [selectedSessionId, setSelectedSessionIdState] = useState<string | undefined>(undefined)
  const [selectedFacet, setSelectedFacet] = useState<string | undefined>(undefined)
  const [railOpen, setRailOpen] = useState(false)
  const [deletingIds, setDeletingIds] = useState<Set<string>>(new Set())
  const highlightTimers = useRef<number[]>([])

  const [dark, setDark] = useState(() => {
    const saved = readStored("sag.theme")
    if (saved) return saved === "dark"
    return window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false
  })
  useEffect(() => {
    document.documentElement.classList.toggle("dark", dark)
    writeStored("sag.theme", dark ? "dark" : "light")
  }, [dark])

  useEffect(() => {
    let active = true
    const load = () => {
      void fetchSystem()
        .then((s) => active && setSystem(s))
        .catch(() => {})
    }
    load()
    const id = window.setInterval(load, DASHBOARD_POLL_MS)
    return () => {
      active = false
      window.clearInterval(id)
    }
  }, [])

  const loadLaunchQueue = useCallback(async () => {
    try {
      setLaunchQueue(await fetchLaunchQueue())
    } catch {
      // Queue state is auxiliary; dashboard errors are reported separately.
    }
  }, [])

  useEffect(() => {
    return () => {
      highlightTimers.current.forEach((timer) => window.clearTimeout(timer))
    }
  }, [])

  const loadDashboard = useCallback(async (options?: { silent?: boolean }) => {
    if (!options?.silent) {
      setLoading(true)
    }
    setDashboardError(null)

    try {
      const nextDashboard = await fetchDashboard()
      setDashboard(nextDashboard)
      const landings = detectLandings(nextDashboard, seenLive.current)
      seenLive.current = landings.seenLive
      if (landings.landed.length) {
        const ids = landings.landed
        setLandedWorkspaces((current) => [...new Set([...current, ...ids])])
        const timer = window.setTimeout(() => {
          setLandedWorkspaces((current) => current.filter((id) => !ids.includes(id)))
        }, LANDING_MS)
        highlightTimers.current.push(timer)
      }
      setLastUpdatedAt(Date.now())
    } catch (err) {
      setDashboardError(String(err))
    } finally {
      if (!options?.silent) {
        setLoading(false)
      }
    }
  }, [])

  useEffect(() => {
    void loadDashboard()
    void loadLaunchQueue()
  }, [loadDashboard, loadLaunchQueue])

  useEffect(() => {
    const interval = window.setInterval(() => {
      void loadDashboard({ silent: true })
      void loadLaunchQueue()
    }, DASHBOARD_POLL_MS)

    return () => window.clearInterval(interval)
  }, [loadDashboard, loadLaunchQueue])

  const ensureSessionDetail = useCallback(
    async (sessionId: string, options?: { silent?: boolean }) => {
      if (!options?.silent) {
        setRouteError(null)
      }

      try {
        const detail = await fetchSession(sessionId)
        setSessionDetails((current) => ({ ...current, [sessionId]: detail }))
        setSessionErrors((current) => {
          if (!(sessionId in current)) {
            return current
          }
          const next = { ...current }
          delete next[sessionId]
          return next
        })
      } catch (err) {
        setRouteError(String(err))
        setSessionErrors((current) => ({ ...current, [sessionId]: String(err) }))
      }
    },
    [],
  )

  const selectedWorkspace =
    dashboard?.workspaces.find((w) => w.id === selectedWorkspaceId) ?? null
  const sessionId = selectedSessionId ?? selectedWorkspace?.latestSession ?? undefined
  const dashboardReady = dashboard !== null
  const running = dashboard?.workspaces.some((w) => Boolean(w.activeSession)) ?? false
  const selectedSessionStatus = sessionId ? sessionDetails[sessionId]?.status : undefined

  // Auto-select the first attention-first workspace once the dashboard loads.
  // Guard on the resolved workspace (not the raw id) so that if the current
  // selection vanishes out-of-band (deleted via CLI, container pruned, dropped
  // by a background poll), auto-select re-fires instead of leaving a dead id.
  useEffect(() => {
    if (!dashboard || selectedWorkspace) {
      return
    }
    const first = sortByAttentionFirst(dashboard.workspaces)[0]
    setSelectedWorkspaceId(first ? first.id : null)
  }, [dashboard, selectedWorkspace])

  useEffect(() => {
    if (!dashboardReady || !sessionId) {
      return
    }
    void ensureSessionDetail(sessionId)
  }, [dashboardReady, ensureSessionDetail, sessionId])

  useEffect(() => {
    if (!sessionId) {
      return
    }
    // Completed sessions can receive report/metrics mirror files shortly after
    // the terminal status is written. Keep a slower refresh so those late
    // artifacts replace an earlier "Unavailable" without a full page reload.
    const delay = selectedSessionStatus && !isLiveSessionStatus(selectedSessionStatus)
      ? DASHBOARD_POLL_MS
      : SESSION_DETAIL_POLL_MS
    const interval = window.setInterval(() => {
      void ensureSessionDetail(sessionId, { silent: true })
    }, delay)
    return () => window.clearInterval(interval)
  }, [ensureSessionDetail, selectedSessionStatus, sessionId])

  // Esc closes the mobile rail drawer.
  useEffect(() => {
    if (!railOpen) {
      return
    }
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setRailOpen(false)
      }
    }
    window.addEventListener("keydown", onKey)
    return () => window.removeEventListener("keydown", onKey)
  }, [railOpen])

  const selectWorkspace = (id: string) => {
    setSelectedWorkspaceId(id)
    setSelectedSessionIdState(undefined) // fall back to that workspace's latest session
    setSelectedFacet(undefined)
    setRouteError(null)
  }
  const selectSession = (id: string) => setSelectedSessionIdState(id)

  const submitWorkspaceTask = async (
    workspaceId: string,
    task: string,
    sourceSession?: string,
  ): Promise<SubmitTaskResponse> => {
    setRouteError(null)
    const response = await submitTask(workspaceId, task, sourceSession)
    void loadDashboard()
    return response
  }

  const deleteWorkspace = async (workspaceId: string): Promise<void> => {
    // Awaited path, used for the small/fast failed-launch removal. Let errors
    // propagate so the confirm dialog can surface a 409.
    await deleteWorkspaceRequest(workspaceId)
    await loadDashboard()
    await loadLaunchQueue()
  }

  // Non-freezing workspace delete: mark the id "deleting", fire the request in
  // the background, and reconcile via a silent reload. Errors surface as a toast
  // (the dialog has already closed). The row shows an inline "deleting…" state.
  const startDelete = (workspaceId: string) => {
    setDeletingIds((prev) => new Set(prev).add(workspaceId))
    void deleteWorkspaceRequest(workspaceId)
      .then(() => {
        void loadDashboard({ silent: true })
        void loadLaunchQueue()
      })
      .catch((err) => {
        setLaunchNotice(
          `Couldn't delete ${workspaceId}: ${err instanceof Error ? err.message : String(err)}`,
        )
      })
      .finally(() => {
        setDeletingIds((prev) => {
          const next = new Set(prev)
          next.delete(workspaceId)
          return next
        })
      })
  }

  // Delete from the Detail Pane: start the background delete and clear the
  // selection immediately so the pane doesn't dead-end (auto-select picks next).
  const deleteWorkspaceFromDetail = (workspaceId: string): Promise<void> => {
    startDelete(workspaceId)
    setSelectedWorkspaceId(null)
    setSelectedSessionIdState(undefined)
    return Promise.resolve()
  }

  const deleteWorkspaces = (ids: string[]): Promise<void> => {
    ids.forEach(startDelete)
    return Promise.resolve()
  }

  const handleBatchSubmitted = (result: LaunchBatchResult) => {
    setLaunchDialogOpen(false)
    const shownRejections = result.rejected.slice(0, 3).map((row) => row.message)
    const hiddenRejections = result.rejected.length - shownRejections.length
    setLaunchNotice(
      result.rejected.length
        ? `${result.accepted.length} setup${result.accepted.length === 1 ? "" : "s"} launched, ` +
            `${result.rejected.length} rejected: ` +
            shownRejections.join("; ") +
            (hiddenRejections > 0 ? ` and ${hiddenRejections} more` : "")
        : null,
    )

    const ids = result.accepted.map((row) => row.workspace_id)
    if (ids.length) {
      setHighlightedWorkspaces((current) => [...new Set([...current, ...ids])])
      const timer = window.setTimeout(() => {
        setHighlightedWorkspaces((current) => current.filter((id) => !ids.includes(id)))
      }, LAUNCH_HIGHLIGHT_MS)
      highlightTimers.current.push(timer)
    }

    void loadDashboard({ silent: true })
    void loadLaunchQueue()
  }

  return (
    <div className="flex h-screen min-h-0 w-full overflow-hidden bg-background text-foreground">
      {/* Mobile-only backdrop behind the rail drawer. */}
      {railOpen ? (
        <button
          aria-label="Close workspaces menu"
          className="fixed inset-0 z-[var(--z-overlay)] bg-overlay lg:hidden"
          onClick={() => setRailOpen(false)}
          type="button"
        />
      ) : null}

      {loading && !dashboard ? (
        <RailSkeleton className="hidden lg:flex" />
      ) : dashboard ? (
        <WorkspaceRail
          className={cn(
            // Persistent column at lg+, slide-in drawer below lg.
            "fixed inset-y-0 left-0 z-[var(--z-modal)] transition-transform lg:static lg:z-auto lg:translate-x-0",
            railOpen ? "translate-x-0" : "-translate-x-full lg:translate-x-0",
          )}
          data={dashboard}
          deletingIds={deletingIds}
          highlightedWorkspaces={highlightedWorkspaces}
          landedWorkspaces={landedWorkspaces}
          lastUpdatedAt={lastUpdatedAt}
          launchQueue={launchQueue}
          onAfterSelect={() => setRailOpen(false)}
          onDeleteMany={deleteWorkspaces}
          onLaunchSetups={() => setLaunchDialogOpen(true)}
          onRemoveLaunch={deleteWorkspace}
          onSelect={selectWorkspace}
          pollFailed={Boolean(dashboardError)}
          selectedId={selectedWorkspaceId}
        />
      ) : null}

      <main className="flex min-h-0 flex-1 flex-col overflow-hidden bg-card">
        {/* Mobile top bar: opens the workspace rail drawer (hidden at lg+). */}
        <div className="flex items-center gap-2 border-b border-border px-4 py-2 lg:hidden">
          <Tooltip label="Open the workspaces list" side="bottom">
            <button
              aria-controls="workspace-rail"
              aria-expanded={railOpen}
              aria-label="Workspaces menu"
              className="rounded-md border border-border p-1.5 text-muted-foreground hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              onClick={() => setRailOpen((value) => !value)}
              type="button"
            >
              <Menu size={16} />
            </button>
          </Tooltip>
          <span className="truncate font-mono text-[12px] font-semibold text-foreground">
            {selectedWorkspace ? selectedWorkspace.project : "SAG Workbench"}
          </span>
        </div>

        <NavBar dark={dark} running={running} onToggleTheme={() => setDark((v) => !v)} system={system} />

        <div className="min-h-0 flex-1 overflow-hidden">
        {loading && !dashboard ? (
          <FigureDraw lines={CLI_FIGURE_LINES} />
        ) : !dashboard && !loading && dashboardError ? (
          <div className="p-6">
            <Card className="max-w-xl p-5">
              <div className="text-[15px] font-semibold text-foreground">Dashboard unavailable</div>
              <div className="mt-2 font-mono text-[12px] text-status-failed">{dashboardError}</div>
              <Button className="mt-4" onClick={() => void loadDashboard()} type="button" variant="outline">
                Retry
              </Button>
            </Card>
          </div>
        ) : dashboard && selectedWorkspace && sessionId && sessionDetails[sessionId] ? (
          <DetailPane
            key={sessionId}
            detail={sessionDetails[sessionId]}
            landing={landedWorkspaces.includes(selectedWorkspace.id)}
            initialFacet={selectedFacet}
            onDelete={deleteWorkspaceFromDetail}
            onSession={selectSession}
            onSubmitTask={submitWorkspaceTask}
            sessionId={sessionId}
            workspace={selectedWorkspace}
          />
        ) : dashboard && selectedWorkspace && sessionId && sessionErrors[sessionId] ? (
          <div className="p-6">
            <Card className="max-w-xl p-5">
              <div className="text-[15px] font-semibold text-foreground">Session {sessionId} unavailable</div>
              <div className="mt-2 font-mono text-[12px] text-status-failed">{sessionErrors[sessionId]}</div>
              <Button className="mt-4" onClick={() => void ensureSessionDetail(sessionId)} type="button" variant="outline">
                Retry
              </Button>
            </Card>
          </div>
        ) : dashboard && selectedWorkspace ? (
          sessionId ? (
            <div className="p-6 font-mono text-[13px] text-muted-foreground">
              {`Loading session ${sessionId}…`}
            </div>
          ) : (
            <div className="flex h-full items-center justify-center p-6 text-center">
              <div className="font-display text-[17px] text-foreground">This workspace has no execution session yet.</div>
            </div>
          )
        ) : dashboard ? (
          <div className="flex h-full items-center justify-center p-6 text-center">
            <div className="flex flex-col items-center">
              <img
                alt=""
                className="mb-4 w-[160px]"
                height={160}
                loading="lazy"
                src="/brand/figure-320.webp"
                srcSet="/brand/figure-320.webp 1x, /brand/figure-640.webp 2x"
                width={160}
              />
              <div className="font-display text-[17px] text-foreground">Select a workspace</div>
              <p className="mt-1 text-[13px] text-muted-foreground">Pick a workspace from the rail, or launch a new setup.</p>
            </div>
          </div>
        ) : null}
        </div>
      </main>

      {launchNotice ? (
        <div className="fixed bottom-4 left-1/2 z-[var(--z-modal)] -translate-x-1/2">
          <Card className="flex items-center gap-3 border-status-running-border bg-status-running-soft px-4 py-3 text-[13px] shadow-lg backdrop-blur">
            <span className="text-status-running">{launchNotice}</span>
            <Button onClick={() => setLaunchNotice(null)} type="button" variant="outline">Dismiss</Button>
          </Card>
        </div>
      ) : null}

      {launchDialogOpen ? (
        <LaunchSetupsDialog
          defaultConcurrency={launchQueue?.default_concurrency ?? 1}
          onClose={() => setLaunchDialogOpen(false)}
          onSubmit={submitProjectBatch}
          onSubmitted={handleBatchSubmitted}
        />
      ) : null}
    </div>
  )
}
