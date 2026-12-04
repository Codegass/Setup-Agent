import { existsSync, readFileSync, statSync } from "node:fs"
import { resolve } from "node:path"

import { describe, expect, it } from "vitest"

const root = resolve(__dirname, "../..")
const html = readFileSync(resolve(root, "index.html"), "utf-8")

const brandFiles = [
  "favicon.svg",
  "favicon.ico",
  "favicon-32.png",
  "app-180.png",
  "app-192.png",
  "mark-small.svg",
  "wordmark.svg",
  "wordmark-reverse.svg",
  "figure-320.webp",
  "figure-640.webp",
]

describe("brand assets", () => {
  it("links the svg favicon, an ico fallback and the apple touch icon", () => {
    expect(html).toContain('<link rel="icon" href="/brand/favicon.svg" type="image/svg+xml"')
    expect(html).toMatch(/<link rel="icon" href="\/brand\/favicon\.ico"/)
    expect(html).toMatch(/<link rel="apple-touch-icon" href="\/brand\/app-180\.png"/)
  })

  it.each(brandFiles)("ships public/brand/%s", (name) => {
    expect(existsSync(resolve(root, "public/brand", name))).toBe(true)
  })

  it.each(["figure-320.webp", "figure-640.webp"])("keeps %s under 60 KB", (name) => {
    expect(statSync(resolve(root, "public/brand", name)).size).toBeLessThan(60 * 1024)
  })
})
