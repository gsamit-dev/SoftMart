# SoftMart Remaining Issues — Live Readiness Audit

> Historical snapshot: several findings below were addressed after this audit. See [FIX_VERIFICATION_REPORT.md](FIX_VERIFICATION_REPORT.md) for the current verification results and remaining deployment checks.

**Audit date:** 14 December 2026 (Asia/Dhaka)  
**Scope:** Read-only source/configuration review plus isolated automated checks.  
**Result:** Core test suite passes, but the inspected runtime is development-configured and dependency pins need security review before a live deployment.  
**Source request note:** The attached request ends mid-sentence at “After completing the”; this report covers all preceding instructions.

## Executive summary

- **Total findings: 6** — 3 high, 2 medium, 1 low.
- **High:** pinned Django and Pillow versions are behind security fixes; current inspected runtime fails Django deployment security checks.
- **Medium:** OTP consumption is not serialized against concurrent verification; the public chatbot reply endpoint has no visible request throttle.
- **Low:** responsive/browser and broken-link visual checks could not be performed in this environment.
- **Automated tests:** 74 passed in an isolated temporary SQLite database; Django system check passed. `pip check` found no broken requirements.
- No source code, project database, `.env`, credentials, uploaded media or product files were modified. No real email, OTP, Gemini request, or payment was sent or attempted.

## Findings

### H1 — Django dependency pin is behind security releases

- **Severity:** High
- **Location:** `requirements.txt:1` (`Django==6.1.1`)
- **Description:** The pinned version predates the Django 6.1.4 security release published 2 December 2026. That release fixes multiple security issues, including high-severity issues. This audit did not establish that every advisory is reachable through SoftMart’s code, but using the affected old release leaves the application exposed to applicable framework vulnerabilities.
- **Reproduce:** Install the pinned requirements and inspect the Django version; it is 6.1.1. Compare with the current official security release notes.
- **Expected:** Pin a supported, security-patched Django release compatible with the application, then verify the suite and deployment checks.
- **Actual:** The project pins 6.1.1; the inspected environment runs that same version.
- **Suggested fix:** Review the Django 6.1.4 security notes, update to a patched compatible release, and run the full suite plus `check --deploy` in a production-like configuration. Do this as a separate approved change, not during this read-only audit.
- **Evidence:** [Django security release 6.1.4](https://www.djangoproject.com/weblog/2026/dec/02/security-releases/), [Django 6.1.4 release notes](https://docs.djangoproject.com/en/6.1/releases/6.1.4/).

### H2 — Pillow pin includes versions affected by security advisories

- **Severity:** High
- **Location:** `requirements.txt:2` (`Pillow==12.3.0`); image upload models include `accounts/models.py:51`, `catalog/models.py:65,123`, and `products/models.py:58`.
- **Description:** The installed and pinned Pillow version is 12.3.0. Pillow 13.0.0 release notes include security fixes for issues affecting earlier versions, including critical/high severity items. At least one critical FPX advisory applies through 12.3.0 and requires the optional `olefile` package plus a crafted FPX image path. `olefile` was not installed in the inspected environment, so that exploit precondition was absent here; this does not clear the broader stale dependency risk for image handling.
- **Reproduce:** Install project requirements and inspect Pillow version; it is 12.3.0. Review uploaded-image handling and compare with Pillow 13.0.0 security notes.
- **Expected:** Use a supported patched Pillow release and exercise image upload/processing tests against it.
- **Actual:** Pillow 12.3.0 is pinned and installed; user-uploaded image fields exist.
- **Suggested fix:** Upgrade to a patched compatible Pillow release after compatibility testing. Add tests for invalid/oversized and supported image formats. Avoid enabling optional image parsers unless required.
- **Evidence:** [Pillow 13.0.0 security fixes](https://github.com/python-pillow/Pillow/blob/main/docs/releasenotes/13.0.0.rst), [Pillow FPX advisory](https://github.com/python-pillow/Pillow/security/advisories/GHSA-5x8w-8jj5-q52h).

### H3 — Current inspected runtime fails production security checks

- **Severity:** High (deployment blocker if these are the live settings)
- **Location:** `SoftMart/settings.py:28-46`; environment-driven configuration.
- **Description:** In the runtime inspected for this audit, Django reported `DEBUG=True`, an unsafe development secret key, and an empty allowed-host list. HTTPS redirect, secure session/CSRF cookies, and HSTS were also disabled. `python manage.py check --deploy` returned the corresponding seven warnings (W004, W008, W009, W012, W016, W018, W020). These are runtime values only: they do not prove the production host uses the same environment.
- **Reproduce:** Run `python manage.py check --deploy` with the currently loaded environment.
- **Expected:** Production settings use a unique strong secret, explicit allowed hosts, `DEBUG=False`, HTTPS, secure cookies, and HSTS after TLS is confirmed.
- **Actual:** The currently inspected environment is development-configured and fails those checks.
- **Suggested fix:** Before release, validate the actual deployment environment without printing secret values; set the production variables and rerun `check --deploy` there. Keep the live `.env` private.

### M1 — OTP verification is vulnerable to concurrent consumption

- **Severity:** Medium
- **Location:** `SoftMart/otp/views.py:111-153` (email OTP verification); `SoftMart/accounts/views.py:217-248` (password reset verification); `SoftMart/otp/models.py:8` (attempt limit).
- **Description:** Verification checks and marks an OTP used without an atomic row lock. Two simultaneous requests may both read the same unused OTP before either saves `is_used=True`, so both can pass the one-time check. Sequential reuse is rejected; this finding concerns concurrent requests.
- **Reproduce:** Submit the same valid OTP concurrently in separate requests and inspect whether both requests report success. This concurrency probe was not run against a persistent database in this read-only audit.
- **Expected:** Exactly one request consumes the OTP; all simultaneous or subsequent attempts fail.
- **Actual:** The verification path has no visible `transaction.atomic()`/`select_for_update()` serialization around consume.
- **Suggested fix:** Lock the OTP row and perform validity, attempt increment, and consume in one transaction. Add a `TransactionTestCase` proving only one concurrent verification succeeds. Confirm production DB locking behavior.

### M2 — Public chatbot reply endpoint has no visible rate limit

- **Severity:** Medium
- **Location:** `SoftMart/catalog/views.py:130-140,161-170`; Gemini request logic in `SoftMart/products/ai_services.py:34-46`.
- **Description:** Public chat messages are accepted and persisted; the reply endpoint selects the last unanswered message. No request throttle is visible on these paths, while reply generation can invoke the configured Gemini model. If deployed with a valid key, abuse could consume API quota and create database growth. The model call and external quota were not exercised.
- **Reproduce:** Repeatedly call the public chat submission/reply flow and observe that this view contains no per-session/IP throttling. This audit did not make live Gemini calls.
- **Expected:** Bound anonymous and authenticated reply frequency and input volume; return a controlled response after limits are reached.
- **Actual:** Message input is length-limited, but no per-user/IP reply throttle is visible in the inspected view.
- **Suggested fix:** Add cache-backed per-user/session and IP throttling with a documented limit; test 429 behavior and ensure model errors safely use the existing fallback.
- **Note:** License API endpoints do have per-IP throttles (`SoftMart/products/views.py:390-395,430-433,521-524`); that control does not cover the chatbot.

### L1 — Responsive UI and broken links were not visually verified

- **Severity:** Low (verification gap)
- **Location:** Project-wide templates and routes.
- **Description:** Django template compilation and URL/system checks do not prove responsive layout behavior, browser console health, image rendering, or that external navigation targets work. No browser automation/browser tool was available in this audit environment.
- **Reproduce:** Open key customer, seller, and admin pages at mobile/tablet/desktop widths and follow internal/external links while checking the browser console and network panel.
- **Expected:** Pages remain usable at supported widths and links/assets resolve without browser errors.
- **Actual:** Automated browser/visual verification was not performed; status is **not verified**, not a confirmed UI defect.
- **Suggested fix:** Run a browser-based smoke pass on a staging deployment, including sign-up, product discovery, checkout/payment instructions, downloads, seller dashboard, and admin payment/payout screens.

## Areas checked

| Area | Result | Evidence / limit |
|---|---|---|
| Django configuration and deployment security | **Fail for inspected runtime** | `check --deploy`: seven warnings; this may be a local/dev environment, not production. |
| Dependencies | **High-priority update needed** | Django 6.1.1 and Pillow 12.3.0 pins; `pip check` clean. `pip-audit` is not installed, so a complete automated CVE inventory is blocked. |
| Core business workflows and permissions | **Pass in automated suite** | 74 tests pass, including payment/refund/payout, role checks, Buy Now/payment/license, licenses/import, downloads, and account flows; see test-coverage limits below. |
| OTP/email | **Partial / integration not verified** | OTP code paths reviewed; unit tests use Django test email backend. No live Gmail SMTP/OTP was sent. Concurrent-consume race identified. |
| bKash/Nagad and payment records | **Code/tests only** | Manual payment verification workflows are covered by tests; no real transfer, provider callback, or bank settlement was attempted. |
| Gemini integration | **Partial / live call not verified** | API key presence was checked as a boolean only; model ID `gemini-3.5-flash-lite` is documented by Google. Key validity, quota, and live response not tested. Fallback paths are covered by code/tests. [Google model documentation](https://docs.cloud.google.com/gemini/platform/models/guides/gemini-3-5-flash-lite?hl=en) |
| License management and downloads | **Pass in automated suite** | Import, assignment, payment gating, ownership and seller approval flows covered. No production data or files were accessed for mutation. |
| Notifications/activity logs | **Pass in suite, live delivery not verified** | Database/template behavior covered where present; no SMTP delivery performed. |
| Migrations and DB consistency | **Temporary test DB clean** | Test runner created/destroyed its isolated SQLite DB; project DB was not used for tests or changed. This does not verify production DB consistency. |
| Responsive UI and broken links | **Not verified** | No browser automation available; see L1. |

## Existing functionality and test coverage

The suite reports **74 tests passed** and Django’s test system check reported no issues. Existing coverage exercises representative account/OTP, product, cart/order, manual payment, refund/payout, license import/assignment, permission, download, and dashboard workflows. Tests ran with Gemini calls replaced by deterministic local fallbacks and Django’s test email backend; no external service was contacted.

Coverage still needed:

- OTP invalid, expired, already-used, attempt-limit, resend-throttle, and concurrent-consumption cases across email verification, password reset, and device activation.
- Chatbot throttling, anonymous abuse limits, and Gemini timeout/quota/error behavior.
- Browser tests at mobile/tablet/desktop sizes and full customer/seller/admin navigation.
- A full dependency advisory scan (`pip-audit` or equivalent) in an approved environment.
- Production-like smoke tests for Gmail SMTP, actual Gemini access, static/private-media serving, backup/restore, and deployed HTTPS. External tests require separate staging credentials and were intentionally not attempted here.

## Verification performed

- `python manage.py check --deploy`: **7 security warnings** in the current inspected runtime, as detailed under H3.
- Full Django test suite: **74 passed**, isolated temporary SQLite; no failures.
- Django test system check: **passed**, no issues.
- `python -m pip check`: **passed**, no broken requirements.
- Dependency advisory CLI: **blocked**; `pip-audit` is not installed. Manual official-advisory review found the Django and Pillow concerns above.
- No source edits, migrations, production DB operations, real email/API/payment calls, or media modifications.

## Recommended priority

1. Update Django and Pillow to patched compatible versions and run full tests.
2. Verify production-only environment flags on the actual deployment, then require a clean `check --deploy` before release.
3. Make OTP verification consume atomic and add concurrency tests.
4. Add chatbot rate limits and abuse/fallback tests.
5. Run browser-based responsive and navigation checks on staging.
6. Complete the dependency CVE scan and staging integration/backup-restore checks.
