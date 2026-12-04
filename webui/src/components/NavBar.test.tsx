import { cleanup, render, screen } from "@testing-library/react"
import { afterEach, describe, expect, it } from "vitest"

import { NavBar } from "./NavBar"

describe("NavBar", () => {
  afterEach(() => cleanup())

  it("renders formatted system stats", () => {
    render(
      <NavBar
        dark={false}
        running={false}
        onToggleTheme={() => {}}
        system={{
          dockerDiskUsed: 2 * (1 << 30),
          memUsed: 4 * (1 << 30),
          memTotal: 16 * (1 << 30),
          cpuLoad: 1.234,
        }}
      />,
    )
    expect(screen.getByText("2.0 GB")).toBeInTheDocument()
    expect(screen.getByText("4.0 GB / 16.0 GB")).toBeInTheDocument()
    expect(screen.getByText("1.23")).toBeInTheDocument()
  })

  it("omits stats that are unavailable", () => {
    render(<NavBar dark={false} running={false} onToggleTheme={() => {}} system={null} />)
    expect(screen.queryByText(/GB/)).not.toBeInTheDocument()
  })

  it("shows the SAG mark and WORKBENCH, not the old title", () => {
    render(<NavBar dark={false} running={false} onToggleTheme={() => {}} system={null} />)
    expect(screen.getByAltText("SAG")).toBeInTheDocument()
    expect(screen.getByText("WORKBENCH")).toBeInTheDocument()
    expect(screen.queryByText("SAG Workbench")).not.toBeInTheDocument()
  })

  it("uses the reverse wordmark in dark mode", () => {
    render(<NavBar dark running={false} onToggleTheme={() => {}} system={null} />)
    expect(screen.getByAltText("SAG").getAttribute("src")).toContain("wordmark-reverse")
  })

  it("shows the crater strip only while a run is live", () => {
    const { container, rerender } = render(
      <NavBar dark={false} running onToggleTheme={() => {}} system={null} />,
    )
    expect(container.querySelector("[data-crater-strip]")).not.toBeNull()
    rerender(<NavBar dark={false} running={false} onToggleTheme={() => {}} system={null} />)
    expect(container.querySelector("[data-crater-strip]")).toBeNull()
  })
})
