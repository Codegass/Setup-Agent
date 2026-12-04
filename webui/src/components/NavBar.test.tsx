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

  // jsdom has no layout, so the narrow-screen fixes are pinned by their classes.
  it("keeps the mark whole and the readouts on one line on narrow screens", () => {
    const { container } = render(
      <NavBar
        dark={false}
        running
        onToggleTheme={() => {}}
        system={{ dockerDiskUsed: 2 * (1 << 30), memUsed: 4 * (1 << 30), memTotal: 16 * (1 << 30), cpuLoad: 1 }}
      />,
    )
    const wordmark = screen.getByAltText("SAG")
    const mark = wordmark.parentElement!
    expect(mark).toHaveClass("shrink-0")
    for (const img of Array.from(mark.querySelectorAll("img"))) expect(img).toHaveClass("shrink-0")

    const strip = container.querySelector("[data-crater-strip]")
    expect(strip).toHaveClass("min-w-0", "hidden", "md:block")

    for (const value of ["2.0 GB", "4.0 GB / 16.0 GB", "1.00"]) {
      expect(screen.getByText(value)).toHaveClass("whitespace-nowrap")
    }
  })
})
