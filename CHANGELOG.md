# Changelog

## 1.0.0 — Accurate loan counts and due dates

A renewal notice with a date could appear as an extra loan and trigger a false
return reminder. The parser now reads title and due date from the same record,
isolates nested tables and uses detail rows only for supporting information
such as covers. Tables without recognizable fields no longer use guessed dates.
HTML responses labelled as cover images are discarded and retried on refresh.

Update through HACS and restart Home Assistant. The first successful account
refresh replaces the old loan list. History and dashboard configuration stay
intact. During an outage, previously cached data can still show the old error.
Browser-protected libraries still require the local Chromium runtime. Account
compatibility was verified live for Königsbrunn, with synthetic fixtures for
other supported layouts.

Automated tests cover nested renewal notices, missing deadlines, split renewal
groups, dashboard counters, return planning, cached upgrades and cover recovery.

## 0.1.0-beta.17 — Recover rejected stored sessions

- Recover automatically when a reused account session returns HTTP 400, 401 or 403.
  Clear that account’s cookies and saved browser state before a bounded fresh login.
- Prevent the same rejected browser state from being restored during recovery,
  including when removing its private cache file fails. Healthy sessions remain reused.
- Preserve HTTP status and Retry-After in both transports. Rate limits and server
  errors retain backoff instead of triggering fresh-login loops.
- Expose a safe `http_status` diagnostic attribute; keep dated snapshots during outages
  and clear the error metadata after a successful fetch.

## 0.1.0-beta.16 — Generic public opening hours

- Discover public opening schedules within the selected WinBIAP library; support
  German weekday tables and paragraphs, split windows and explicit dated exceptions.
- Add configurable HTTPS fallback, complete manual weekly schedule and library timezone.
- Retain dated hours across outages and restarts; exclude stale or unknown days
  from return planning without affecting account data.
- Add a separate credential-free public browser fallback, bounded discovery and
  cache cleanup on entry removal.
- Generalize the reusable `/buecherei` dashboard with per-account sources, timestamps,
  unknown days, manual schedules and outage warnings.
- Document configuration and deployment limits for users of other libraries.

## 0.1.0-beta.15 — Recover expired sessions and retain browser login

- Treat account-to-login redirects as session expiry, with one bounded relogin.
  Ambiguous login responses remain retryable; only explicit credential errors stop polling.
- Keep the working browser transport instead of reprobeing HTTP every six hours.
- Persist scoped browser cookies/local storage privately per HA entry after a
  successful fetch. Restore them before login after restart; isolate changed credentials
  and remove the session on confirmed credential rejection or integration removal.
- Test expired sessions, repeated redirects, restart without login, account isolation,
  private file permissions and cleanup. Keep the 30-minute interval and existing entities.

## 0.1.0-beta.14 — Automatic fetch with local browser fallback

- Reuse account sessions; retry transient read failures at most twice and respect
  Retry-After. Use sandboxed local Chromium only for recognized browser verification.
- Keep browser sessions in memory, bound fetches to 120 seconds, clean up on failure
  and unload, and retry HTTP after six hours. No external browser service is needed.
- Retry failed updates after 5/15/30/60 minutes; stop on confirmed authentication
  failure. Preserve dated snapshots, entity IDs and recorder history.
- Add an Abrufstatus diagnostic sensor and dashboard labels for current browser
  results, retained data, last successful refresh and the next attempt.
- Support the current explicit desktop fee-balance format.
- Chromium and its OS libraries need one-time provisioning on the supported
  Debian/x86-64 HA host; HACS updates the integration, not OS packages.

## 0.1.0-beta.13

- Persist the last successful account snapshot privately in Home Assistant and
  restore it during startup before polling. Failed updates retain loan, cover and
  optional-section entities instead of making all account data unavailable.
- Expose per-section data timestamps, stale flags, last attempt and safe error
  categories. Partial failures retain only affected sections; confirmed empty
  lists and zero balances still replace old data. Removal deletes the snapshot.
- Show dated cached-data warnings on the Bücherei dashboard; never show an
  invented zero when no account data exists. Existing recorder history is unchanged.
- Identify the new Cap.js browser-verification page before submitting credentials.
  This is a diagnosed upstream compatibility limitation, not a completed fresh-login
  fix: HashWX plus browser instrumentation is not supported by the HTTP client.

## 0.1.0-beta.12 — Last in-person return deadline

- Add an aware timestamp sensor combining the earliest active due date with the
  last opening window on or before that date, including known dated exceptions.
- Recalculate on account updates, opening-hours updates and minute ticks. Preserve
  actual due dates; never shift missed deadlines forward or assume a renewal.
- Add a prominent dashboard banner with local date, closing time, all daily
  opening windows, affected item count and a clear regular-hours qualification.
- Show unavailable planning rather than invented deadlines for absent/stale hours;
  avoid zero loan counters while account data is loading.
- Validate 118 unit tests, 26 HA/runtime/template tests and a live combined calculation.

## 0.1.0-beta.11 — Opening hours

- Fetch Königsbrunn’s official public weekly schedule independently with a cookie-free
  session, daily cache and 48-hour maximum freshness. Preserve split opening windows.
- Add an opening-hours sensor, source/fetch metadata, supported explicit public date
  exceptions and validated options for manual closures/special hours.
- Add the opening-hours dashboard card and periodic template refresh after HA startup.
- Validate 113 unit tests, 25 HA/runtime/template tests and the current public schedule.

## 0.1.0-beta.10 — Renewal status

- Read explicit renewal group headings in desktop WebOPAC, preserving unknown
  states and preventing status leakage between groups.
- Display renewable / not renewable / unknown on every dashboard book card.
- Validate 104 unit tests and 24 HA/runtime/template tests. No renewal action is sent.

## 0.1.0-beta.9 — Wishlist

- Add the authenticated account’s wishlist count, structured titles/authors and
  separate stable cover entities; never add, remove or reserve items.
- Follow consecutive own-list pages via restricted GET links or read-only ASP.NET
  grid pagination. Bound traversal to 20 pages / 45 seconds; incomplete or unknown
  layouts remain unavailable instead of returning a partial total.
- Support adjacent lazy cover rows without mixing nested metadata or other titles.
- Add a dynamic wishlist card and synthetic dashboard tests for all three features.
- Validate 103 unit tests and 23 HA/runtime/template tests. Live account: seven loans,
  no reservations, settled fees and an explicitly empty wishlist. Populated and
  paginated wishlists are tested synthetically because the live list is empty.

## 0.1.0-beta.8 — Fees

- Add an EUR monetary sensor for the explicit current account balance, parsed
  with Decimal; support settled accounts, outstanding fees and credits.
- Never derive the balance from recent transactions; do not expose transaction history.
- Add a dynamic fees card to the Bücherei dashboard with settled, due and credit states.
- Validate 91 unit tests and 22 real HA runtime tests, including monetary state writing.
  Live verification confirms an explicitly settled account.

## 0.1.0-beta.7 — Reservations

- Add a read-only reservation count with structured status, pickup readiness and
  pickup deadline. Explicit empty pages produce zero; unknown layouts remain unavailable.
- Add stable reservation cover entities using the existing bounded, cookie-free image proxy.
- Include the dynamic Bücherei dashboard example with a reservation overview.
- Validate empty, pending and ready states, stable identities, optional failures and
  actual Home Assistant registration/removal. Live check: 7 loans, 0 reservations.
- Populated reservation layouts are covered by synthetic fixtures; the live account
  currently has no reservations. No account-changing operations are implemented.

## 0.1.0-beta.6

- Add Home Assistant image entities for borrowed-media covers, with on-demand
  fetching, bounded in-memory caching and isolated cookie-free cover requests.
- Recognize lazy `data-src` images in WebOPAC's adjacent `rowDetails` layout and
  keep each image associated with its own loan.
- Add image parser and real HA runtime tests, cover dashboard examples and a
  roadmap for reservations, current fees and wishlist entities.

## 0.1.0-beta.5

- Fix summary-sensor registration in Home Assistant by inheriting the complete
  `SensorEntityDescription` contract instead of using an unrelated dataclass.
- Add real Home Assistant runtime coverage for sensor registration, state
  writing, entry reload and automatic session cleanup, alongside the fast tests.
- Publish a tagged prerelease that HACS can select and install; a push to
  `develop` alone does not update an existing HACS installation.

## 0.1.0-beta.4

- Handle the recognized BunkerWeb SHA-256 proof-of-work challenge before login,
  with bounded background computation and same-origin requests and redirects.
- Correct Home Assistant session ownership: detach short-lived validation
  sessions and let Home Assistant clean up isolated config-entry sessions.
- Add an opt-in local live-test harness with hidden input or ignored local
  credentials, categorical HTTP diagnostics and a 45-second overall timeout.
- Add challenge, redirect, session-lifetime and error-path regression tests.

## 0.1.0-beta.1

- Add independent async WinBIAP client with ASP.NET form handling.
- Add table and card-based loan parsers with typed account models.
- Add validated config flow, duplicate prevention, and reauthentication.
- Add update coordinator and account/loan sensors.
- Add privacy-safe diagnostics, translations, fixtures, and parser tests.
- Add automated Ruff, pytest, HACS, and Hassfest checks.

## 0.0.0

- Create the HACS-compatible integration scaffold and publication plan.
