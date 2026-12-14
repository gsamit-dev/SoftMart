# SoftMart Django Project Audit

> Historical snapshot: findings below were recorded before remediation. For current status and re-verification, see [FIX_VERIFICATION_REPORT.md](FIX_VERIFICATION_REPORT.md).

**Audit mode:** Read-only application audit. No application code, migrations, `.env`, database, or uploaded media were modified. Automated tests used temporary database and media paths. The report file is the only requested artifact created by this audit.

## 1. Total issues found

**8 actionable findings:** 0 critical, 2 high, 4 medium, and 2 low. The report also records test coverage gaps and environment-dependent checks that could not be fully exercised.

## 2. Critical bugs

None found in this audit.

## 3. High-priority bugs

### H1. A software order can be rejected after payment submission, leaving the payment unapprovable

- **File and location:** [`orders/services.py:199`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/orders/services.py:199>); payment approval rejects closed purchases in [`payments/verification.py`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/payments/verification.py:130>); refund request is limited to paid purchases in [`payments/views.py:382`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/payments/views.py:382>).
- **Error:** `decide_soft_purchase()` accepts `reject` without checking whether a payment has already been submitted. The catalog order flow has this guard, but the software purchase flow does not.
- **Steps to reproduce:** A buyer submits manual payment for a software purchase. The seller rejects the purchase from Seller Inventory. An admin or seller then tries to approve the submitted payment.
- **Expected result:** Rejecting a purchase with a submitted payment is blocked until the payment is resolved, or the buyer has a supported refund path.
- **Actual result:** The purchase becomes `rejected`; payment approval then refuses the closed purchase. The purchase is not marked paid, so the buyer cannot use the software refund-request endpoint. A manual transfer can be left unresolved outside the app.
- **Suggested solution:** Apply the same submitted-payment guard used by `decide_order()` to software rejection/cancellation. Provide an explicit refund or resolution state for already-submitted transfers.
- **Security/financial impact:** High. A valid manual transfer can become impossible to reconcile through the normal workflow.

### H2. The software purchase page reverses a URL that does not exist

- **File and location:** [`templates/products/payment.html:7`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/templates/products/payment.html:7>); registered purchase route in [`products/urls.py:11`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/products/urls.py:11>); unregistered checkout view in [`products/views.py:553`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/products/views.py:553>).
- **Error:** The template posts to `products:pay`, but there is no URL pattern with that name. A `confirm_payment()` view exists but is not registered in `products/urls.py`.
- **Steps to reproduce:** Open a published software product and select **Buy Now**. The `buy_product()` view renders `products/payment.html`.
- **Expected result:** The purchase page renders and its form proceeds to the manual payment checkout.
- **Actual result:** Rendering attempts to reverse `products:pay` and raises `NoReverseMatch`; the software purchase flow cannot continue.
- **Suggested solution:** Register the intended payment-confirmation route and use its actual URL name in the template, or point the form directly to the existing payment checkout flow.

## 4. Medium-priority bugs

### M1. Seller payout controls use two unregistered URL names

- **File and location:** [`templates/dashboard/admin/payments.html:7-8`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/templates/dashboard/admin/payments.html:7>); payout views exist at [`dashboard/views.py:759`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/dashboard/views.py:759>) and [`dashboard/views.py:804`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/dashboard/views.py:804>), but are absent from [`dashboard/urls.py`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/dashboard/urls.py>).
- **Error:** The template refers to `dashboard:admin_record_payout` and `dashboard:admin_payout_action`, neither of which is registered.
- **Steps to reproduce:** Open Admin → Payments with at least one seller financial row or a pending payout.
- **Expected result:** The payout form and pending-payout actions render and submit.
- **Actual result:** Rendering those rows raises `NoReverseMatch`; payout recording/settlement controls are unusable.
- **Suggested solution:** Add named URL patterns for both existing views and verify the POST permissions and state transitions.

### M2. Password policy allows four-character passwords

- **File and location:** [`SoftMart/settings.py:127-131`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/SoftMart/settings.py:127>).
- **Error/risk:** `MinimumLengthValidator` is configured with `min_length=4`. The common-password, numeric-only, and user-similarity validators reduce risk but do not make a four-character minimum resistant to guessing.
- **Steps to reproduce:** Register or reset a password with a non-common, non-numeric four-character string that is not similar to the user's attributes.
- **Expected result:** The application enforces a password length appropriate for account security.
- **Actual result:** Such a password can pass validation.
- **Suggested solution:** Agree on a stronger minimum (commonly 12 or more characters) and consider breached-password checking. This finding records the security trade-off; the four-character setting was an explicit earlier product instruction.

### M3. Available license rows retain an owner in the live database

- **File and location:** [`orders/services.py:35`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/orders/services.py:35>) resets a released key's status and order but does not clear `owner_id`; the owner field is in [`catalog/models.py:153`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/catalog/models.py:153>).
- **Error/data finding:** A read-only check found **41 of 65 `available` license rows still have an owner**. Foreign-key integrity is valid, but these rows have stale ownership metadata and are eligible for reassignment while retaining the former owner association.
- **Steps to reproduce:** In the database, count `catalog_license` rows where `status='available' AND owner_id IS NOT NULL`; inspect available entries in seller license inventory.
- **Expected result:** Available inventory has no customer owner; ownership is set only when a key is assigned.
- **Actual result:** Available keys can display an old owner and retain that association until reassigned.
- **Suggested solution:** Clear owner and assignment fields when returning a license to stock, then review the 41 existing rows before applying any data correction. No database changes were made during this audit.

### M4. Existing payment test and current download authorization disagree

- **File and location:** [`orders/views.py:281-292`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/orders/views.py:281>); failing test [`payments/tests.py:235-293`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/payments/tests.py:235>).
- **Error:** The download view now requires `download_request_status='approved'`. The existing test approves payment, confirms the order, assigns its license, then downloads without submitting a seller-approval request.
- **Steps to reproduce:** Run `payments.tests.ManualBkashPaymentTests.test_seller_can_approve_nagad_payment_and_admin_cannot_change_final_decision`.
- **Expected result:** The test's expected 200 response, or a revised test for the seller-approval product rule, should match the intended business behavior.
- **Actual result:** The request returns 404 because the item has not had a download request approved.
- **Suggested solution:** Decide whether seller approval is mandatory. If it is, update the test and ensure all customer flows submit the request. If it is not, remove the extra gate. Do not silently change this policy without product approval.

## 5. Low-priority issues

### L1. Running the test command from the documented outer directory discovers zero tests

- **File and location:** The test modules are under the Django application directory, including [`payments/tests.py`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/payments/tests.py>) and [`sellers/test_license_management.py`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/sellers/test_license_management.py>); `manage.py` is under `SoftMart/`.
- **Steps to reproduce:** From the outer `Soft Mart` directory run `python SoftMart/manage.py test`.
- **Expected result:** The project suite is discovered and executed.
- **Actual result:** Django reports **0 tests found**. Passing the app/module labels explicitly discovers all 60 tests.
- **Suggested solution:** Add a project-level test package or document a single explicit test command that includes all apps.

### L2. Reverse-proxy HTTPS depends on an explicit deployment variable

- **File and location:** [`SoftMart/settings.py:37-41`](</D:/samit/SoftMart_001/SoftMart_001/Soft%20Mart/SoftMart/SoftMart/settings.py:37>).
- **Risk:** `SECURE_SSL_REDIRECT` is on in production, while `SECURE_PROXY_SSL_HEADER` is trusted only when `DJANGO_TRUST_X_FORWARDED_PROTO=true`.
- **Steps to reproduce:** Deploy behind a TLS-terminating proxy that forwards HTTP to Django without setting this environment variable.
- **Expected result:** Django recognizes the original HTTPS request and serves the page.
- **Actual result:** Django may repeatedly redirect to HTTPS because the upstream request appears to be HTTP.
- **Suggested solution:** Set the variable only when the trusted proxy overwrites `X-Forwarded-Proto`; verify this in deployment configuration. The header is intentionally not trusted by default.

## 6. Security vulnerabilities

- **Password strength:** Four-character minimum is the main confirmed authentication risk (M2). Login attempts are rate-limited by cache, but the policy still permits a small password search space.
- **Submitted-payment rejection:** H1 can strand a real manual transfer and bypass the application's normal refund workflow.
- **Download authorization:** The file endpoint checks order/payment/license ownership and seller approval. The current mismatch is a workflow/test conflict (M4), not an unauthenticated file disclosure found in this audit.
- **Private uploads:** Product installers and payment proofs use private storage; the payment proof view applies customer/seller/admin ownership checks. No public route serving private storage was found.
- **Admin and seller access:** Admin views use `admin_required`; seller inventory/payment actions check seller role, active status, and ownership. Existing tests cover several cross-role cases.
- **Production requirements:** Production rejects missing secret/host/email configuration and now rejects local memory/file cache backends. Reverse-proxy header trust must still match the actual proxy configuration (L2).
- No credentials, `.env` values, API keys, or customer payment data were read into this report.

## 7. Features working correctly

- Django system checks: **0 issues**.
- Dependency consistency: `pip check` reported **no broken requirements**.
- Model/migration drift: `makemigrations --check --dry-run` reported **no changes detected**.
- Existing database, checked read-only: SQLite `quick_check=ok`; **0 foreign-key violations**; **99 applied migrations** and **0 pending migrations**.
- Database constraint spot checks: **0** invalid payment targets, **0** invalid license product targets, **0** invalid order-action targets, and **0** duplicate non-empty transaction IDs.
- All **80 HTML templates compile**. A scan of **348 literal `{% url %}` references** found **3 missing URL names**, documented in H2 and M1.
- Explicit test-module run covers registration/profile helpers, catalog review, checkout/reservation expiry, OTP, notifications, manual payment decisions, CSV/XLSX parsing, license expiry, and selected admin/seller permissions.
- CSV/XLSX parser tests and duplicate transaction ID/amount tests are present.

## 8. Features not working or not verified

- **Software product purchase:** Broken at the `products/payment.html` step because `products:pay` is missing (H2).
- **Soft-product rejection after payment submission:** Payment resolution/refund workflow is incomplete (H1).
- **Admin seller payouts:** Payout controls cannot reverse their URL names when payout rows are rendered (M1).
- **Catalog direct download:** Existing test expects immediate download after payment; current code requires an extra seller approval state (M4).
- **Live external services:** A real Gmail SMTP delivery and bKash/Nagad transfer were not attempted. Gemini-related tests attempted outbound sockets; the sandbox blocked network access, so live Gemini behavior is unverified.
- **Responsive UI:** CSS contains 11 `@media` rules, but no real browser/device viewport or visual regression run was available. Responsive behavior is therefore not certified.

## 9. Missing test coverage

- Reject/cancel a soft purchase after a payment is submitted; verify the payment remains resolvable or refundable.
- Complete the software `Buy Now` → payment submission → approval → license delivery/download flow, including URL/template rendering.
- Render the admin Payments page with seller financial rows and pending payouts; exercise payout create/paid/failed transitions.
- Align the catalog download test with the selected seller-approval policy and test the request → approval → download path.
- Test concurrent license assignment/import and stock accounting, including canceled-order release and owner reset.
- Test password registration/reset/change validators, OTP resend/IP limits, and concurrent one-time OTP consumption.
- Render all app pages through the test client and validate responsive layouts at common mobile/tablet/desktop widths.
- Add a default test-discovery command so the documented project-root test command cannot silently report zero tests.

## 10. Recommended fixes

1. Fix H1 first: prevent rejecting a software purchase once payment is submitted; define a refund/resolution path for existing pending transfers.
2. Restore the software purchase route/template wiring in H2 and test the complete purchase workflow.
3. Register the payout routes in M1 and test both payout forms.
4. Decide the seller-approval policy for M4; align UI, view, notification, and test behavior.
5. Review the existing 41 owner-linked available license records, then clear stale owner metadata in a separately approved, backed-up data operation.
6. Revisit the four-character password policy with the product owner and set a stronger minimum if permitted.
7. Add an explicit all-app test command and a deterministic no-network AI test configuration.
8. Confirm the production shared cache, SMTP, trusted reverse-proxy header, secret, host, private-media, and scheduled expiry-job settings before deployment.

## Test execution record

- `manage.py check` with isolated test settings: **PASS**, 0 issues.
- `manage.py test` from the outer project directory: **0 tests discovered**.
- Explicit app/module test run: **60 tests, 59 passed, 1 failed** (`payments.tests.ManualBkashPaymentTests.test_seller_can_approve_nagad_payment_and_admin_cannot_change_final_decision`; 404 instead of expected 200 at the download step).
- Repeated explicit run: same **59/60** result. Network attempts from Gemini-dependent paths were denied by the sandbox.
- `makemigrations --check --dry-run`: **PASS**, no model changes detected.
- `pip check`: **PASS**.
- Original SQLite database was only queried in read-only mode. Test database and test upload storage were isolated under the operating-system temporary directory.

**No fixes were applied. This report is ready for review and approval before remediation.**
