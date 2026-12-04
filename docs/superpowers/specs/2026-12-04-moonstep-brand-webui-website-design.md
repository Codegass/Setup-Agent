# 探步品牌落地：WebUI 与官网（设计，2026-12-04）

状态：待 Chenhao 审定。审阅者提出的七个问题已全部处理：两个由 Chenhao 定，五个由我定，文中分别标了「Chenhao 定」和「我的决定」。

依据：品牌包 `docs/brand/sag-moonstep-kit.zip`（已解压到 `assets/brand/moonstep/`，内容一致），尤其是 `guide/brand-guide-zh.pdf`、`system/palette.css`、`overview.png`。

## 1. 为什么做

SAG 有了新的视觉识别「探步」：雅典青年拄杖迈过月坑，主张是 *Automating the first step.*。WebUI 和官网现在都是蓝色主色、冷灰底，和新品牌没有关系。这次把两边**整体换成品牌风**，让人一眼认出是同一个产品，同时**加入更多动效**，让品牌「活」起来。

## 2. 目标、非目标、反目标

**目标**
- WebUI 和官网都换成品牌的颜色、字体和标志。WebUI 亮色以纸白为底，暗色以墨紫为底。官网不加暗色模式，它本身就有纸白、鸢尾紫、墨紫交替的色块（我的决定）。
- WebUI 在三个时刻出现品牌动画：首次加载、有任务在运行、成功落地。其他地方的动效只服务于状态变化。
- 官网首屏照品牌包的网页主视觉重做，并有一段开场动效：字符画人物落定后变成油彩原图。
- 两边的调色板来自同一份品牌变量，取值一致。

**非目标**
- 不重排 WebUI 的布局，不改信息结构。2026-06 工作台改版留下的骨架（侧栏、详情页、各个分面）保持不动。
- 不改界面文案的意思，界面仍然是英文（见记忆中的 copy 规则）。只有品牌标语这类品牌元素可以新加。
- 不在 CLI 终端里加字符画横幅。品牌包里有 `cli-figure.txt`，但那是另一件事。
- 不做新的人物原画或逐帧动画。只用品牌包已有的图和字符画。

**反目标（即使技术上完成了也算失败的情况）**
- 盯一个跑二十分钟的任务时，界面上一直有东西在动，分散注意力。
- 状态之间分不清，尤其是「需关注」和装饰用的琥珀橘看起来一样。
- 文字对比度低于 WCAG AA：正文 4.5:1，大字和图形 3:1。
- 关掉 JS 或开启「减少动态效果」时，内容看不到或要等动画播完。
- 官网首屏明显变慢。首屏图片要做成网页尺寸，不能直接用 2 MB 的原图。

## 3. 约束（看代码时确认过）

- **WebUI**：
  - 技术栈是 Vite + React 18 + Tailwind v4 + shadcn。设计变量在 `webui/src/styles.css` 的 `:root` 和 `.dark` 里。
  - 状态色是一套语义词汇（`--status-{idle,running,success,failed,attention}` 加 `-soft` / `-border`），由 `components/common/status.ts` 映射。
  - 构建产物输出到 `src/sag/web/static/` 并提交进仓库。改完要重新构建，并把产物一起提交。
  - `sag ui` 在本机或离线环境运行，**字体必须打包进来，不能用 CDN**。现有做法是 `@fontsource-variable/inter`。
  - 已有一条全局 `prefers-reduced-motion` 规则（`styles.css` 末尾），新加的动效要符合它。
- **官网**：
  - `website/` 是静态页（`index.html`、`css/style.css`、`js/main.js`）。字体通过 Google Fonts 加载。
  - `.github/workflows/pages.yml` **只在推到 `ui` 分支时**，把 `./website` 原样上传到 GitHub Pages（setupagent.work），不跑 `vite build`。
  - 所以官网用到的图片必须放在 `website/` 里面，上线要经过 `ui` 分支。
- **设计系统包**：`ds-bundle/` 是从 WebUI 组件同步出来的设计系统包，不进 git。设计变量改完后要重新同步一次。
- **分支**：当前分支 `AA/code-mode-routing` 上有无关的未提交改动，这次工作不在它上面做。
  - WebUI 的改动从 `main` 开新分支。
  - `ui` 不在 `main` 的历史里：它有 4 个 `main` 没有的提交，同时落后 1138 个提交。两边的 `website/` 目前完全一致。官网按下面的方式处理（Chenhao 定）：
    - 从 `origin/ui` 开分支，只改 `website/`。
    - 向 `ui` 开 PR，然后停下，由 Chenhao 合并上线。
    - 同样的提交再挑到 `main`，保持两边的 `website/` 一致。
    - 实现方不推 `ui`，也不重置 `ui`。

## 4. 考虑过的做法

| 做法 | 内容 | 取舍 |
|---|---|---|
| A. 只换设计变量和字体 | 颜色、字体、标志、favicon 全换，组件一处不动 | 最便宜、好回退；但 WebUI 只是「换了个色」，人物和衬线标题基本见不到 |
| **B. A 再加几处品牌时刻（选定）** | 在 A 的基础上，WebUI 加入加载、运行中、成功、空状态、报告页这几处品牌时刻；官网首屏照主视觉重做 | 品牌辨识度和工作台可用性之间最平衡 |
| C. 按品牌重新设计 WebUI 布局 | 重排布局 | 刚做完工作台改版，成本高、容易伤到使用效率，品牌感和 B 差别不大，放弃 |

Chenhao 选了 B，并要求更多动效。品牌动画只放在三个时刻（加载、运行中、成功），不常驻。这一点 Chenhao 同意了。

## 5. 共用的品牌基础

**颜色**：取自 `assets/brand/moonstep/system/palette.css`。

| 名称 | 值 | 用途 |
|---|---|---|
| 纸白 paper | `#F7F2E8` | 亮色底 |
| 墨紫 ink | `#261D35` | 正文；暗色底 |
| 鸢尾紫 iris | `#544083` | 主色、大面积色块 |
| 月尘紫 lilac | `#C5B4D7` | 柔和强调；暗色下的主色 |
| 琥珀橘 amber | `#F4A458` | **只做装饰和品牌强调，不表示任何状态** |
| 袍白 robe | `#FFF6E7` | 高光；亮色卡片面 |

**字体**（按手册）：
- 展示标题用 STIX Two Text，正体起句，动作那几个词用斜体。
- 界面和正文用 Inter。
- 命令和字符画用 Source Code Pro（替换 WebUI 现在的系统等宽字体和官网的 Space Mono）。

**素材**：
- `assets/brand/moonstep/` 作为原件提交进仓库。`readme-snippet.md` 里写的引用路径就是它。
- WebUI 和官网各自复制所需文件，并压成网页尺寸（webp，按实际显示尺寸的 2 倍出图）。

## 6. WebUI

### 6.1 设计变量

亮色：
- `--background` 用纸白，`--card` / `--popover` 用袍白或比纸白更亮的暖白，要保证卡片和底色分得出层次。
- `--foreground` 用墨紫。`--muted-foreground` 是墨紫降低明度后的版本，需达到 AA。
- `--primary` 和 `--ring` 用鸢尾紫。
- `--secondary` / `--muted` / `--accent` 用纸白和月尘紫之间的浅色。
- `--border` / `--input` 用墨紫约 12% 的透明度。

暗色：
- 底色用比墨紫更深一档的颜色，往上依次是 card 和 muted，各自略亮，保持现有的层次关系。
- 文字用纸白，`--primary` 用月尘紫（鸢尾紫在墨紫底上对比度不够）。

日志和终端区域：
- `--code-surface` 两种模式下都用深墨紫，`--code-foreground` 用纸白偏灰。

状态色（含义不变，色调调暖，和纸白协调）：

| 状态 | 方向 |
|---|---|
| idle | 暖灰（墨紫去饱和） |
| running | 偏冷的靛蓝，和鸢尾紫主色在色相上明显分开 |
| success | 清楚的绿，略偏暖 |
| failed | 砖红 |
| attention | **深赭色**，比琥珀橘暗一大截、色相更偏黄褐，放在一起不会被认成同一种颜色 |

每种状态的文字色、`-soft`、`-border` 在亮暗两种模式下都要过 AA。

角色色 advisor（`main` 上有 `--advisor` / `--advisor-soft`，色相 305，`TurnRow`、`ActionDetailModal`、`IterationUsage` 在用）：
- 鸢尾紫的色相约 296，和现在的 advisor 几乎分不开。
- 我的决定：advisor 改用鸢尾紫，暗色下用月尘紫，让 advisor 的轮次带品牌色。普通轮次不再用 `text-primary`，改用 `text-foreground`。
- 这样两种轮次仍然分得开，也不会多出一种新色相。

### 6.2 字体

- 打包 Source Code Pro 和 STIX Two Text，Inter 保留。
- `font-mono` 指向 Source Code Pro。
- STIX 只用在这几处：
  - 空状态标题
  - 加载页
  - ReportDoc 的标题层级
  - DetailHeader 里的项目名（这一处由实现者看效果决定，我倾向用）
- 表格、分面、徽章、读数一律用 Inter 或等宽字体。

### 6.3 品牌元素

1. **导航栏标志**：`NavBar` 里的等宽小字 "SAG Workbench" 换成 `sag-mark-small.svg` 加字标（SAG ｜ WORKBENCH）。`webui/index.html` 换上品牌 favicon 全套。
2. **首次加载**：仪表盘数据还没回来时（目前侧栏显示 `RailSkeleton`），主区域把 `cli-figure.txt` 一行一行画出来，约 1.2 秒画完后停住。数据一到立刻切走，不等动画播完。
3. **运行中指示**：有工作区在运行时，导航栏标志旁边出现一条很窄的月坑字符画（取自 `crater-ascii.txt`），字符密度缓慢流动，类似字符级的 shimmer。没有任务运行时，这条字符画静止或隐藏。不画新的人物行走帧。
4. **成功落地**：只在本次页面打开期间、亲眼看到某个会话从运行变成成功时触发。对应的侧栏行和 ResultBand 播一次不超过 1 秒的琥珀橘光带划过，同时勾号落定。打开页面时已经是成功状态的会话不播。
   - 「成功」的判定（我的决定）：该会话在本次页面打开期间被看到过运行；之后某次轮询里，`result.verdict === "success"`，并且 `needsAttention()` 为 false。在两个条件第一次同时成立的那次轮询触发。
   - 侧栏标着「需关注」的会话不庆祝。结果卡比状态晚一次轮询到达也没关系，以两个条件都满足为准。
5. **空状态**："Select a workspace" 这一屏放一张小尺寸的油彩人物，标题用 STIX，副文案照旧。"This workspace has no execution session yet." 用同样的版式，只是不放图，或者放更小的图。
6. **报告页**：ReportDoc 改成阅读版式：STIX 标题、限制行宽。亮色下用纸白或袍白底，暗色下跟随暗色的层次，不在暗界面里嵌一块亮面板（我的决定）。

### 6.4 动效体系

- **状态过渡**：150–250ms，统一缓动曲线。用在分面切换（淡入淡出）、卡片和面板出现、侧栏行高亮（现有的 `highlightedWorkspaces`）、对话框（沿用现有的 `dialog-pop`）。
- **数值变化**：TestBar 的填充在数值变化时做动画。ResultBand 和摘要里的数字在首次出现和变化时递增。
- **不加动效的地方**：日志、终端、模块表、测试明细、导航栏读数（Docker / RAM / Load）。
- **减少动态效果**：开启后，第 2 到第 4 条品牌动画直接显示最终画面；过渡沿用现有的全局规则。

## 7. 官网

### 7.1 基础

- Playfair Display 换成 STIX Two Text，Space Mono 换成 Source Code Pro，Inter 保留。继续用 Google Fonts。
- `:root` 里的变量改成品牌色，蓝色 accent 全部换掉。
- 保留现有的报纸式网格（`.g` / `.gc`），线条改用墨紫 12%。
- 各区块（results、demo、features、architecture）的内容不动，背景按品牌包里的色块节奏交替：纸白、鸢尾紫、墨紫，琥珀橘点缀。哪个区块用哪种底色由实现者决定，但不要连续两个大色块用同一种颜色。
- 头部加 favicon、apple-touch-icon，`og:image` 和 Twitter 卡片指向 `share-card.png`，标题沿用现有的。

### 7.2 首屏

- **用 HTML 重做主视觉，不直接贴 `web-hero.webp`**：
  - 左侧纸白，放标志（SAG ｜ SETUP AGENT）、标题 "Automating" 和斜体的 *the first step.*、一根细线，下面是命令 `uv run sag project <repo-url>`。
  - 右侧鸢尾紫色块里放油彩人物，从 identity 原图导出透明底的 webp。
- **窄屏**改成竖版，参考 `web-hero-mobile`。
- **现有首屏内容**（Chenhao 定）：
  - 会议只写名称，纯文字，不加会议 logo 或图标：一行小字 "Open Source · ICSE-NIER '26 · Rio de Janeiro"，放在首屏标题上方（Chenhao 定）。
  - 介绍文字和三步安装（含复制按钮和 `sag ui --port 8765`）移到紧接首屏的新区块 "Get started"，纸白底，不参与开场动画。
  - 安装区块里的命令统一成 `uv run sag …` 的写法，和首屏那条一致。
- **开场动效**（每次加载只播一次，总长约 2.5 秒）：
  1. 右侧色块里先出现 `cli-figure.txt` 的字符画。字符从乱码逐个落定成人物，类似 scramble 效果。
  2. 字符画淡出，油彩人物淡入。
  3. 左侧 "Automating" 先出现，斜体 *the first step.* 像笔迹一样从左往右写出（clip-path 遮罩展开）。
  4. 命令逐字打出，复用现有 `js/main.js` 和 terminal-buffer 的打字逻辑。
- **减少动态效果或没有 JS**：直接显示最终画面。标题和命令写在 HTML 里，JS 只负责动画。

### 7.3 滚动

- 各区块进入视口时轻微上浮并淡入，用 IntersectionObserver，只触发一次。
- 月坑字符画（`crater-ascii.svg` 或 txt）作为页边纹样，随滚动有轻微视差。窄屏不显示。

### 7.4 README

按 `readme-snippet.md` 把明暗两版横幅加到根目录 README 顶部。

## 8. 验证

- WebUI：
  - `npm test`（vitest）全部通过。测试里断言类名或颜色的地方，按新的设计变量更新。
  - 重新构建 `src/sag/web/static/`。
  - 在浏览器里检查亮色、暗色、窄屏三种情况，并检查减少动态效果。
  - 覆盖以下状态：运行中、成功、失败、需关注、空状态，以及从运行到成功的现场切换。
  - 做法（我的决定）：只在前端开发模式下加一个模拟数据开关，`demo_data.py` 和后端测试不动。`main` 上的演示数据只有一个已经完成的工作区，状态也不会变，演示不了成功落地的动画。
- 官网：
  - `npm test` 通过。
  - 在桌面和手机宽度下各看一遍首屏动效。
  - 关掉 JS、开启减少动态效果时，各确认一次能看到最终画面。
  - 首屏图片总大小控制在约 300 KB 以内。
- 对比度：把两边所有文字和背景的组合逐一算一遍，结果附在 PR 里。
- 之后重新同步 `ds-bundle`。

## 9. 留给实现者决定的

- 具体的 oklch 数值，前提是满足第 6.1 节的方向和 AA 要求。
- 动画用 CSS keyframes、Web Animations API 还是小段 JS，不引入大型动画库。
- 字符 scramble 的节奏和字符集。
- 官网各区块用哪种底色。
- 动画触发的阈值和时长微调，只要在上面给出的上限之内。

## 10. 分工与顺序

WebUI 和官网互相独立，唯一共享的是第 5 节的品牌基础（调色板、字体、素材）。可以拆成两份计划，按任意顺序或同时做：

- 官网：从 `ui` 开分支，向 `ui` 开 PR，由 Chenhao 合并上线，再把同样的提交挑到 `main`（见第 3 节）。
- WebUI：从 `main` 开分支，随 `main` 发布。

README 横幅（第 7.4 节）和 `assets/brand/moonstep/` 原件随 WebUI 的分支进 `main`。
