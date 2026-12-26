# Account feature delivery log

Each feature has its own HACS-installable prerelease and changelog entry. The
reusable [Bücherei view](examples/buecherei.json) includes all delivered features.
It discovers account entities dynamically; list changes need no card editing.

| Version | Feature | Dashboard | Validation |
| --- | --- | --- | --- |
| 0.1.0-beta.7 | Reservations: count, status, readiness, deadline and separate covers | Dynamic reservation list and explicit empty/unavailable state | 82 unit + 22 HA runtime tests; live explicit empty page; installed and verified in HA |
| 0.1.0-beta.8 | Current fees: Decimal balance and confirmed EUR monetary sensor | Amount, settled/open/credit status | 91 unit + 22 HA runtime tests; live settled account; installed and verified in HA |
| 0.1.0-beta.9 | Own wishlist: count, titles/authors, separate covers and bounded pagination | Dynamic wishlist and explicit empty/unavailable state | 103 unit + 23 HA/runtime/template tests; live explicit empty list |

## Data and test limits

The live account currently has no reservations or wishlist entries. Populated,
ready-for-pickup, paginated and failure cases therefore use synthetic data.
Supported optional table layouts require recognizable headers and stable media
identifiers. Unsupported layouts remain unavailable; working loans stay available.
Wishlist traversal permits only consecutive own-list pages, with a maximum of
20 pages and 45 seconds. Repeated or failed pages cannot yield a partial count.

Fees use only the explicitly displayed current balance, never transaction sums.
Transaction history is intentionally not exposed or persisted. Optional sections
share each account's isolated authenticated session; cover retrieval uses a
separate cookie-free session. No reservation, payment or wishlist mutation is
implemented. Existing dashboard views are preserved during deployment and a
private backup is kept before every dashboard change.

## 0.1.0-beta.10 — Renewal status

Explicit desktop group headings now populate the existing renewable attribute.
Every book card displays its three-state renewal status. Verified by 104 unit
and 24 HA/runtime/template tests; no automatic renewal is performed.

## 0.1.0-beta.11 — Opening hours

Official Königsbrunn schedule, independent daily retrieval, 48-hour freshness limit,
weekly windows and dated exceptions. The integration options accept one line per
date: `2030-12-24: geschlossen` or `2030-12-31: 10:00-12:00`. Manual entries win.
The official schedule lists Monday–Saturday; unlisted Sunday is treated as closed.
Only unambiguous dated public closure/special-opening statements are parsed;
other short-notice changes are not inferred. Other libraries remain unsupported.
113 unit and 25 HA/runtime/template tests; live Tuesday windows verified.

## 0.1.0-beta.12 — Last in-person return deadline

Combines the earliest due date (including renewable media) with the final closing
time on or before it. Uses Europe/Berlin and all windows for that day. The timestamp
sensor exposes original due date, return date, windows, affected items, source and
upcoming/missed status. Updates on both coordinators and every minute. Empty loans,
stale or absent hours produce no deadline. Missed deadlines are never moved forward.
The banner describes regular hours with known exceptions, not a changed library due date.
118 unit and 26 HA/runtime/template tests cover closures, overrides, DST and empty/stale
inputs. The return machine is deliberately excluded.


## 0.1.0-beta.13 — Last-known data during outages

Account snapshots use Home Assistant's private Store (mode 0600), scoped by entry.
They contain typed account records and section timestamps, never credentials,
cookies, challenge tokens or raw pages. Connection, parser, timeout and login
failures retain known records. Authentication failures also request reauthentication.
A section with a successful empty result replaces its old snapshot; a failed optional
section retains its own timestamp and stale flag. Uninstalling removes the cache.

Dashboard notices distinguish last successful refresh from recovered recorder
state. The latter is labelled saved data because recorder timestamps do not prove
when the library was last polled. Return-day calculations based on retained loans
are explicitly labelled accordingly. No recorder rows are modified.

119 fast tests and 36 HA/runtime/template tests cover persistence, restart during
outage, partial failure, real empty results, corrupt/missing cache, reauthentication,
source timestamp preservation and visible cached-book warnings. The real HA runtime
also verifies sensor availability throughout failure and recovery.

Known upstream limitation: the current WinBIAP login presents Cap.js HashWX plus
browser instrumentation. It is classified as `browser_verification_required`;
no untrusted page scripts are executed by the integration. Historical connection
errors could not be reproduced during the current DNS/HTTPS check. A successful
new library fetch remains blocked by the changed browser verification.

Deployment verified on 2026-09-27: HACS reports beta.13 installed with no pending
upgrade; the config entry loads after a full HA restart despite source verification
failure. Existing recorder records were recovered into the private snapshot without
altering recorder history. Live dashboard: seven retained loans and seven successfully
loaded cover images, dated stale notices on all four account sections, independent
opening hours and a return deadline calculated from the retained loans. All other
dashboard views were preserved. Fresh account retrieval remains blocked as described
above; recovery is not reported as a successful library refresh.

## 0.1.0-beta.14 — Automatic browser fallback and recovery

HTTP sessions are reused, read failures have bounded retries, and recognized
browser verification invokes local sandboxed Chromium. Sessions remain in memory;
fetches are serialized and bounded, with cleanup on failure/unload/shutdown and
an HTTP reprobe after six hours. Outages retain dated records, retry with backoff,
and expose next-attempt metadata. Confirmed authentication failures stop retries.

The Bücherei dashboard distinguishes current browser results from saved data.
The new diagnostic Abrufstatus sensor reports transport, attempts and freshness.
The current desktop fee-balance label is supported without summing transactions.

Validation: 133 fast tests, 37 real HA runtime/template tests, synthetic delayed
login navigation and live production retrieval of seven loans plus all optional
sections, in two independent sessions and one reused session. Seven HA cover
proxies return valid images. Final deployment acceptance passed on 2026-10-11:
HA Recorder confirms the restart fetch at 14:17:29 UTC and two automatic follow-up
fetches at 14:47:33 and 15:17:37 UTC, each current via browser with no errors or
stale sections. Follow-up attempts match their preceding scheduled times within
one second; no manual refresh was sent. Existing entity IDs and recorder history
are preserved. See [host prerequisites and acceptance](browser-fallback-status.md).

## 0.1.0-beta.15 — Session recovery and persistence

Correct a permanent polling stop caused by treating an account-page redirect as
invalid credentials. Session expiry now gets one controlled relogin; ambiguous
failures retain retry/backoff. Only explicit credential errors halt automatic login.
Keep the working browser transport and restore private, account-scoped sessions
across restart. No extra keep-alive requests and no polling interval change.
The existing dashboard automatically clears stale warnings after real recovery;
entity IDs and account snapshots remain unchanged.

Validation: 139 fast tests, 39 HA tests, synthetic expired-session recovery and
browser restart without login; live fresh access to all account sections plus
browser-session restoration without login. Session-store mode 0600 and deletion
on entry removal are tested. HACS beta.15 deployment is verified: fresh data after
full HA restart and integration reload, actual persisted session restored by an
independent browser with login forbidden, all four account sections current,
seven valid covers, and no stale-data dashboard warning. Next automatic poll is
scheduled normally; all five CI checks pass (41186023962).

## 0.1.0-beta.16 — Generic opening hours

Replaced the Königsbrunn-only coordinator gate with discovery for the selected
library. Added public-source fallback, manual seven-day schedules, configurable
timezone, dated persistent cache, explicit unknown days and conservative return
planning. Public browser reads use a separate context without account credentials.
The reusable `/buecherei` view now labels each account’s opening source and cache
status and warns about accounts lacking a reliable return plan.

Local validation: **146 fast tests and 43 Home Assistant/runtime/template tests**,
plus Ruff lint, formatting and Git whitespace checks. Coverage includes synthetic
paragraph/table layouts, dated exceptions, conflicting
branches, origin/path boundaries, timezone conversion, manual options, fallback,
restart persistence, settings isolation and dashboard rendering. Release deployment and live verification are tracked below.
Browser support remains subject to the documented platform requirements.

### Beta16 deployment acceptance — 2026-11-01

- Published `v0.1.0-beta.16` from `55b62f9`; all five CI jobs passed in
  [run 41213607315](https://github.com/bgirr/home-assistant-winbiap/actions/runs/41213607315).
- Installed through HACS and restarted Home Assistant. All 25 deployed package
  files matched the release checkout by SHA-256.
- Verified a fresh account fetch after restart, with no stale-data flags or
  refresh error and the next automatic refresh scheduled. All current cover
  proxy requests returned successful image responses.
- Verified fresh opening hours from the public WinBIAP contact page, separate
  dated exceptions, unknown Sunday and a calculated return deadline.
- Updated only the overview and opening-hours card in the existing `/buecherei`
  view after saving a private backup. Other views and custom styling were preserved.
  All five Markdown cards rendered successfully against the live HA state.

No private account pages, credentials, cookies or media details are included in
this acceptance record.

## 0.1.0-beta.17 — Rejected stored-session recovery

A restored browser account request could return HTTP 400 while a clean login
with the same credentials succeeded. The transport closed its browser after each
failure but restored the same rejected state on the next poll, preventing recovery.
The shared account client now resets a reused session on HTTP 400/401/403 before
a bounded fresh login. Browser recovery discards the saved session and will not
reload it even if cache-file removal fails. Valid sessions remain reused.

HTTP status and Retry-After now survive both transports; server errors and rate
limits do not discard sessions. Diagnostic freshness includes `http_status`,
cleared after recovery. Existing snapshots, entity identities, dashboard cards
and polling intervals are retained.

Validation: 159 fast tests and 45 HA/runtime/template tests; a production-host
probe reproduced the original HTTP 400, recovered with the new client and read
all account sections again on a subsequent request without another login.
No credentials, session tokens or private account content are included here.

### Beta17 live acceptance — 2026-11-28

- Published from `aeabbf9`; all five jobs in
  [CI run 46130476881](https://github.com/bgirr/home-assistant-winbiap/actions/runs/46130476881) passed.
- Installed through HACS and restarted Home Assistant. All 25 installed package
  files matched the release checkout.
- The live log confirmed recovery from the rejected stored session (HTTP 400).
  All account sections were freshly retrieved at 09:29:08 UTC, with no stale
  sections, no refresh error and the failure counter reset to zero. The next
  regular refresh was scheduled; no manual read was counted as a regular cycle.
- A separate read-only probe then restored the newly saved session and fetched
  all account sections without making a login request.
- All existing dashboard Markdown cards rendered successfully without stale-data
  warnings; current cover image proxy requests returned valid images.
- The rollback archive was created as `homeassistant` with mode 0600. A final
  configuration readability check as that user (excluding `backups/`) checked
  12,939 files with zero unreadable files. Secret-file permissions were not broadened.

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
