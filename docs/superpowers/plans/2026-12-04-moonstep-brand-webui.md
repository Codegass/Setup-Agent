# 探步品牌落地：WebUI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 SAG Workbench（WebUI）整体换成「探步」品牌风，并加入状态动效和三个品牌时刻：加载、运行中、成功落地。

**Architecture:**
- 颜色和字体全部落在 `webui/src/styles.css` 的设计变量上，组件结构不动。
- 品牌元素集中在新目录 `webui/src/components/brand/`。动效相关的 hook 放在 `webui/src/lib/motion.ts`，「成功落地」的判定是 `webui/src/lib/landing.ts` 里的纯函数。
- App 负责把 landing 和 running 两个状态传给侧栏、导航栏和详情页。

**Tech Stack:** Vite 6 + React 18 + TypeScript + Tailwind v4 + vitest/jsdom；字体包用 @fontsource。

**Spec:** `docs/superpowers/specs/2026-12-04-moonstep-brand-webui-website-design.md`（第 3、5、6、8 节）

## Global Constraints

- 从 `main`（`15c137c8` 或更新）开 worktree：`git worktree add ../Setup-Agent-brand-webui -b AA/brand-webui main`。不在 `AA/code-mode-routing` 上做。
- 提交信息**不加** `Co-Authored-By` 尾注。
- 品牌色取值（来自 `assets/brand/moonstep/system/palette.css`）：

  | 名称 | 值 |
  |---|---|
  | paper | `#F7F2E8` |
  | ink | `#261D35` |
  | iris | `#544083` |
  | lilac | `#C5B4D7` |
  | amber | `#F4A458` |
  | robe | `#FFF6E7` |

- 琥珀橘只做装饰。任何 `--status-*` 都不能等于或接近 amber。
- 界面文案保持英文、意思不变。不能出现 `webui/src/test/copy.test.ts` 里 `FORBIDDEN` 列出的词。
- 字体必须打包，不能用 CDN：Inter（已有）、Source Code Pro（mono）、STIX Two Text（display）。
- STIX 只用在四处：空状态标题、加载页、ReportDoc 的标题、DetailHeader 的项目名。
- 所有文字和背景的组合要达到 WCAG AA：正文 ≥ 4.5:1，大字和图形 ≥ 3:1。
- 新加的动效都要遵守 `prefers-reduced-motion`：开启后品牌动画直接显示最终画面。全局的折叠规则保留在 `styles.css` 末尾。
- 不加动效的地方：日志、终端、模块表、测试明细、导航栏的 Docker/RAM/Load 读数。
- 状态过渡时长 150–250ms；成功落地动画 ≤ 1s；加载字符画约 1.2s 画完。
- 不引入大型动画库，只用 CSS keyframes 或 requestAnimationFrame。
- 不改 `src/sag/web/demo_data.py`，也不改后端测试。
- 构建产物输出到 `src/sag/web/static/`，并且要提交。

## Review Focus

1. **数据先于加载动画到达**：字符画必须立刻让位给侧栏和详情，不能等 1.2s 播完。→ Task 5 的测试 `yields to the dashboard as soon as it arrives`。
2. **页面打开时就已经成功的会话**：不能播落地动画。另外，刷新或重新轮询同一个结果不能重复播。→ Task 7 的 `never-live success does not land` 和 `lands once`。
3. **运行结束，但结果卡晚一次轮询才到**：要等结果到了再判断，不能因为结果暂缺就把它当失败丢掉。→ Task 7 的 `waits for the result card`。
4. **暗色模式下的状态色和 advisor 色**：soft 底色上的文字对比度不够。→ Task 2 的对比度测试同时覆盖 `:root` 和 `.dark`。
5. **开启减少动态效果**：运行中字符条不能还在流动，数字也不能还在递增。→ Task 3 和 Task 4 的 reduced-motion 测试。

---

### Task 1: 品牌素材、字体与 favicon

**Files:**
- Add (commit): `assets/brand/moonstep/**`（从 `docs/brand/sag-moonstep-kit.zip` 解压，内容已经核对过一致）
- Add (commit): 设计文档和两份计划（这三个文件目前只在主 checkout 里，尚未提交）。从主 checkout 复制到 worktree 的相同路径：
  - `docs/superpowers/specs/2026-12-04-moonstep-brand-webui-website-design.md`
  - `docs/superpowers/plans/2026-12-04-moonstep-brand-webui.md`
  - `docs/superpowers/plans/2026-12-04-moonstep-brand-website.md`
- Create: `webui/public/brand/`，包含以下文件：
  - `favicon.svg`、`favicon.ico`、`favicon-32.png`、`app-180.png`、`app-192.png`
  - `mark-small.svg`
  - `wordmark.svg`、`wordmark-reverse.svg`
  - `figure-320.webp`、`figure-640.webp`
- Create: `webui/src/assets/brand/cli-figure.txt`、`webui/src/assets/brand/crater-ascii.txt`（原样复制自 `assets/brand/moonstep/system/`）
- Modify: `webui/index.html`、`webui/src/main.tsx`、`webui/package.json`、`webui/src/styles.css`（`@theme inline` 段）
- Test: `webui/src/test/brand-assets.test.ts`、`webui/src/test/styles.test.ts`

**Interfaces:**
- Produces:
  - Tailwind 类 `font-display`（STIX Two Text）和 `font-mono`（Source Code Pro）。
  - 静态路径 `/brand/figure-320.webp`、`/brand/figure-640.webp`、`/brand/mark-small.svg`、`/brand/wordmark.svg`、`/brand/wordmark-reverse.svg`。
  - 模块 `@/assets/brand/cli-figure.txt?raw` 和 `@/assets/brand/crater-ascii.txt?raw`。

- [ ] **Step 1: 写失败的测试**

`brand-assets.test.ts` 读 `webui/index.html`，断言：
- 存在 `<link rel="icon" href="/brand/favicon.svg" type="image/svg+xml">`，以及 `.ico` 回退和 `apple-touch-icon`（`/brand/app-180.png`）。
- `public/brand/` 下上面列出的每个文件都存在。
- 两张 webp 各自小于 60 KB。

`styles.test.ts` 新增断言：

```ts
expect(css).toContain('--font-display: "STIX Two Text"')
expect(css).toContain('--font-mono: "Source Code Pro Variable"')
```

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd webui && npx vitest run src/test/brand-assets.test.ts src/test/styles.test.ts`
Expected: FAIL（文件和 token 都还不存在）

- [ ] **Step 3: 实现**

- 用 `npm i` 安装 `@fontsource-variable/source-code-pro` 和 `@fontsource/stix-two-text`，并在 `main.tsx` 里 import：STIX 要 `400.css`、`400-italic.css`、`600.css`。
- 在 `@theme inline` 里定义 `--font-display` 和 `--font-mono`，两者都带系统字体回退。
- webp 用 `cwebp -q 82 -resize 320 0` 和 `-resize 640 0`，从 `identity/sag-mark.png`（1024² 透明底）导出。
- favicon 文件取自 `digital/icons/`。
- 两个 txt 原样复制，不改动。

- [ ] **Step 4: 运行测试，确认通过**

Run: `cd webui && npx vitest run src/test/brand-assets.test.ts src/test/styles.test.ts`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add docs/superpowers/specs/2026-12-04-moonstep-brand-webui-website-design.md docs/superpowers/plans/2026-12-04-moonstep-brand-*.md assets/brand/moonstep webui/public/brand webui/src/assets/brand webui/index.html webui/src/main.tsx webui/package.json webui/package-lock.json webui/src/styles.css webui/src/test/brand-assets.test.ts webui/src/test/styles.test.ts
git commit -m "feat(web): the Workbench carries the moonstep mark, favicon and type"
```

---

### Task 2: 品牌调色板与状态色

**Files:**
- Modify: `webui/src/styles.css`（`:root`、`.dark`、`@theme inline`）
- Modify: `webui/src/components/trajectory/TurnRow.tsx:330,439`、`webui/src/components/session/ActionDetailModal.tsx:79`
- Create: `webui/src/test/color.ts`（测试辅助）
- Test: `webui/src/test/contrast.test.ts`

**Interfaces:**
- Produces:
  - CSS 变量 `--brand-paper`、`--brand-ink`、`--brand-iris`、`--brand-lilac`、`--brand-amber`、`--brand-robe`，取值是 Global Constraints 表里的 hex，亮暗两种模式下相同。
  - Tailwind 颜色 `brand-amber`。
  - 新变量 `--reading` 和对应的 Tailwind 颜色 `reading`：亮色下等于 robe，暗色下等于 `--card`。
- 现有的 token 名一律不改名，只改取值。

- [ ] **Step 1: 写测试辅助函数和失败的测试**

`color.ts` 导出三个函数：
- `parseColor(css: string): [number, number, number, number]`：支持 `oklch(L C H / A%)` 和 `#RRGGBB`，返回线性化之前的 sRGB 0–1 加 alpha。
- `contrast(fg: string, bg: string, base?: string): number`：bg 带 alpha 时先叠加到 base 上。
- `readTokens(css: string, selector: ":root" | ".dark"): Record<string, string>`：解析 `var(--x)` 引用。

`contrast.test.ts` 对 `:root` 和 `.dark` 各断言一遍：
- `foreground` 在 `background`、`card`、`muted`、`reading` 上 ≥ 4.5。
- `muted-foreground` 在 `background`、`card` 上 ≥ 4.5。
- `primary-foreground` 在 `primary` 上 ≥ 4.5。
- 五种状态，每种 `status-X` 在 `status-X-soft` 和 `card` 上 ≥ 4.5。
- `advisor` 在 `advisor-soft` 上 ≥ 4.5。
- `code-foreground` 在 `code-surface` 上 ≥ 4.5。
- `border` 叠加到 `card` 上之后，和 `card` 的对比度 ≥ 1.2（层次看得出来）。

另外断言以下几条：
- `--brand-*` 的六个值和调色板 hex 完全一致。
- `:root` 的 `--background` 是 paper，`--foreground` 是 ink，`--primary` 是 iris。
- `.dark` 的 `--primary` 是 lilac。
- 区分度：
  - `status-attention` 和 amber 的 OKLCH 明度差 ≥ 0.15。
  - `status-running` 和 `primary` 的色相差 ≥ 25°。

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd webui && npx vitest run src/test/contrast.test.ts`
Expected: FAIL（当前背景是冷灰，主色是蓝）

- [ ] **Step 3: 按 spec 第 6.1 节改取值**

- 亮色：
  - `background` 用 paper，`card`/`popover` 用比 paper 更亮的暖白，`foreground` 用 ink。
  - `primary` 和 `ring` 用 iris。
  - `secondary`/`muted`/`accent` 取 paper 到 lilac 之间的浅色。
  - `border`/`input` 用 ink 加 12% 左右的 alpha。
- 暗色：
  - `background` 比 ink 深一档，`card` 用 ink，`muted` 和 `accent` 依次更亮。
  - `foreground` 用 paper，`primary` 用 lilac。
- `code-surface` 两种模式都用深墨紫。
- 状态色：idle 暖灰，running 靛蓝（色相约 265），success 绿，failed 砖红，attention 深赭。
- advisor：亮色用 iris，暗色用 lilac。
- 组件：
  - `TurnRow` 里非 advisor 分支的 `text-primary` 改成 `text-foreground`，两处都改。
  - `ActionDetailModal` 里非 advisor 分支改成 `bg-secondary text-foreground`。

- [ ] **Step 4: 运行测试，确认通过；再跑全量测试**

Run: `cd webui && npx vitest run`
Expected: 全部 PASS。如果有测试断言了旧的 `text-primary`，按新类名更新。

- [ ] **Step 5: Commit**

```bash
git add webui/src/styles.css webui/src/test/color.ts webui/src/test/contrast.test.ts webui/src/components/trajectory/TurnRow.tsx webui/src/components/session/ActionDetailModal.tsx
git commit -m "feat(web): paper, ink and iris replace slate and blue; status colours warm to match"
```

---

### Task 3: 动效基础与状态过渡

**Files:**
- Create: `webui/src/lib/motion.ts`
- Modify:
  - `webui/src/styles.css`：加 keyframes `fade-rise-in`，类 `.motion-enter`
  - `webui/src/components/common/TestBar.tsx`
  - `webui/src/pages/WorkspaceRail.tsx`：`ResultStrip` 的计数
  - `webui/src/pages/detail/DetailPane.tsx`：分面内容的容器
- Test: `webui/src/lib/motion.test.ts`、`webui/src/components/common/components.test.tsx`

**Interfaces:**
- Produces:
  - `usePrefersReducedMotion(): boolean`：监听 `matchMedia("(prefers-reduced-motion: reduce)")` 的 change 事件；jsdom 里没有 `matchMedia` 时返回 false。
  - `useCountUp(target: number, durationMs = 400): number`：
    - 首次挂载时从 0 递增到 target；target 变化时从当前值递增到新值。
    - 用 requestAnimationFrame 驱动，ease-out 曲线，结果取整。
    - reduced-motion 下直接返回 target。

- [ ] **Step 1: 写失败的测试**

`motion.test.ts`（用 `renderHook` + `vi.useFakeTimers({ toFake: ["requestAnimationFrame", "performance"] })`）：
- `count-up reaches the target`：target 120 时，首帧 < 120；推进 400ms 后 === 120。
- `count-up honours reduced motion`：mock `matchMedia` 返回 matches=true，首帧就 === 120。
- `count-up restarts from the shown value`：target 从 10 改成 20 后，推进 400ms === 20，中间值都在 10 到 20 之间。

`components.test.tsx` 新增：
- `TestBar` 的 aria-label 立刻就是最终值（`"7 passed, 1 failed, 8 total"`），不受递增影响。
- 两段填充条都带 `transition-[width]` 类。

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd webui && npx vitest run src/lib/motion.test.ts src/components/common/components.test.tsx`
Expected: FAIL（找不到 `motion.ts`）

- [ ] **Step 3: 实现**

- `motion.ts` 按上面的签名实现。
- `TestBar`：
  - 填充条加 `transition-[width] duration-500 ease-out`。
  - 显示出来的三个数字用 `useCountUp`，aria-label 用原始值。
- `ResultStrip`：显示的计数用 `useCountUp`。
- `DetailPane`：分面内容容器用 `key={facet}`，加上 `motion-enter`。`fade-rise-in` 是 200ms 的透明度加 4px 位移。
- 不碰 LogsView、ModuleTable、测试明细表。

- [ ] **Step 4: 运行全量测试**

Run: `cd webui && npx vitest run`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add webui/src/lib/motion.ts webui/src/lib/motion.test.ts webui/src/styles.css webui/src/components/common webui/src/pages/WorkspaceRail.tsx webui/src/pages/detail/DetailPane.tsx
git commit -m "feat(web): counts and bars ease to their values; facets fade in"
```

---

### Task 4: 导航栏标志与运行中字符条

**Files:**
- Create:
  - `webui/src/components/brand/BrandMark.tsx`
  - `webui/src/components/brand/CraterStrip.tsx`
  - `webui/src/components/brand/ascii.ts`
- Modify: `webui/src/components/NavBar.tsx`、`webui/src/App.tsx`（传 `running`）
- Test: `webui/src/components/brand/ascii.test.ts`、`webui/src/components/brand/CraterStrip.test.tsx`、`webui/src/components/NavBar.test.tsx`

**Interfaces:**
- Consumes: Task 1 的 `/brand/mark-small.svg`、`/brand/wordmark*.svg`、`crater-ascii.txt?raw`；Task 3 的 `usePrefersReducedMotion`。
- Produces:
  - `ascii.ts`：
    - `CLI_FIGURE_LINES: string[]`：cli-figure.txt 按行切开，去掉首尾空行。
    - `CRATER_ROW: string`：crater-ascii.txt 里非空字符最多的那一行。
    - `DENSITY = " .:-=+*#%@"`。
    - `shiftDensity(line: string, phase: number): string`：每个不在 DENSITY 里的字符原样保留；空格保持空格；其他字符在 DENSITY 里循环前移 `(phase + index) % 3 - 1` 档，并夹在 1 到 9 之间。
  - `<BrandMark dark: boolean />`：
    - 渲染 `mark-small.svg`（`alt=""`），后面跟 wordmark 图（`alt="SAG"`）、一条竖线和等宽小字 `WORKBENCH`。
    - 暗色时用 `wordmark-reverse.svg`。
  - `<CraterStrip active: boolean />`：
    - `aria-hidden`，单行等宽小字，宽度不超过 160px，溢出部分隐藏。
    - active 且没开 reduced-motion 时，每 180ms 让 phase+1；否则渲染静态的 `CRATER_ROW`。
    - `active=false` 时返回 null。
  - `NavBar` 新增 prop `running: boolean`。
  - App 里 `running = dashboard?.workspaces.some((w) => Boolean(w.activeSession)) ?? false`。

- [ ] **Step 1: 写失败的测试**

- `ascii.test.ts`：
  - `CLI_FIGURE_LINES` 首尾都不是空行，`length >= 40`（原文件有 41 个非空行），每行 ≤ 72 列。
  - `shiftDensity("@ .", 0)` 里的空格位置不变，输出长度等于输入长度。
  - `shiftDensity(x, 3)` 和 `shiftDensity(x, 0)` 相等（周期为 3）。
- `CraterStrip.test.tsx`（fake timers）：
  - `active` 时推进 180ms 后文本发生变化。
  - reduced-motion 时推进 1s 文本也不变。
  - `active=false` 时不渲染任何内容。
- `NavBar.test.tsx`：
  - 能找到 `getByAltText("SAG")` 和文字 `WORKBENCH`。
  - `running` 为 true 时 strip 存在，为 false 时不存在。
  - 不再出现文字 "SAG Workbench"。

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd webui && npx vitest run src/components/brand src/components/NavBar.test.tsx`
Expected: FAIL

- [ ] **Step 3: 实现上述组件，把 `running` 从 App 传给 NavBar**

- [ ] **Step 4: 运行全量测试**

Run: `cd webui && npx vitest run`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add webui/src/components/brand webui/src/components/NavBar.tsx webui/src/components/NavBar.test.tsx webui/src/App.tsx
git commit -m "feat(web): the nav bar shows the SAG mark, and a crater line moves while a run is live"
```

---

### Task 5: 首次加载的字符画

**Files:**
- Create: `webui/src/components/brand/FigureDraw.tsx`
- Modify: `webui/src/App.tsx`（`loading && !dashboard` 时，在 main 区域渲染）
- Test: `webui/src/components/brand/FigureDraw.test.tsx`、`webui/src/test/App.test.tsx`

**Interfaces:**
- Consumes: Task 4 的 `CLI_FIGURE_LINES`；Task 3 的 `usePrefersReducedMotion`。
- Produces: `<FigureDraw lines: string[] durationMs?: number />`：
  - 默认 `durationMs` 为 1200。
  - 渲染一个 `<pre aria-hidden>`，按时间从上往下逐行显示，未显示的行保留空行占位，避免版面跳动。
  - 外层容器 `role="status"`，带 `sr-only` 的 "Loading workspaces…"。
  - reduced-motion 下一次显示全部行。

- [ ] **Step 1: 写失败的测试**

- `FigureDraw.test.tsx`（fake timers）：
  - 推进 600ms 后，已显示的非空行数在总行数的 40% 到 60% 之间。
  - 推进 1200ms 后全部显示。
  - reduced-motion 下首帧就全部显示。
- `App.test.tsx`：`yields to the dashboard as soon as it arrives`。
  - mock 的 `fetchDashboard` 立刻 resolve。
  - 断言字符画容器消失、侧栏出现，不需要推进 1200ms。

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd webui && npx vitest run src/components/brand/FigureDraw.test.tsx src/test/App.test.tsx`
Expected: FAIL

- [ ] **Step 3: 实现**

- `FigureDraw` 按上面的接口实现。
- App 的 main 区域：`loading && !dashboard` 时渲染 `<FigureDraw lines={CLI_FIGURE_LINES} />`，居中，字号 7–9px，颜色 `text-muted-foreground`。
- 侧栏的 `RailSkeleton` 保留。

- [ ] **Step 4: 运行全量测试**

Run: `cd webui && npx vitest run`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add webui/src/components/brand/FigureDraw.tsx webui/src/components/brand/FigureDraw.test.tsx webui/src/App.tsx webui/src/test/App.test.tsx
git commit -m "feat(web): the first load draws the figure while the dashboard arrives"
```

---

### Task 6: 空状态、标题字体与报告阅读版式

**Files:**
- Modify:
  - `webui/src/App.tsx`："Select a workspace" 和 "This workspace has no execution session yet." 两个分支
  - `webui/src/pages/detail/DetailHeader.tsx:127`
  - `webui/src/components/session/ReportDoc.tsx`
- Test: `webui/src/test/App.test.tsx`、`webui/src/components/session/ReportDoc.test.tsx`、`webui/src/pages/detail/DetailPane.test.tsx`

**Interfaces:**
- Consumes: Task 1 的 `font-display` 和 `/brand/figure-*.webp`；Task 2 的 `bg-reading`。

- [ ] **Step 1: 写失败的测试**

- App：
  - "Select a workspace" 的标题元素带 `font-display`。
  - 页面上有一张 `img`，`alt=""`，`srcset` 包含 `figure-320.webp 1x, figure-640.webp 2x`。
  - 副文案和原来逐字一致。
- "no execution session yet" 分支：标题带 `font-display`，没有图片。
- DetailHeader：项目名元素带 `font-display`。
- ReportDoc：
  - h1 和 h2 带 `font-display`。
  - 正文容器带 `bg-reading`。
  - 行宽保持 `max-w-[68ch]`。

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd webui && npx vitest run src/test/App.test.tsx src/components/session/ReportDoc.test.tsx src/pages/detail/DetailPane.test.tsx`
Expected: FAIL

- [ ] **Step 3: 实现**

- 只改字体、底色和图片，不改文案。
- 空状态图片宽 160px，`loading="lazy"`。
- "no execution session yet" 原来是等宽灰字，改成和 "Select a workspace" 一样的居中版式。

- [ ] **Step 4: 运行全量测试**

Run: `cd webui && npx vitest run`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add webui/src/App.tsx webui/src/pages/detail/DetailHeader.tsx webui/src/components/session/ReportDoc.tsx webui/src/test/App.test.tsx webui/src/components/session/ReportDoc.test.tsx webui/src/pages/detail/DetailPane.test.tsx
git commit -m "feat(web): empty screens, the project title and the report take the display face"
```

---

### Task 7: 成功落地

**Files:**
- Create: `webui/src/lib/landing.ts`
- Modify:
  - `webui/src/App.tsx`：每次 `loadDashboard` 成功后调用，维护 `landedWorkspaces`
  - `webui/src/pages/WorkspaceRail.tsx`：新增 prop，`RailRow` 加类
  - `webui/src/pages/detail/DetailPane.tsx`：新增 prop `landing?: boolean`，传给 ResultBand
  - `webui/src/pages/detail/ResultBand.tsx`：新增 prop `landing?: boolean`
  - `webui/src/styles.css`：keyframes `landing-sweep`，类 `.landing-sweep`
- Test: `webui/src/lib/landing.test.ts`、`webui/src/pages/WorkspaceRail.test.tsx`

**Interfaces:**
- Consumes: `needsAttention` from `@/pages/dashboardAttention`；Task 2 的 `--brand-amber`。
- Produces:
  - `detectLandings(next: DashboardResponse, seenLive: ReadonlySet<string>): { landed: string[]; seenLive: Set<string> }`，纯函数。按工作区 id 逐个判断：
    - `activeSession` 为真：把 id 加入 seenLive。
    - 不在 seenLive 中：什么也不做。
    - `result` 缺失：留在 seenLive，等下一次轮询。
    - `result.verdict === "success"` 且 `!needsAttention(w)`：加入 landed，并从 seenLive 移除。
    - 其他情况（失败、partial、需关注）：从 seenLive 移除。
  - `WorkspaceRail` 新增 prop `landedWorkspaces: string[]`。
  - App 的 `LANDING_MS = 1000`：landed 的 id 加入 `landedWorkspaces`，1000ms 后移除。定时器放进现有的 `highlightTimers` 一并清理。

- [ ] **Step 1: 写失败的测试**

`landing.test.ts` 里的五个 case 都用最小的 `WorkspaceSummary` fixture：

```ts
it("never-live success does not land", ...)       // seenLive 为空，verdict success → landed = []
it("live then success lands", ...)                 // 第一次 activeSession:"s1"，第二次 null + success → landed = ["w1"]
it("waits for the result card", ...)               // 第二次 null 且没有 result → []，id 仍在 seenLive；第三次 success → ["w1"]
it("does not celebrate a run that needs attention", ...) // success 但 result.tests.failed = 1 → []，id 移出 seenLive
it("lands once", ...)                              // 落地之后再喂同样的 dashboard → []
```

`WorkspaceRail.test.tsx`：`landedWorkspaces={["w1"]}` 时，该行带 `landing-sweep` 类，其他行不带。

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd webui && npx vitest run src/lib/landing.test.ts src/pages/WorkspaceRail.test.tsx`
Expected: FAIL

- [ ] **Step 3: 实现**

- `landing.ts` 按上面的规则实现。
- App 里用一个 ref 保存 seenLive，在 `setDashboard` 之后调用 `detectLandings`。
- `.landing-sweep` 的效果：
  - 一条 amber 渐变光带从左到右扫过，用 background-position 动画，800ms。
  - ResultBand 里的勾号同时从 scale(0.6) 缩放到 1，200ms。
  - reduced-motion 由全局规则折叠成瞬时。

- [ ] **Step 4: 运行全量测试**

Run: `cd webui && npx vitest run`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add webui/src/lib/landing.ts webui/src/lib/landing.test.ts webui/src/App.tsx webui/src/pages/WorkspaceRail.tsx webui/src/pages/WorkspaceRail.test.tsx webui/src/pages/detail/DetailPane.tsx webui/src/pages/detail/ResultBand.tsx webui/src/styles.css
git commit -m "feat(web): a run seen live that finishes green lands with a one-second sweep"
```

---

### Task 8: 开发模式下的模拟数据、构建与目视验证

**Files:**
- Create: `webui/src/dev/mockDashboard.ts`
- Modify: `webui/src/api/client.ts`（`fetchDashboard`、`fetchSystem`）、`README.md`（顶部横幅）、`src/sag/web/static/**`（构建产物）
- Test: `webui/src/dev/mockDashboard.test.ts`

**Interfaces:**
- Produces:
  - `mockEnabled(): boolean`：`import.meta.env.DEV && new URLSearchParams(location.search).has("mock")`。
  - `nextMockDashboard(): DashboardResponse`：每调用一次推进一步。一共五个工作区：
    - `mock-landing`：前 3 次 `activeSession: "mock-s1"`，之后 `activeSession: null`，结果为 success，测试全绿。
    - `mock-failed`：verdict failed。
    - `mock-attention`：verdict success，但 `tests.failed: 2`。
    - `mock-running`：一直保持 `activeSession`。
    - `mock-empty`：没有会话。
  - 所有 mock 工作区都不带 `latestSession`，点进去显示「no execution session yet」的空状态，不发 session 请求。
  - 生产构建里 `mockEnabled()` 恒为 false，Vite 会通过 tree-shake 去掉 mock 代码。

- [ ] **Step 1: 写失败的测试**

`mockDashboard.test.ts`：
- 连续调用 5 次，前 3 次 `mock-landing` 有 `activeSession`，第 4 次没有，且 verdict 为 success。
- 把这串结果依次喂给 `detectLandings`，在第 4 次得到 `["mock-landing"]`。
- `mock-attention` 和 `mock-failed` 始终不会落地。

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd webui && npx vitest run src/dev/mockDashboard.test.ts`
Expected: FAIL

- [ ] **Step 3: 实现 mock，并在 `fetchDashboard`/`fetchSystem` 开头加分支**

`if (mockEnabled()) return Promise.resolve(nextMockDashboard())`。`fetchSystem` 返回固定的读数。

- [ ] **Step 4: 运行全量测试并构建**

Run: `cd webui && npx vitest run && npm run build`
Expected: 测试全部 PASS；构建成功，产物写入 `src/sag/web/static/`；`grep -r "mock-landing" ../src/sag/web/static` 没有输出。

- [ ] **Step 5: 目视验证**

用 `npm run dev` 打开 `/?mock`，分别在亮色、暗色和 375px 宽度下截图，确认以下几点：
- 加载时字符画出现，随后让位给侧栏。
- `mock-running` 在运行时，导航栏的月坑字符条在流动。
- 大约第 4 次轮询时，`mock-landing` 那一行扫过一道琥珀光带。
- 「需关注」的赭色和琥珀橘能明显分开。
- 开启 reduced-motion 后，以上动画都直接显示最终画面。

然后用真实后端（`uv run sag ui`）打开一次，确认没有 mock 痕迹。截图存到 `output/brand-webui-20261204/`。

- [ ] **Step 6: README 横幅**

按 `assets/brand/moonstep/digital/readme-snippet.md` 的写法，把 `<picture>` 横幅加在 `README.md` 第一行。

- [ ] **Step 7: Commit**

```bash
git add webui/src/dev webui/src/api/client.ts src/sag/web/static README.md
git commit -m "feat(web): a dev-only mock shows every brand moment; rebuild the Workbench; README banner"
```

---

**合并之后由主会话做（不属于实现者的任务）：** 重新同步 `ds-bundle/`（不进 git），并把对比度测试的输出附到 PR 里。
