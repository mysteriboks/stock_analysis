# Equity Lens — UI & Interaction Specification

**Scope:** Local single-user SPA (`src/stock_analysis/web/`) + embedded HTML report theme sync (`src/stock_analysis/tools/report_tools.py`).  
**Constraint:** Zero-build architecture — pure HTML, CSS, and native ES modules with Chart.js 4.4.1 and bundled `InterVariable.woff2`. No bundler, npm pipeline, or framework runtime.

---

## 1. Visual Design System (`static/css/app.css`)

### 1.1 Color Tokens (`[data-theme="light"]` default & `[data-theme="dark"]`)
Replace the harsh dark-navy sidebar vs. flat light canvas split with a unified, stepped surface hierarchy:

| Token | Light | Dark | Role |
|---|---|---|---|
| `--bg` | `#f6f8fb` | `#080d16` | Page canvas |
| `--rail` | `#f0f3f8` | `#0b111d` | Sidebar surface (1px `--border` right divider) |
| `--rail-text` | `#3b4a61` | `#8fa3bf` | Sidebar nav links |
| `--rail-text-strong` | `#0f172a` | `#f1f5f9` | Active/hovered nav & brand |
| `--rail-active` | `#e2e8f4` | `#17253b` | Active nav item fill |
| `--surface` | `#ffffff` | `#0f1724` | Primary cards & panels |
| `--surface-elevated` | `#ffffff` | `#141e30` | Elevated cards, drawer, command palette, toasts |
| `--surface-2` | `#eef2f7` | `#162133` | Subtle fills, chips, tab tracks, hover rows |
| `--inset` | `#f8fafc` | `#0b121e` | Nested/inset wells |
| `--border` | `#e3e8f0` | `rgba(255,255,255,0.08)` | Hairline borders |
| `--border-strong` | `#cbd5e1` | `rgba(255,255,255,0.16)` | Inputs, interactive card hover |
| `--text` | `#0f172a` | `#f1f5f9` | Primary ink |
| `--text-2` | `#475569` | `#94a3b8` | Secondary copy |
| `--text-3` | `#64748b` | `#64748b` | Micro labels, timestamps |
| `--accent` | `#3b6ef5` | `#5b8cff` | Primary action & focus accent |
| `--accent-2` | `#6366f1` | `#818cf8` | Secondary gradient stop |
| `--accent-soft` | `rgba(59,110,245,0.10)` | `rgba(91,140,255,0.14)` | Focus rings & highlight tint |
| `--pos` / `--pos-bg` | `#059669` / `#d1fae5` | `#34d399` / `rgba(16,185,129,0.16)` | Bullish / Buy / Positive |
| `--warn` / `--warn-bg` | `#d97706` / `#fef3c7` | `#fbbf24` / `rgba(245,158,11,0.16)` | Hold / Caution / Aging |
| `--neg` / `--neg-bg` | `#e11d48` / `#ffe4e6` | `#fb7185` / `rgba(244,63,94,0.16)` | Bearish / Sell / Negative |

Elevated surfaces in dark mode include a subtle top-edge inner highlight (`inset 0 1px 0 rgba(255,255,255,0.05)`) for crisp separation without heavy drop shadows.

### 1.2 Typography Scale & Rhythm
- Font stack: `"Inter var", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif`.
- All numeric figures, tables, prices, KPI tiles, and percentages enforce `font-variant-numeric: tabular-nums` (`.num`).
- `.hero-price`: `clamp(28px, 3vw, 34px)`, weight `700`, `letter-spacing: -0.03em`.
- `.page-title`: `24px`, weight `700`, `letter-spacing: -0.02em`.
- `.micro-label`: `11px`, weight `600`, `text-transform: uppercase`, `letter-spacing: 0.06em`, `color: var(--text-3)`.

### 1.3 Motion
- View transitions use `@keyframes viewIn` (`opacity: 0; translateY(6px)` → `none`, `200ms ease`).
- Interactive cards lift subtly (`translateY(-2px)`) with border strengthening on hover.
- `@media (prefers-reduced-motion: reduce)` disables transitions and animations globally.

---

## 2. Shell, SVG Sprite & Theme Sync Contract

### 2.1 Navigation & SVG Sprite (`templates/index.html`)
- Inline a hidden `<svg class="hidden" aria-hidden="true">` sprite containing `<symbol>` definitions:
  - `ic-chart` (New Analysis), `ic-clock` (History), `ic-trophy` (Scorecard), `ic-eye` (Watchlist), `ic-briefcase` (Portfolio), `ic-compare` (Compare), `ic-bell` (Alerts), `ic-bolt` (Automation — distinct from Settings), `ic-gear` (Settings), `ic-search`, `ic-sun`, `ic-moon`, `ic-refresh`, `ic-close`, `ic-external`, `ic-pdf`, `ic-back`.
- Sidebar chrome:
  1. Brand header (`Equity Lens`).
  2. Quick-search trigger button (`#cmd-trigger`) displaying `Search / Jump` + `Ctrl+K` keycap hint.
  3. 9 primary nav links using `<svg><use href="#ic-..."></use></svg>`.
  4. Persistent `#job-pill` slot above `#theme-toggle` (mirrored on mobile via `#job-pill-mobile` in `.topbar-mobile`).
- Toolbar inputs use `.toolbar` and `.toolbar-group` classes instead of inline `style="..."` overrides.

### 2.2 Live Theme Sync (`app.js`, `history.js`, `report_tools.py`)
- `#report-frame` keeps `sandbox="allow-same-origin"` (scripts remain disabled).
- `syncReportFrameTheme()` in `app.js` applies `frame.contentDocument?.documentElement?.setAttribute("data-theme", activeTheme)` inside a `try/catch` on both `#report-frame` `load` and every `toggleTheme()` call.
- `report_tools.py`'s `_HTML_TEMPLATE` defines `[data-theme="dark"]` CSS variable overrides on `:root[data-theme="dark"]` while keeping `:root` light defaults untouched for standalone files and Typst PDF output.
- `history.js` subscribes to `window.addEventListener("themechange", ...)` and redraws visible sparklines when `#view-history.is-active`.

---

## 3. Shared UI Primitives (`static/js/ui.js`)

All 9 views share one primitive module; native `alert()` and `window.confirm()` are forbidden across `static/js/*.js`.

1. **`toast(message, { tone = "info", actionLabel = null, onAction = null, duration = 4200 } = {})`**
   - Mounts into `#toast-stack` (bottom-right on desktop, bottom-center on mobile).
   - `tone`: `"info" | "success" | "warn" | "error"`.
   - Optional action button (e.g., `"Undo"`) invokes `onAction()` and dismisses immediately.
2. **`confirmModal({ title, body, confirmLabel = "Confirm", cancelLabel = "Cancel", tone = "primary" }) => Promise<boolean>`**
   - Backed by a reusable native `<dialog class="modal-dialog">` with Escape and backdrop dismissal resolving `false`.
3. **`emptyState({ icon = "ic-chart", title, subtitle = "", actionLabel = null, onAction = null }) => HTMLElement`**
   - Renders `.empty-card` with sprite icon, heading, explanation, and optional primary/secondary CTA button.
4. **`skeletonCards(count = 4)` / `skeletonRows(count = 4, colspan = 7)`**
   - Uniform shimmer placeholders during initial fetch.

---

## 4. Interactive Patterns

1. **Persistent Job Pill (`analyze.js` + `app.js`):**
   - `analyze.js` dispatches `CustomEvent("jobchange", { detail: { activeJob, queueCount } })` on every `tick()` and terminal state change.
   - `app.js` renders `#job-pill` whenever a run is active or queued: pulsing dot, symbol, current stage, mini progress bar (`0–100%`), queued count badge, click-to-open `#/new`, and direct Cancel action.
2. **Global Command Palette (`static/js/commandPalette.js`):**
   - Triggered via `Ctrl+K` / `Cmd+K`, `/` (outside form inputs), or `#cmd-trigger`.
   - `<dialog class="cmd-palette">` with live filtering, `ArrowUp`/`ArrowDown`/`Enter`/`Escape` keyboard navigation.
   - Indexes: all 9 views, quick actions (*Toggle theme*, *Refresh current report* when viewing a report), analyzed tickers from `/api/history` (lazy-cached), and a dynamic **"Analyze `<SYM>` now"** fallback when the query matches `^[A-Za-z0-9.-]{1,10}$`.
3. **Bento Overview & Price Target Range Bar (`dashboard.js`):**
   - `.bento-hero` pairs company identity/favicon monogram, hero price, YTD/target delta pill, and thesis summary on the left with the Verdict badge, confidence meter, and a **Bear → Current → Base → Bull** horizontal target range bar on the right.
   - `keyTiles` / `etfTiles` include a 52-week range position bar when `low_52w`, `high_52w`, and `current_price` are available.
4. **Interactive Price Chart (`priceChart.js`, `dashboard.js`):**
   - Synchronized vertical crosshair plugin + `interaction: { mode: "index", intersect: false }` tooltip showing formatted prices (or indexed `%` for multi-symbol comparison) and period return vs. first bar.
   - Client-side **SMA 20 / SMA 50 / SMA 200** toggle chips computed from loaded bars; period and active SMAs persist in `localStorage`.
5. **What-If Valuation Explorer (`dashboard.js`):**
   - Collapsible `.whatif-panel` rendered on stock reports with `valuation_scenarios`.
   - Sliders for **Discount Rate / WACC** (`6.0%–15.0%`), **Terminal Growth** (`1.0%–4.5%`), and **5-Yr FCF Growth** (`-5.0%–30.0%`).
   - Live recalculation on `input` against Base-case anchor (guarding `wacc <= terminalGrowth` with an inline warning), showing implied per-share value, upside `%`, and comparison bar vs. current price and Base case.
6. **Ticker Quick-View Drawer (`static/js/drawer.js`):**
   - `openTickerDrawer(symbol)` opens a right-hand slide-over `.drawer` fetching `/api/history` + `/api/reports/<SYM>/chart` (degrading cleanly when no report exists yet).
   - Shows sparkline, verdict, price vs. target, key stats, and one-click **Open Report**, **Refresh**, **Add to Watchlist**, and **Compare**.
   - Wired to ticker triggers in **Watchlist**, **Portfolio**, **Scorecard**, and **Alerts**.
7. **Alive Lists (`history.js`, `watchlist.js`):**
   - History toolbar includes verdict filter chips (`All`, `Buy`, `Hold`, `Sell`, `ETF`) alongside search and sort; cards expose hover quick-actions (*Open*, *Compare*, *Refresh*).
   - Watchlist row removal updates optimistically with an **Undo** toast that restores the row via `POST /api/watchlist`.

---

## 5. Per-View Consistency Checklist

| View | Required Elements |
|---|---|
| **New Analysis** | Unified card form, live stepper + `#job-pill` broadcast, `confirmModal` on 409 cooldown |
| **Report Overview** | `.bento-hero` + Target Range Bar, 52w range tile bar, crosshair + SMA price chart, What-If DCF explorer, `#report-frame` theme sync |
| **History** | Verdict filter chips, `.toolbar` search/sort, live-rethemed sparklines, hover quick-actions, `emptyState` CTA |
| **Scorecard** | Stat cards + styled table with clickable ticker drawer triggers, `emptyState` CTA |
| **Watchlist** | `.toolbar` filter, drawer trigger on symbol, toast notifications (no `alert`), optimistic remove + Undo |
| **Portfolio** | Drawer trigger on positions/transactions, toast errors, `emptyState` CTAs |
| **Compare** | Shared crosshair price chart, `symbolChipInput`, clickable drawer/report symbols, `emptyState` |
| **Alerts** | Toast/inline feedback, drawer trigger on alert symbols, `emptyState` |
| **Automation & Settings** | Distinct Automation bolt icon, toast feedback on CRUD/validation errors, consistent `.toolbar`/`.panel` spacing |
