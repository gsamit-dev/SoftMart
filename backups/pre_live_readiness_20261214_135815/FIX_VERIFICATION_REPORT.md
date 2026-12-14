# SoftMart 8-Issue Remediation & Verification

**Date:** 2026-12-14  
**Result:** All 8 findings addressed. Full automated suite passes.

## Remediation summary

| Finding | Resolution |
| --- | --- |
| H1 — Submitted software payments could be stranded | Software purchase rejection/cancellation now checks the locked payment state. Submitted payments remain reviewable; payment rejection remains final and preserves its transaction ID. Buyers can request a refund/resolution after submitting payment. Refund approval blocks concurrent payment approval, duplicate active requests and repeated refund completion. Refund transitions lock the purchase, payment and refund rows in a consistent order. |
| H2 — Missing software payment URL | Registered the existing CSRF-protected `products:pay` POST view. It locks and verifies a published product and the signed-in buyer’s purchase, rejects closed purchases, and creates the buyer-bound payment record. Added an end-to-end Buy Now → payment submission → admin approval → license assignment test with CSRF checks enabled. |
| M1 — Missing admin payout URLs | Registered both existing payout views under the admin namespace. Existing admin-only checks remain. Payout creation and settlement run atomically, serialize on the seller, reject reused paid transfer references, and permit only pending → paid/failed once. Added role and transition tests. |
| M2 — Four-character password minimum | Raised the Django minimum to 12 while retaining the existing similarity, common-password and numeric-password validators. Added registration, OTP reset and password change tests. |
| M3 — Stale owner on available licenses | Reservation release now clears owner and assignment timestamps. Added a dry-run-by-default, repeatable repair command. After backing up and reviewing the 41 matching rows, applied the repair; 0 available licenses retain an owner. |
| M4 — Download test disagreed with seller-approval flow | Kept the existing seller approval requirement as the business rule. Updated the payment/download test to exercise buyer request → seller approval → authorized download. |
| L1 — Root test command found zero tests | Added a project-root test discovery entry point and documented `python SoftMart\manage.py test`. That command now discovers the full suite. |
| L2 — Proxy HTTPS setup was deployment-dependent | Kept proxy header trust opt-in. Updated deployment instructions to enable `DJANGO_TRUST_X_FORWARDED_PROTO=true` only when a trusted TLS proxy overwrites `X-Forwarded-Proto`. |

## Database safety and correction

- SQLite online backup created before the data correction: `SoftMart/backups/db_pre_bugfix_20261214_124814.sqlite3`.
- Backup `PRAGMA quick_check`: **ok**.
- Repair command dry run reported **41** eligible rows; applying it changed only their stale `owner` field. No license keys, payments, orders or purchase rows were deleted.
- Post-repair: **0** available catalog licenses with an owner; SQLite quick check **ok**; foreign-key violations **0**.
- No migrations were created or run. `.env`, Gmail SMTP configuration, public/private media and product files were not modified.

## Final verification

- `python SoftMart\manage.py test` from the outer project directory: **74 tests passed**; Django system check passed.
- Focused remediation run: **14 tests passed**.
- `python manage.py check`: **passed**, no issues.
- `python manage.py makemigrations --check --dry-run`: **passed**, no model changes detected.
- `python -m pip check`: **passed**, no broken requirements.
- All **80 HTML templates compiled**.
- Tests used temporary SQLite and media paths; they did not use the production database or media directory.

Some existing Gemini fraud/review tests attempted an outbound connection. The OS sandbox denied the socket; the application fallback ran and the full test suite still passed. No live Gmail delivery or real bKash/Nagad transfer was attempted.
