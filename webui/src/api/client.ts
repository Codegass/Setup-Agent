import type {
  DashboardResponse,
  DeleteWorkspaceResult,
  ExecutionSessionDetail,
  LaunchBatchRequestBody,
  LaunchBatchResponse,
  LaunchBatchResult,
  LaunchQueueState,
  SubmitTaskResponse,
  SystemSummary,
  TrajectoryDetail,
  TrajectoryDocument,
  TrajectoryEnvelope,
} from "./types"
import { mockEnabled, mockSystem, nextMockDashboard } from "@/dev/mockDashboard"

/**
 * What went wrong, in the server's own words when it wrote any.
 *
 * A status line names a class of failure, not the failure. The API refuses some
 * reads for reasons only it can state — a session id that cannot be attributed
 * to one run names the directories it could not decide between — and dropping
 * that body leaves the reader with "409 Conflict" and nothing to act on.
 */
async function failureMessage(response: Response): Promise<string> {
  const line = `${response.status} ${response.statusText}`
  try {
    const body = (await response.json()) as { detail?: unknown }
    return typeof body.detail === "string" && body.detail ? `${line}: ${body.detail}` : line
  } catch {
    // Non-JSON error body (a proxy's HTML, an empty response); the line stands.
    return line
  }
}

async function readJson<T>(response: Response): Promise<T> {
  if (!response.ok) {
    throw new Error(await failureMessage(response))
  }

  return response.json() as Promise<T>
}

async function getJson<T>(path: string): Promise<T> {
  return readJson<T>(await fetch(path))
}

export function fetchDashboard(): Promise<DashboardResponse> {
  if (import.meta.env.DEV && mockEnabled()) return Promise.resolve(nextMockDashboard())
  return getJson<DashboardResponse>("/api/workspaces")
}

export function fetchSystem(): Promise<SystemSummary> {
  if (import.meta.env.DEV && mockEnabled()) return Promise.resolve(mockSystem())
  return getJson<SystemSummary>("/api/system")
}

export function fetchSession(sessionId: string): Promise<ExecutionSessionDetail> {
  return getJson<ExecutionSessionDetail>(
    `/api/sessions/${encodeURIComponent(sessionId)}`,
  )
}

/**
 * One session's trajectory-v1 document.
 *
 * `sinceSeq` is the poller's cut, and it is a CONTROL-EVENT SEQUENCE, not a turn
 * id: the response keeps every turn the ledger has touched above that watermark,
 * which is the only cut that can restate a turn the consumer already holds — the
 * turn caught between its envelope and its result, a gate regraded after its
 * turn closed, a detached job whose end lands at the close of the run. A turn-id
 * cut drops exactly those turns, forever.
 *
 * It cuts TURNS ONLY: the response still restates `session`, `phases`,
 * `annotations` and `warnings` whole, because a warning can be withdrawn and an
 * annotation can land on a turn far below the cut, and a cut has no channel for
 * a retraction. Consumers upsert turns by id and REPLACE the rest — see
 * `mergeTrajectory`.
 *
 * `detail=full` additionally resolves every ref to its bytes; it is not the
 * tier to poll with, since `outputs` is whole on every response.
 */
export function fetchTrajectory(
  sessionId: string,
  options?: { detail?: TrajectoryDetail; sinceSeq?: number },
): Promise<TrajectoryDocument> {
  const query = new URLSearchParams({ detail: options?.detail ?? "summary" })
  // `since_seq=0` is a real cut (drop nothing, and say so), not a missing option.
  if (options?.sinceSeq != null) {
    query.set("since_seq", String(options.sinceSeq))
  }

  return getJson<TrajectoryDocument>(
    `/api/sessions/${encodeURIComponent(sessionId)}/trajectory?${query.toString()}`,
  )
}

/** Read one output, including refs carried by Flow rather than by Turns. */
export async function fetchSessionOutput(sessionId: string, ref: string): Promise<string> {
  const result = await getJson<{ ref: string; content: string }>(
    `/api/sessions/${encodeURIComponent(sessionId)}/outputs/${encodeURIComponent(ref)}`,
  )
  return result.content
}

/** Resolve the exact parameters for one call named by a trajectory turn. */
export function fetchTrajectoryEnvelope(
  sessionId: string,
  envelopeId: string,
): Promise<TrajectoryEnvelope> {
  return getJson<TrajectoryEnvelope>(
    `/api/sessions/${encodeURIComponent(sessionId)}/trajectory/envelopes/${encodeURIComponent(envelopeId)}`,
  )
}

export async function submitTask(
  workspaceId: string,
  task: string,
  sourceSession?: string,
): Promise<SubmitTaskResponse> {
  return readJson(
    await fetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/tasks`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task, source_session: sourceSession ?? null }),
    }),
  )
}

export async function deleteWorkspace(
  workspaceId: string,
): Promise<DeleteWorkspaceResult> {
  const response = await fetch(
    `/api/workspaces/${encodeURIComponent(workspaceId)}`,
    { method: "DELETE" },
  )

  if (response.ok) {
    return (await response.json()) as DeleteWorkspaceResult
  }

  let detail = ""
  try {
    const body = (await response.json()) as { detail?: unknown }
    if (typeof body.detail === "string") {
      detail = body.detail
    }
  } catch {
    // Non-JSON error body; fall back to the status line.
  }
  throw new Error(detail || `${response.status} ${response.statusText}`)
}

export function fetchLaunchQueue(): Promise<LaunchQueueState> {
  return getJson<LaunchQueueState>("/api/project-launches")
}

export async function submitProjectBatch(
  payload: LaunchBatchRequestBody,
): Promise<LaunchBatchResult> {
  const response = await fetch("/api/project-launches/batch", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  })

  if (response.status === 202 || response.status === 409) {
    const body = (await response.json()) as LaunchBatchResponse
    return { ...body, status: response.status }
  }

  let detail = ""
  try {
    const body = (await response.json()) as { detail?: unknown }
    if (typeof body.detail === "string") {
      detail = body.detail
    }
  } catch {
    // Non-JSON error body; fall back to the status line.
  }
  throw new Error(detail || `${response.status} ${response.statusText}`)
}
