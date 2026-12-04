# 探步品牌落地：官网 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 setupagent.work 换成「探步」品牌风。首屏照品牌主视觉重做，加一段开场动效：字符画人物逐字落定，再淡入成油彩原图。

**Architecture:**
- 静态页不变，不引入构建步骤，`pages.yml` 仍把 `./website` 原样上传。
- 颜色和字体落在 `website/css/style.css` 的 `:root` 上。
- 新的开场动效和滚动动效写在 `website/js/brand.js` 里：纯函数部分通过 `module.exports` 导出给 node 测试用，DOM 部分在 `DOMContentLoaded` 时启动。
- 标题、命令和文案都直接写在 HTML 里。JS 只负责动画。

**Tech Stack:** 原生 HTML/CSS/JS；Google Fonts；`node --test`。

**Spec:** `docs/superpowers/specs/2026-12-04-moonstep-brand-webui-website-design.md`（第 3、5、7、8、10 节）

## Global Constraints

- 从 `origin/ui` 开 worktree：`git worktree add ../Setup-Agent-brand-website -b AA/brand-website origin/ui`。**只改 `website/`。**
- 收尾时向 `ui` 开 PR，然后停下，由 Chenhao 合并上线。**不推 `ui`，不重置 `ui`。** PR 开好后，把同样的提交挑到从 `main` 开的分支 `AA/brand-website-main` 上，保持两边的 `website/` 一致。
- 提交信息**不加** `Co-Authored-By` 尾注。
- 品牌色：

  | 名称 | 值 |
  |---|---|
  | paper | `#F7F2E8` |
  | ink | `#261D35` |
  | iris | `#544083` |
  | lilac | `#C5B4D7` |
  | amber | `#F4A458` |
  | robe | `#FFF6E7` |

  琥珀橘只做点缀。
- 字体（Google Fonts）：
  - STIX Two Text：400 和 400 italic，替换 Playfair Display。
  - Source Code Pro：400 和 600，替换 Space Mono。
  - Inter 保留。
- 不加暗色模式。
- 官网文案是英文。首屏标题是 "Automating" 加斜体的 "the first step."，命令是 `uv run sag project <repo-url>`。
- 会议只写名称，纯文字：`Open Source · ICSE-NIER '26 · Rio de Janeiro`，放在首屏标题上方，不加会议 logo。
- 现有首屏的介绍文字和三步安装，移到紧接首屏的新区块 "Get started"，纸白底，不参与开场动画。三条命令统一成 `uv run sag …` 的写法：
  - `git clone https://github.com/Codegass/Setup-Agent.git && cd Setup-Agent && uv sync`
  - `uv run sag project https://github.com/apache/commons-cli.git`
  - `uv run sag ui --port 8765`
- 首屏图片总大小 ≤ 300 KB。
- 开启「减少动态效果」或没有 JS 时，直接显示最终画面。开场动画每次加载只播一次，总长约 2.5s。
- 各区块的底色在 paper、iris、ink 之间交替，amber 只做点缀。相邻两个大色块不能用同一种颜色。具体哪个区块用哪种颜色由实现者决定。
- 对比度达到 WCAG AA。

## Review Focus

1. **没有 JS**：标题、命令、人物图都要直接可见。→ Task 2 的 `static markup is complete` 测试。
2. **开启减少动态效果**：首屏首帧就是最终画面，滚动浮现也不发生。→ Task 3 的 reduced-motion 测试。
3. **窄屏（≤ 640px）**：首屏改成竖版，没有横向滚动；页边月坑纹样隐藏。→ Task 4 的目视检查清单。
4. **复制按钮**：搬到 Get started 区块后要照常工作，复制出来的是新的 `uv run` 命令。→ Task 2 的测试。
5. **社交分享卡片**：`og:image` 必须是绝对 URL，否则大多数平台不显示。→ Task 1 的测试。

---

### Task 1: 品牌基础（颜色、字体、图标、分享卡）

**Files:**
- Create: `website/assets/brand/`，包含以下文件：
  - `favicon.svg`、`favicon.ico`、`app-180.png`
  - `share-card.png`
  - `wordmark.svg`、`wordmark-reverse.svg`
  - `figure-560.webp`、`figure-1120.webp`、`figure-mobile-780.webp`
  - `crater-ascii.svg`
  - `cli-figure.txt`
- Modify: `website/index.html`（`<head>`）、`website/css/style.css`（第 1 行的 `@import` 和 `:root`）
- Create: `website/tests/brand-head.test.js`

**Interfaces:**
- Produces 以下 CSS 变量：
  - `--paper`、`--ink`、`--iris`、`--lilac`、`--amber`、`--robe`
  - 现有的 `--bg`、`--fg`、`--fg-dim`、`--fg-faint`、`--accent*`、`--border*` 改成从这六个值派生：
    - `--bg` = paper，`--fg` = ink，`--accent` = iris
    - `--fg-dim`、`--fg-faint` = ink 降低明度，两者都要在 paper 上达到 4.5:1
  - `--display: 'STIX Two Text', Georgia, serif`
  - `--mono: 'Source Code Pro', ui-monospace, monospace`

- [ ] **Step 1: 写失败的测试**

`brand-head.test.js` 读 `index.html` 和 `style.css`，断言：
- 有 `link rel="icon"`，指向 `assets/brand/favicon.svg`。
- 有 `apple-touch-icon`。
- `og:image` 和 `twitter:image` 的值以 `https://www.setupagent.work/assets/brand/share-card.png` 开头。
- `twitter:card` 是 `summary_large_image`。
- `style.css` 里包含 `--paper: #F7F2E8`，不再包含 `#2563eb`、`Playfair Display`、`Space Mono`。
- `assets/brand/` 下列出的每个文件都存在。
- 三张 webp 加起来 ≤ 300 KB。

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd website && node --test tests/brand-head.test.js`
Expected: FAIL

- [ ] **Step 3: 实现**

- webp 用 `cwebp -q 82` 导出：
  - 桌面版从 `assets/brand/moonstep/identity/sag-mark.png` 导出，宽 560 和 1120 两档。
  - 移动版从 `digital/web-hero-mobile.webp` 的人物部分裁切，宽 780。如果裁切效果不好，就用 sag-mark 导出 780 宽代替。
- 素材在 `ui` 分支上没有，从 `main` 的 `assets/brand/moonstep/` 复制。如果 WebUI 计划还没合并，就直接从 `docs/brand/sag-moonstep-kit.zip` 解压。
- 改 `@import`，改 `:root`。

- [ ] **Step 4: 运行全部测试**

Run: `cd website && npm test`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add website/assets/brand website/index.html website/css/style.css website/tests/brand-head.test.js
git commit -m "feat(site): moonstep palette, type, icons and share card"
```

---

### Task 2: 首屏与 Get started 的静态结构

**Files:**
- Modify:
  - `website/index.html`：`<!-- HERO -->` 段，并在其后新增 `<!-- GET STARTED -->` 段
  - `website/css/style.css`：`.hero*`、新增 `.get-started`，以及 `@media (max-width: 640px)` 里的首屏规则
- Create: `website/tests/hero-markup.test.js`

**Interfaces:**
- Produces 下面这些 DOM 钩子，Task 3 依赖它们：
  - `#hero-figure`：右侧色块里的 `<picture>`，带 `srcset`，`alt="A young climber with a staff stepping over a moon crater"`。
  - `#hero-ascii`：`<pre aria-hidden="true" hidden>`，内容是空的，由 JS 填入。
  - `.hero-title .roman`：内容 "Automating"。
  - `.hero-title .italic`：内容 "the first step."。
  - `#hero-cmd`：`<code>`，内容 `uv run sag project <repo-url>`（HTML 里的尖括号要转义）。

- [ ] **Step 1: 写失败的测试**

`hero-markup.test.js` 用正则或简单解析读 `index.html`，断言：

```js
test('static markup is complete', ...)
// 首屏包含 "Automating"、"the first step."、"uv run sag project &lt;repo-url&gt;"，
// 以及 "Open Source &middot; ICSE-NIER '26 &middot; Rio de Janeiro"；
// #hero-figure 有非空 alt 和 srcset，并且没有设置成隐藏。

test('get started keeps the three install steps', ...)
// GET STARTED 段里有三个 .install-step，
// 三条 .cmd 依次是 Global Constraints 里的三条命令，
// 每个 .install-step 都有一个 .cp 按钮；
// hero-sub 的介绍段落在 GET STARTED 段里，不在 HERO 段里。
```

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd website && node --test tests/hero-markup.test.js`
Expected: FAIL

- [ ] **Step 3: 实现**

- 宽屏：左右两栏，左边纸白，右边鸢尾紫，比例大约 58:42，参考 `digital/web-hero.svg`。
  - 左栏从上到下：wordmark 加 "SETUP AGENT" 小字、会议名称一行、标题（`--display`，roman 一行，italic 一行）、一条细线、命令行。
- ≤ 640px：上下堆叠，人物图片切换成 `figure-mobile-780.webp`。
- 用 Task 1 的 wordmark 替换导航里现有的 "Setup Agent" 文字；导航其他部分不动。
- 现有 `main.js` 的复制逻辑用的是 `.cp` 和 `.cmd` 的结构，搬过去以后直接可用。

- [ ] **Step 4: 运行全部测试**

Run: `cd website && npm test`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add website/index.html website/css/style.css website/tests/hero-markup.test.js
git commit -m "feat(site): the hero follows the moonstep key visual; install steps move to Get started"
```

---

### Task 3: 开场动效与滚动浮现

**Files:**
- Create: `website/js/brand.js`
- Modify:
  - `website/index.html`：在 `main.js` 之前加 `<script src="js/brand.js"></script>`；`<html>` 上加 `class="no-js"`，并在 `<head>` 里内联一行把它改成 `js`
  - `website/css/style.css`：`.js .hero-title .italic` 的 clip-path 初始状态、keyframes、`.reveal` 和 `.reveal.in`，以及 `@media (prefers-reduced-motion: reduce)` 规则
- Create: `website/tests/brand-motion.test.js`

**Interfaces:**
- Consumes: Task 2 的 DOM 钩子；`assets/brand/cli-figure.txt`（用 fetch 取，失败时跳过字符画阶段）。
- Produces，通过 `module.exports` 导出：
  - `DENSITY = " .:-=+*#%@"`
  - `scrambleFrame(target: string, progress: number, rand: () => number): string`
    - 输出和 target 等长，空格和换行原样保留。
    - 位置 i 上的字符，如果 `i / target.length < progress` 就落定为 target[i]，否则从 DENSITY 中按 rand 选一个非空格字符。
    - `progress >= 1` 时返回 target。
  - `introTimeline(reduced: boolean): { scrambleMs: number; crossfadeMs: number; titleMs: number; typeMs: number }`
    - reduced 时四个值全为 0。
    - 否则四个值之和在 2300 到 2700 之间，且 `scrambleMs` 最大。

- [ ] **Step 1: 写失败的测试**

`brand-motion.test.js` 沿用 `terminal-buffer.test.js` 的 vm 加载方式：

```js
test('scramble keeps spaces and newlines', ...)  // scrambleFrame("a b\nc", 0, () => 0.5) 第 2 和第 4 个字符不变
test('scramble settles at progress 1', ...)      // 返回值严格等于 target
test('scramble settles left to right', ...)      // progress 0.5 时前半部分等于 target
test('timeline sums to about 2.5s', ...)         // 和在 2300 到 2700 之间
test('reduced motion has no timeline', ...)      // introTimeline(true) 四项都是 0
```

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd website && node --test tests/brand-motion.test.js`
Expected: FAIL

- [ ] **Step 3: 实现 DOM 部分**

- 开场动画：
  1. `#hero-ascii` 取消 hidden，叠在 `#hero-figure` 上方，字色 lilac。用 requestAnimationFrame 在 `scrambleMs` 内把 progress 从 0 推到 1。
  2. 字符画在 `crossfadeMs` 内淡出，同时人物图淡入。
  3. `.italic` 的 clip-path 从 `inset(0 100% 0 0)` 展开到 `inset(0 0 0 0)`，用时 `titleMs`。
  4. `#hero-cmd` 在 `typeMs` 内逐字打出，结尾保留光标。
- reduced-motion（`matchMedia`）或 fetch 失败时，直接显示最终状态。
- `.no-js` 下所有初始隐藏的状态都不生效。
- 滚动浮现：Get started 之后的每个区块加 `.reveal`，由 IntersectionObserver 在进入视口时加 `.in`（opacity 加 12px 位移，400ms），只触发一次。没有 IntersectionObserver 时直接加 `.in`。
- 页边纹样：`crater-ascii.svg` 作为 `aside.crater-margin` 固定在右侧，透明度 0.12，`transform: translateY(scrollY * -0.08)`。≤ 900px 时隐藏；reduced-motion 下不做位移。

- [ ] **Step 4: 运行全部测试**

Run: `cd website && npm test`
Expected: 全部 PASS

- [ ] **Step 5: Commit**

```bash
git add website/js/brand.js website/index.html website/css/style.css website/tests/brand-motion.test.js
git commit -m "feat(site): the figure settles from characters into paint; sections rise in"
```

---

### Task 4: 各区块配色、旧素材清理与目视验证

**Files:**
- Modify: `website/css/style.css`：results、key finding、demo、features、architecture、team、citation、footer 的底色和文字色；`.demo-side`
- Delete: `website/assets/banner2.webp`
- Test: `website/tests/brand-head.test.js`（追加）

- [ ] **Step 1: 写失败的测试**

在 `brand-head.test.js` 里追加两条：
- `style.css` 和 `index.html` 都不再引用 `banner2.webp`。
- 除 `:root` 以外，`style.css` 不再出现 `#2563eb`、`#3b82f6`、`#dbeafe`、`#eff6ff`、`#94a3b8`。

- [ ] **Step 2: 运行测试，确认失败**

Run: `cd website && node --test tests/brand-head.test.js`
Expected: FAIL

- [ ] **Step 3: 实现**

- 按 Global Constraints 的配色节奏给各区块分配底色。
- `.demo-side` 原来用 banner2 作背景，改成 ink 底上放 `crater-ascii.svg`，颜色用 lilac。
- 架构图里的蓝色强调改成 iris。
- 终端光标改成 amber。

- [ ] **Step 4: 测试与目视验证**

Run: `cd website && npm test`
Expected: 全部 PASS

然后用 `npx vite` 打开，分别在 1440px 和 375px 宽度下截图，确认以下几点：
- 开场动画一次播完，大约 2.5s。
- 标题斜体部分是写出来的效果。
- 命令逐字打出。
- 复制按钮复制出 `uv run` 命令。
- 375px 下没有横向滚动。
- 关掉 JS、开启 reduced-motion 时，各确认一次能看到最终画面。
- 用浏览器开发者工具的对比度检查，抽查每种底色上的正文。

截图存到 `output/brand-website-20261204/`。

- [ ] **Step 5: Commit，开 PR，挑到 main**

```bash
git add website
git commit -m "feat(site): sections alternate paper, iris and ink; the old banner goes"
git push -u origin AA/brand-website
gh pr create --base ui --title "Website: moonstep brand" --body "<截图 + 对比度抽查 + 说明合并即上线>"
git switch -c AA/brand-website-main origin/main
git cherry-pick <本分支在 origin/ui 之后的全部提交>
```

如果 cherry-pick 有冲突，先停下来报告，不要自己解决。PR 开好后，**不合并**。
