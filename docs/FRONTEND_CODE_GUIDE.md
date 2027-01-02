# Frontend code guide

Written Dec 23, 2026, and updated Dec 24, 2026, for `main` after PR #11 (model dropdowns grouped by provider, premium-only models, and model pickers for scheduled runs). The [Backend code guide](BACKEND_CODE_GUIDE.md), [AWS infrastructure and deploy guide](AWS_DEPLOY_GUIDE.md) and [Docker guide](DOCKER_GUIDE.md) cover the rest.

## How to read this guide

The frontend is a single-page React 19 app, built with Vite and TypeScript, of about 3,300 lines in `frontend/`. It only ever talks to its own origin: every data call goes to a path under `/api/`, which Vite forwards to FastAPI on port 8000 when you run locally, and which CloudFront forwards to API Gateway in AWS. Clerk handles sign-in, TanStack Query fetches and caches server data, React Router picks the page, and uPlot draws the one chart.

This guide covers the `main` branch after PR #11. Each file gets what it does, how it connects to the rest and to the backend, and anything worth knowing before you change or deploy it.

```mermaid
flowchart TD
  M["main.tsx: providers<br/>Router, Clerk and TanStack Query wrap the app"] --> A["App.tsx: route table"]
  A --> P["Public pages (signed out)<br/>/, /login, /signup"]
  A --> G["AuthGate.tsx: RequireAuth<br/>signed out: redirect to /login<br/>POST /api/me, then StylePicker if not onboarded"]
  G --> L["Layout.tsx shell + pages<br/>Home, Strategy, Schedule, Settings"]
  L --> H["hooks.ts: TanStack Query hooks<br/>cache, 30 s and 3 s polling, refetch after saves"]
  H --> API["api.ts: useApi()<br/>adds the Clerk JWT, throws ApiError"]
  API -- "same-origin fetch to /api/..." --> V["Local: Vite proxy to FastAPI on port 8000"]
  API -- "same-origin fetch to /api/..." --> C["AWS: CloudFront to API Gateway, then Lambda"]
```

Signed-out visitors only see the public pages. Everything else passes the guard, then every data call goes through a hook in `hooks.ts` and the one `useApi()` function in `api.ts`.

### The five files worth reading first

1. `src/main.tsx`: wraps the app in its providers (router, Clerk, TanStack Query) and sets the query defaults.
2. `src/App.tsx`: the whole route table in 40 lines.
3. `src/components/AuthGate.tsx`: the sign-in guards and the first-run onboarding check.
4. `src/api.ts`: the TypeScript types that mirror the backend’s JSON, and the one function that adds the Clerk token to every call.
5. `src/hooks.ts`: every query and mutation the pages use, including the polling rules.

After those, `src/pages/Home.tsx` shows how a page uses the hooks and components together.

### Folder map

| Path | What lives there |
| --- | --- |
| `frontend/` (top level) | Build and tool config: `package.json`, `vite.config.ts`, `tsconfig.json`, `eslint.config.js`, `index.html`, `.env.example` |
| `src/` | Entry point, routes, API client, data hooks, formatting and theme helpers, global CSS |
| `src/pages/` | One file per screen: public pages, style picker, dashboard, strategy, schedule, settings |
| `src/components/` | Shared pieces: route guards, app shell, footer, icons, chart, heatmap, trades list, activity log, the Trace card, model dropdown options |
| `src/assets/` | Three SVG illustrations for the public pages and dashboard header |
| `src/test/` | Vitest and Testing Library tests, with a shared render helper |
| `public/` | `favicon.svg`, copied as is into the build |

## Frontend

The files are in reading order: build config, then the entry point and routing, the data layer, pages, shared components, styles and assets, and tests. Every page reaches the backend the same way: page → hook in `hooks.ts` → `useApi()` in `api.ts` → `fetch('/api/...')` with a Clerk bearer token.

### 1. Build and tool config

**`package.json`**: names the app, pins every dependency to an exact version, and needs Node 22 or later. Six runtime libraries: `react` and `react-dom` 19, `react-router-dom` 7, `@tanstack/react-query` 5, `@clerk/react` 6 and `uplot`. The scripts are what CI runs: `dev` (Vite dev server), `build` (type check with `tsc --noEmit`, then `vite build` into `dist/`), `lint`, `typecheck` and `test` (Vitest, once). `scripts/check.sh` at the repo root runs lint, typecheck, tests and a build in that order.

**`vite.config.ts`**: the dev server runs on port 5173 and proxies any `/api` request to `http://127.0.0.1:8000`, so the browser never makes a cross-origin call and the backend needs no CORS setup. That same-origin idea carries into AWS, where CloudFront routes `/api/*` to API Gateway and everything else to the S3 bucket. The `build` block writes to `dist/` with no source maps, and the `test` block tells Vitest to use jsdom, load `src/test/setup.ts`, and skip CSS.

**`tsconfig.json`**: strict TypeScript, ES2022, `moduleResolution: bundler` (Vite resolves imports, `tsc` only type checks). `noUnusedLocals` and `noUnusedParameters` are on, so an unused import fails the build. The `types` line brings in `import.meta.env` typing from Vite and the global `describe` and `it` from Vitest.

**`eslint.config.js`**: flat config with the recommended JavaScript and TypeScript rules plus the React hooks rules. `rules-of-hooks` is an error and `exhaustive-deps` is a warning.

**`index.html`**: the one HTML page. It has an empty `<div id="root">`, loads `/src/main.tsx` as a module, and starts with `data-theme="dark"` on `<html>` so the page doesn’t flash before the saved theme is applied.

**`.env.example`**: copy it to `frontend/.env.local`. It holds two public values, not secrets: `VITE_CLERK_PUBLISHABLE_KEY` (your Clerk instance’s `pk_test_` or `pk_live_` key) and `VITE_CLERK_JWT_TEMPLATE` (the name of the Clerk JWT template, default `portfolio-manager`). Anything named `VITE_*` is baked into the JavaScript at build time, so changing it means rebuilding. In AWS the deploy workflow sets both from GitHub secrets before `npm run build`.

**`public/favicon.svg`**: the tab icon, copied as is. **`package-lock.json`**: generated by npm, don’t edit by hand.

### 2. Entry point and routing

**`src/main.tsx`**: where the app starts. In order, it:

1. Applies the saved light or dark theme (from `theme.ts`) before anything renders.
2. Reads `VITE_CLERK_PUBLISHABLE_KEY`. If it’s missing, it renders a one-line error instead of the app, which is the first thing to check if you ever see a blank page in AWS.
3. Creates one `QueryClient` with two defaults: data counts as fresh for 10 seconds, and a failed query retries up to 2 times, but never on a 4xx `ApiError` (a 401 or 404 won’t get better by retrying).
4. Renders the provider stack, outside in: `StrictMode` → `BrowserRouter` → `ClerkWithRouter` → `QueryClientProvider` → `AppRoutes`.

`ClerkWithRouter` is a small wrapper that hands React Router’s `navigate` to Clerk (`routerPush` and `routerReplace`), so Clerk’s own redirects move between pages without a full reload. It also tells Clerk where the app’s sign-in and sign-up pages live (`/login`, `/signup`), and where to land after sign-in (`/home`) and sign-out (`/`). `StrictMode` runs effects twice in development only, so you may see each API call twice locally; that doesn’t happen in the built app.

**`src/App.tsx`**: the route table. Three public routes (`/`, `/login/*`, `/signup/*`) are wrapped in `RedirectIfSignedIn`, so a signed-in user who opens them goes straight to `/home`. The `/*` on login and signup lets Clerk’s components use sub-paths such as `/login/factor-one` for its multi-step flows. The four app routes (`/home`, `/strategy`, `/schedule`, `/settings`) sit inside two layout routes: `RequireAuth` (guard and onboarding) and then `Layout` (sidebar shell). Anything else redirects to `/`. To add a page, add a file under `pages/`, a `<Route>` here, and a `NavLink` in `Layout.tsx`.

**`src/components/AuthGate.tsx`**: the guards. It sits under components but it’s really part of routing.

- `RequireAuth` waits for Clerk to load, sends a signed-out user to `/login` (remembering where they were going in router state), and otherwise renders `Onboarded`.
- `RedirectIfSignedIn` does the reverse for the public pages.
- `Onboarded` calls `POST /api/me` once per session (`staleTime: Infinity`). The backend creates the user’s account on first call and returns `{created, onboarded, style}`. If `onboarded` is false the user sees `StylePicker` instead of any app page; otherwise it renders `<Outlet />`, which is the `Layout` route and the page inside it.
- `Loading` is the shared “Loading…” placeholder that the pages reuse.

This is a client-side guard for a good experience only. The real protection is the backend and API Gateway checking the Clerk token on every `/api` call.

### 3. Data layer

**`src/api.ts`**: the contract with the backend, in two parts.

- **Types**: one TypeScript interface per JSON shape the backend returns: `Portfolio` (cash, value, P/L, `holdings`, `time_series`, strategy, `market`, `active_run`), `Holding`, `Trade`, `Activity` and `LogRow`, `StrategyResponse` and `StrategyVersion`, `ScheduleConfig` (including its optional `planner_model`, `trader_model` and `researcher_model`), `ScheduleResponse` and `Preset`, `Run` and its research `Brief`, `UserSettings`, `ModelChoice` and `StyleOption`. `ModelChoice` is one dropdown entry: `id`, `label`, `provider`, `premium_only`, and `allowed` (whether this user may pick it here). `UserSettings` and `ScheduleResponse` both carry `is_premium` and a `models` list. Nothing checks these at runtime: they are a promise that has to match the backend’s Pydantic models. When you change a backend response, change the interface here too, and `tsc` will point at every page that breaks.
- **Fetching**: `request()` is a thin `fetch` wrapper. It adds `Authorization: Bearer <token>`, sets `Content-Type: application/json` when there’s a body, and on any non-2xx response throws an `ApiError` with the status and FastAPI’s `detail` message (it also unpacks FastAPI’s validation-error list). That includes a 429 when the user passes their per-minute request limit and a 403 when they pick a model they may not use. `useApi()` is the hook every page uses: it asks Clerk for a fresh token from the JWT template on each call (`getToken({ template })`), then calls `request()`. The template matters because API Gateway’s JWT authorizer checks the token’s audience, and only the template’s token carries the right one. Clerk caches the token and refreshes it before it expires, so calling it per request is cheap.

**`src/hooks.ts`**: every TanStack Query hook, so pages never build URLs themselves. Each query has a key; a mutation “invalidates” keys afterwards, which makes those queries refetch.

| Hook | Calls | Refresh rule |
| --- | --- | --- |
| `usePortfolio` | `GET /api/portfolio` | Every 30 s, only while the tab is visible and no run is active (a run's end refreshes it) |
| `useTrades(limit)` | `GET /api/trades?limit=30` | Every 30 s, tab visible, paused during a run |
| `useActivity` | `GET /api/activity?last_n=60` | Every 20 s, but only while `active_run` is set; when the run ends it refreshes portfolio and trades |
| `useRuns` | `GET /api/runs?limit=20` | Every 20 s while a run is active |
| `useStrategy`, `useSchedule`, `useSettings` | `GET /api/strategy`, `/api/schedule`, `/api/settings` | On load and after related saves |
| `useRunNow` | `POST /api/runs` | Takes the mode for this run (sent as `{ mode }`); invalidates activity, runs and portfolio |
| `useRun` | `GET /api/runs/{id}` | Polls every 15 s until the run ends, then refreshes the dashboard data (for the Run now overlay) |
| `useRunEvents` | `GET /api/runs/{id}/events` | Polls every 15 s with the run while it works, for the agent activity feeds |
| `useCancelRun` | `POST /api/runs/{id}/cancel` | Puts the cancelled run in the cache and invalidates activity, runs, portfolio and trades |
| `useRecentRuns` | `GET /api/runs?limit=10` | Never polled; refreshed when a run starts or ends. The Trace card's run picker |
| `useRunTrace` | `GET /api/runs/{id}/trace` | Once per picked run, again when a run ends (and on the card's Refresh button). Never polled |
| `useSaveSchedule`, `useDeleteSchedule` | `PUT` and `DELETE /api/schedule` | Invalidates schedule |

The polling design is worth noticing: the app is quiet when nothing is running, and switches to 3-second polling of activity the moment the backend reports an `active_run`, then stops when the run ends. That keeps API Gateway and Lambda costs low. `useRuns` calls `useActivity` inside itself to know whether to poll; both share the `activity` cache key, so it doesn’t double the requests. To change the cadence, edit `PORTFOLIO_REFRESH_MS` and `ACTIVITY_POLL_MS` at the top.

**`src/format.ts`**: small display helpers: `money` (USD with a chosen number of decimals, “n/a” for null), `signedMoney` (+$250 or -$250), `pct` (+2.50%), `trend` (“up” or “down”, used as a CSS hook), `duration` (a span's length: 850 ms, 12.4 s, 3m 28s), and `localTime` and `clockTime` (ISO timestamps shown in the browser’s own time zone).

**`src/theme.ts`**: light and dark mode. Dark is the default until the user picks one. `applyTheme` sets `data-theme` on `<html>` and fires a `themechange` window event; `toggleTheme` flips it and saves the choice in `localStorage` under `portfolio-manager-theme`. The CSS reacts to the attribute, and the chart listens for the event to redraw with the new colors.

### 4. Pages

Each page follows the same pattern: call one or more hooks, show `Loading` while pending, show the error message on failure, then render cards. All styling comes from class names in `styles.css`.

**`src/pages/Public.tsx`**: the three signed-out pages in one file. `Landing` is the marketing page (`/`): hero, six feature cards built from the `FEATURES` array, a “How a run works” section (plan, research, trade or hold), and a call to action. It makes no API calls. `Login` and `Signup` place Clerk’s prebuilt `<SignIn>` and `<SignUp>` components beside a shared `AuthAside` panel. `routing="path"` with `path="/login"` is what ties Clerk’s multi-step flow to the `/login/*` route in `App.tsx`; if you rename a route, change both.

**`src/pages/StylePicker.tsx`**: the first-run screen that `AuthGate` shows when the account isn’t onboarded. It loads `GET /api/styles` (four styles: patience, bold, systematic, crypto, each mapped to an icon), lets the user pick one, and sends `POST /api/onboarding` with `{style}`. On success it invalidates every query, which makes `AuthGate` call `/api/me` again, see `onboarded: true`, and show the dashboard. There’s no route for it: it replaces whatever app page was requested.

**`src/pages/Home.tsx`**: the dashboard at `/home`, and the biggest page. It uses `usePortfolio`, `useTrades` and `useActivity` and lays out, top to bottom:

- A header with `RunNowButton` (exported, also used on Schedule). The button opens `RunOverlay` without starting anything. Before the run starts, the window shows a Trade / Rebalance switch (`ModeSwitch`) with the portfolio's `next_mode` picked and marked Next; the user can switch it for this run only, and it goes back to the next mode each time the window opens. The window's **Start run** button posts to `/api/runs` with that mode and is disabled from its first press (it comes back only if the run could not start, since nothing started). The window shows the Planner, Researcher and Trader as three cards (waiting, working, done, failed or skipped) from the run's `status` and `agent` fields. With live prices, the market closed and `market.run_now_when_closed` true (from the same `usePortfolio` data as the header's market badge), the window also says the run uses the latest prices (usually the last close); Start run still works. If the run can't start, the overlay shows the API's reason (for example that the market is closed, when `RUN_NOW_WHEN_MARKET_IS_CLOSED` is off) or that the backend can't be reached. While a run is active the button shows its status, and clicking it opens the overlay for that run. While the run works, the overlay has a Cancel run button; a cancelled run shows the agent where it stopped as Cancelled and the rest as Skipped. Each card also has a live activity feed (`AgentFeed`): the agent's tool calls in plain words (a spinner while one runs, green when done, red on an error), trades, a Thinking line while the model works, and counts with the time the agent has worked so far. Above it, each card has an original line picture of its agent (`AgentArt`, inline SVG coloured by the theme's variables): the Planner's route to a flag, the Researcher's lens over a page beside a globe, the Trader's candlesticks with a rising line. The card's `data-state` animates it while the agent works, turns it green when done, greys it while waiting or skipped, and adds a red or amber badge when the step failed or was cancelled; motion is off under reduced motion.
- A hero card: portfolio value, P/L against the account's starting cash (`starting_cash` from the API: $25,000, or $10,000 for accounts made before that change), next run mode, strategy version, and market source.
- Four stat tiles: cash, invested (summed from holdings), number of positions, and the trader and researcher models.
- `PortfolioChart` (value over time) beside `Allocation`, a horizontal stacked bar plus legend computed here from holdings and cash.
- `Heatmap` and `HoldingsTable` (shares, average cost, price, value, unrealized P/L, weight; some columns hide on small screens).
- `TraceCard` at the bottom (see below).
- The current strategy text and latest appraisal, then `TradesList` and `ActivityLog`. The Activity panel's header has a **Clear activity** link (`ClearActivity`, `useClearActivity`): it asks "Delete all activity? This can't be undone." and only then calls `DELETE /api/activity`, which removes the activity log and nothing else.

All numbers come straight from the backend; the page only sorts, sums and formats. `STARTING_CASH` is hard-coded here and repeated in the copy on Public and StylePicker, so change all three if the starting amount ever changes.

**`src/pages/Strategy.tsx`**: `/strategy`. Shows the current strategy with its version, then a timeline of every version from `GET /api/strategy` (newest first), each with who made it (“Starting style” when `source` is `user`, otherwise “Changed by the trader”), when, the portfolio value at the time, the reason, and the full text in a collapsible `<details>`.

**`src/pages/Schedule.tsx`**: `/schedule`, and the page with the most logic.

- `ScheduleForm` (exported for tests) holds the form state: on or paused, a preset from the backend’s `presets` list, a custom interval in minutes, or an advanced cron, plus a time zone from the browser’s own list. `build()` turns the choice into a `ScheduleConfig`; `validateSchedule()` checks it before saving.
- The rules mirror AWS: intervals must be at least 15 minutes and at most 7 days, and cron must be the six-field EventBridge format (`minute hour day-of-month month day-of-week year`) with `?` in one of the two day fields. That’s because the backend turns this config into an EventBridge Scheduler schedule. The backend validates again; the client check just gives a faster message.
- When the app offers more than one model, the form also has a planner, a trader and a researcher model for scheduled runs, separate from the Run now choices in Settings. The options come from the schedule response’s `models` list through `ModelOptions`. Only premium users may save a schedule: for everyone else Save schedule stays enabled, and pressing it shows “Only Premium clients can set the schedule.” without calling the API (which refuses with the same message). For those users, a red line right under the Schedule title says “Scheduled runs are for Premium clients only.” (`PREMIUM_NOTE`, styled by `.premium-note` with `--trend-down`, so it reads in both themes). They default to the saved schedule models, or the account default, gpt-oss-120b.
- The form gets `key={config.updated_at}`, so after a save the form remounts with the saved values instead of keeping stale local state.
- A status card shows on or paused, the next run time, and runs today against the daily cap. The run history table uses `useRuns` and shows each run’s trigger, mode, a status pill (`STATUS_LABELS` maps backend statuses such as `skipped_market_closed` to plain words), trade count, and the research brief with its sources and the appraisal.

**`src/pages/Settings.tsx`**: `/settings`. Three areas, all on `useSettings` and `PUT /api/settings`:

- Notifications: a Pushover user key. Saving an empty value turns notifications off. The saved key is never sent back; the page only shows whether one is set.
- Models: three dropdowns for Run now, planner, trader and researcher, built with `ModelOptions` and grouped by provider (Amazon, OpenAI, DeepSeek), each saving immediately on change. A model the user may not pick stays visible but disabled and marked “(Premium)”, with a one-line note under the dropdowns for standard users. They’re disabled when the backend says `use_many_models` is false (the `USE_MANY_MODELS` setting).
- `ConfirmAction`, a reusable danger card that only enables its button once you type the exact word. Reset posts to `/api/account/reset` with `{confirm: "RESET"}`; Delete calls `DELETE /api/account` with `{confirm: "DELETE"}` and then signs the user out of Clerk. The backend checks the same words.

### 5. Shared components

**`src/components/Layout.tsx`**: the signed-in app shell, used as a layout route in `App.tsx`. It renders the amber “simulated paper trading” notice bar (`SimulatedBanner`, exported and reused on the public pages), a sidebar with the brand, four `NavLink`s (React Router adds the active class for you), a `MarketBadge`, the theme toggle (`ThemeToggle`, from `components/ThemeToggle.tsx`) and Clerk’s `UserButton` (avatar menu with sign-out), and a `<main>` area where `<Outlet />` renders the current page. `MarketBadge` calls `usePortfolio()`; because it shares the `portfolio` cache key with the Home page, this adds no extra request. It shows “Live market” when the backend’s price source is `massive` and “Simulated prices” when it’s `simulator`. The theme toggle draws both a moon and a sun icon and lets CSS show the right one for the current theme. The same `ThemeToggle` also sits in the landing page’s top bar, at the top right of the sign-in and sign-up pages, and in the starting style picker’s header, so the saved choice can be changed before signing in.

**`src/components/Footer.tsx`**: `SiteFooter`, the ownership line (`OWNER_NAME = "Kamran Ahmad"`, current year) and the not-financial-advice note. The full version adds Home, Sign in and Create an account links; `compact` drops them for use inside the app and on the auth pages.

**`src/components/Icons.tsx`**: hand-drawn 24×24 line icons as small functions on one `Icon` object (`Icon.dashboard(18)`, `Icon.wallet(16)`, and so on), all built on a shared `Svg` wrapper that uses `currentColor` so icons take the text color. `BrandMark` is the blue rounded logo with the green dot, and `Brand` pairs it with the “Portfolio Manager” name. No icon library is installed; to add an icon, add another entry to `Icon`.

**`src/components/PortfolioChart.tsx`**: the value-over-time line chart, on uPlot (a very small, fast canvas chart library). Two effects split the work. The first runs once: it creates the chart, sizes it to its container with a `ResizeObserver` (at least 200 px tall), redraws on the `themechange` event, and destroys it on unmount. The second runs whenever `points` change and only calls `setData`, converting ISO times to Unix seconds. Colors are read from CSS variables at draw time (`--trend-up`, `--trend-down`, `--grid`, `--fg-muted`), and the line and its gradient fill turn green or red by whether the last value is above the first. That’s why `styles.css` notes those four variables must stay hex: `hexToRgba` parses them. The scale functions pad the range so a single point or a flat line still draws.

**`src/components/Heatmap.tsx`**: the holdings tiles. Each tile’s width comes from `flexGrow` set to its share of the total value (at least 5%), and its color comes from `data-pnl="up"` or `"down"` in CSS. It also keeps the previous prices in a `useRef`, and when a 30-second refresh brings a different price, it adds a `flash-up` or `flash-down` class for 600 ms. Screen readers get a hidden text line with the profit or loss.

**`src/components/ModelOptions.tsx`**: the `<option>` list for every model dropdown, on Settings and Schedule. It groups the API’s `models` list into an `<optgroup>` per provider, in the order the API sends them, and disables any model whose `allowed` is false, labelled “(Premium)” when `premium_only` is why, otherwise “(Run now only)”. Which models are allowed is decided by the backend; this component only shows it.

**`src/components/TradesList.tsx`**: recent trades, newest first, each with a BUY or SELL pill, quantity, symbol and price, realized P/L on sells, a short date, and the trader’s written rationale underneath.

**`src/components/TraceCard.tsx`**: the dashboard's Trace card, modeled on the trace view of the CrewAI engineering team project. A run picker (`useRecentRuns`, the latest run that reached the agents by default), then `TraceView` for `useRunTrace`'s answer: the run ID and total time over a full-width bar, four tiles (agents, Lambda calls, LLM calls with the model names, tool calls with the tool names), Expand all and Collapse all, the total tokens and any failed spans, and the span tree. Each row has a kind badge (Run, Lambda, Step, Agent, LLM, Tool), the name (and an MCP tool's server), its duration, and a bar placed on the run's timeline from `start_ms` and `duration_ms`; the row's tooltip holds the model ID and tokens. Each agent's model and tool calls start folded once a run is over. Colors are the `--trace-*` variables, set for both themes in `styles.css`. It never polls: while a run works it shows the spans saved so far and a Refresh button, and the run's end refetches it.

**`src/components/ActivityLog.tsx`**: the run log. Each row shows a time, a type label and the message; the type sets `data-type`, which `styles.css` maps to a color per event type. After each update it scrolls to the bottom, and `role="log"` with `aria-live` lets screen readers announce new lines.

### 6. Styles and assets

**`src/styles.css`**: the whole design system in one plain CSS file of about 700 lines, with no CSS framework or CSS-in-JS. The top defines every color as a CSS variable twice, once under `:root[data-theme="light"]` and once under `:root[data-theme="dark"]`: backgrounds, text, accent blue, up and down greens and reds, six allocation colors (`--alloc-1` to `--alloc-6`, plus `--alloc-cash`), and one color per activity-log event type (`--log-trace`, `--log-agent`, `--log-function`, and so on). Then come commented blocks in page order: notice bar, shell and sidebar, cards and controls (`.card`, `.btn`, `.pill`, `.field`), dashboard, allocation, holdings table, heatmap (including the flash animations), activity log, trades, strategy timeline, style picker, public pages, sign-in pages, tables, responsive rules (breakpoints at 1100 px and 760 px), reduced motion, and the footer. Components often pass state to CSS through `data-` attributes (`data-tone="up"`, `data-pnl`, `data-type`, `data-source`) instead of building class names. Behind the signed-in pages, `.main` repeats a faint tile of agent icons, `src/assets/agent-pattern-dark.svg` or `-light.svg` by theme; cards keep solid backgrounds over it. To restyle, change the variables first; to rebrand the accent, change `--accent` in both themes and the fill in `BrandMark`.

**`src/assets/`**: three original SVG illustrations imported as URLs by Vite (which fingerprints them into `dist/assets/` at build time). `dashboard-preview.svg` is the sample dashboard on the landing and sign-in pages, `agent-flow.svg` is the plan, research and trade diagram on the landing page, and `hero-pattern.svg` is the decorative background on the dashboard hero card and the sign-in panel.

### 7. Tests

The tests run in Vitest with jsdom (a simulated browser), using Testing Library to find elements the way a user would: by visible text, label or role. Run them with `npm test`.

**`src/test/setup.ts`**: loaded before every test file (from `vite.config.ts`). It adds the `toBeInTheDocument`-style matchers and clears the rendered DOM after each test.

**`src/test/utils.tsx`**: `renderWithProviders` renders a component inside a fresh `QueryClient` (with retries off, so failures show at once) and a `MemoryRouter` set to a given path. `jsonResponse` builds a fake `fetch` response.

**`src/test/routes.test.tsx`**: mocks `@clerk/react` with a fake `useAuth` whose `isSignedIn` each test flips, and replaces the global `fetch` with a function that answers each `/api/...` path with canned data. It checks the four guard paths (signed out to `/login`, landing for signed-out users, signed in from `/login` to `/home`, a new user sees the style picker) and that the dashboard shows the value, P/L, model, strategy, appraisal, trade rationale and heatmap, and that every request carried `Authorization: Bearer token-123`.

**`src/test/trace-card.test.tsx`**: the Trace card shows the latest run that reached the agents (not a skipped one) with its counts, tokens and failed spans; agents' calls start folded and Expand all and Collapse all work; the trace is fetched only when a run is picked or Refresh is pressed, never on a timer; an empty trace is explained; and `duration` formats like the other trace views.

**`src/test/schedule.test.tsx`**: tests `ScheduleForm` on its own: the default save (once a day at 9:45 on weekdays, New York time), the fallback to the first preset, rejecting a 10-minute interval, saving a paused advanced cron, and `validateSchedule` catching a cron with the wrong number of fields or without a `?`.

**`src/test/settings.test.tsx`**: checks that changing each model dropdown sends its own `PUT /api/settings` body, that the models are grouped by provider with Amazon first, and that both dropdowns are disabled when the backend allows only one model.

There are no tests yet for Strategy, StylePicker’s save flow, Reset or Delete, the chart, or the premium labels and the schedule model pickers.

### 8. Frontend points to check before the AWS deploy

- **Build-time settings**: `VITE_CLERK_PUBLISHABLE_KEY` and `VITE_CLERK_JWT_TEMPLATE` are compiled into the bundle. The deploy workflow (`.github/workflows/_deploy.yml`) takes them from the `CLERK_PUBLISHABLE_KEY` secret and the workflow’s template name, so set those before the first deploy. A missing key shows the one-line error from `main.tsx` instead of the app.
- **The JWT template must match**: the template named in `VITE_CLERK_JWT_TEMPLATE` has to exist in the same Clerk instance as the publishable key, with the audience the API Gateway authorizer expects. If it doesn’t, every `/api` call returns 401 and the app stops at “Could not load your account”.
- **Clerk and your domain**: the Clerk instance has to accept the CloudFront domain the site is served from, or sign-in won’t complete there even though it worked on `localhost`.
- **Deep links**: refreshing on `/home` works because a CloudFront Function in `infra/frontend.yaml` serves `index.html` for any path without a file extension, except under `/api/`.
- **Caching**: the deploy uploads `dist/assets/` (file names include a content hash) with a one-year immutable cache, and everything else, including `index.html`, with `no-cache`. A new deploy is picked up on the next page load without a CloudFront invalidation for the bundles.
- **Polling cost**: with a tab open, the app calls `/api/portfolio` and `/api/trades` every 30 seconds while no run is active. During a run it calls `/api/activity` and `/api/runs` every 20 seconds, and the Run now window polls the run and its events every 15 seconds, so one tab watching a run sends about 11 requests a minute plus a few one-off refreshes, under the API's per-user limit of 25 (`API_REQUESTS_PER_MINUTE`). Data is fresh for 30 seconds, so returning to the tab refetches only older data. Background tabs stop polling.
