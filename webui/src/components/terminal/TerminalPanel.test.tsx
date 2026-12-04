import { cleanup, render, screen, waitFor } from "@testing-library/react"
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest"

import { TerminalPanel } from "./TerminalPanel"

interface TerminalOptions {
  fontFamily?: string
  theme?: { background?: string; foreground?: string; cursor?: string; selectionBackground?: string }
}

const terminalState = vi.hoisted(() => ({
  dataHandler: null as ((data: string) => void) | null,
  fitCalls: 0,
  instances: [] as Array<{ writes: unknown[]; disposed: boolean; options: TerminalOptions }>,
}))

vi.mock("@xterm/xterm", () => ({
  Terminal: class {
    writes: unknown[] = []
    disposed = false

    constructor(public options: TerminalOptions) {
      terminalState.instances.push(this)
    }

    loadAddon() {}

    open() {}

    write(data: unknown) {
      this.writes.push(data)
    }

    onData(handler: (data: string) => void) {
      terminalState.dataHandler = handler
      return { dispose: vi.fn() }
    }

    dispose() {
      this.disposed = true
    }
  },
}))

vi.mock("@xterm/addon-fit", () => ({
  FitAddon: class {
    fit() {
      terminalState.fitCalls += 1
    }
  },
}))

class FakeWebSocket {
  static instances: FakeWebSocket[] = []
  static OPEN = 1
  readyState = FakeWebSocket.OPEN

  binaryType: BinaryType = "blob"
  sent: unknown[] = []
  closed = false
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onopen: ((event: Event) => void) | null = null

  constructor(public url: string, public protocols?: string[]) {
    FakeWebSocket.instances.push(this)
  }

  send(data: unknown) {
    this.sent.push(data)
  }

  close() {
    this.closed = true
  }
}

describe("TerminalPanel", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", FakeWebSocket)
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ token: "session-capability" }) }))
  })
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
    FakeWebSocket.instances = []
    terminalState.dataHandler = null
    terminalState.fitCalls = 0
    terminalState.instances = []
  })

  it("connects to the workspace terminal websocket and bridges xterm data", async () => {
    vi.stubGlobal("WebSocket", FakeWebSocket)
    vi.stubGlobal(
      "ResizeObserver",
      class {
        observe() {}
        disconnect() {}
      },
    )

    render(<TerminalPanel workspaceId="sag-commons-cli" />)

    await waitFor(() => expect(FakeWebSocket.instances).toHaveLength(1))
    const socket = FakeWebSocket.instances[0]
    expect(socket.url).toMatch(/\/api\/workspaces\/sag-commons-cli\/terminal$/)
    expect(socket.binaryType).toBe("arraybuffer")
    expect(fetch).toHaveBeenCalledWith("/api/terminal-session", expect.objectContaining({
      headers: { "X-SAG-Client": "workbench" }, cache: "no-store",
    }))
    expect(socket.protocols).toEqual(["sag-terminal-v1", "sag-session.session-capability"])
    expect(socket.url).not.toContain("session-capability")

    socket.onopen?.(new Event("open"))
    socket.onmessage?.(
      new MessageEvent("message", {
        data: new TextEncoder().encode("ready\r\n").buffer,
      }),
    )
    terminalState.dataHandler?.("pwd\n")

    await waitFor(() => expect(terminalState.instances[0].writes).toContain("ready\r\n"))
    expect(socket.sent).toContain("pwd\n")
    expect(terminalState.fitCalls).toBeGreaterThan(0)
  })

  it("shows a bootstrap failure without opening a shell connection", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false }))
    render(<TerminalPanel workspaceId="sag-demo" />)
    expect(await screen.findByText("Terminal connection failed.")).toBeInTheDocument()
    expect(FakeWebSocket.instances).toHaveLength(0)
  })

  it("does not connect when a late bootstrap returns after unmount", async () => {
    let resolve: (value: unknown) => void = () => {}
    vi.stubGlobal("fetch", vi.fn(() => new Promise((done) => { resolve = done })))
    const view = render(<TerminalPanel workspaceId="sag-demo" />)
    view.unmount()
    resolve({ ok: true, json: async () => ({ token: "session-capability" }) })
    await Promise.resolve()
    await Promise.resolve()
    expect(FakeWebSocket.instances).toHaveLength(0)
  })


  it("takes the brand code colours and the bundled mono face", () => {
    const root = document.documentElement.style
    root.setProperty("--code-surface", "oklch(0.2 0.032 300)")
    root.setProperty("--code-foreground", "oklch(0.88 0.012 85)")
    root.setProperty("--brand-iris", "#544083")
    try {
      render(<TerminalPanel workspaceId="sag-demo" />)
      const { fontFamily, theme } = terminalState.instances[0].options
      expect(fontFamily?.startsWith('"Source Code Pro Variable"')).toBe(true)
      expect(theme).toEqual({
        background: "oklch(0.2 0.032 300)",
        foreground: "oklch(0.88 0.012 85)",
        cursor: "oklch(0.88 0.012 85)",
        selectionBackground: "#544083",
      })
    } finally {
      root.removeProperty("--code-surface")
      root.removeProperty("--code-foreground")
      root.removeProperty("--brand-iris")
    }
  })

  it("falls back to fixed dark colours where the tokens are missing", () => {
    render(<TerminalPanel workspaceId="sag-demo" />)
    expect(terminalState.instances[0].options.theme?.background).toBe("#0d1117")
    expect(terminalState.instances[0].options.theme?.foreground).toBe("#d1d5db")
  })

  it("keeps the window dots in the header", () => {
    const { container } = render(<TerminalPanel workspaceId="sag-demo" />)
    expect(container.querySelectorAll("span.rounded-full")).toHaveLength(3)
  })
})
