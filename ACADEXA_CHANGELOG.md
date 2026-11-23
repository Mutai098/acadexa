# Acadexa conversion notes

- Rebranded public pages, navigation, favicon, PWA manifest, logo and color system.
- Kept existing member registration/login and separate administrator login/session.
- Replaced assignment browsing with assignment marketplace and worker claim/submission flow.
- Added country, education level, subject, client, client price, worker price, deadline and file upload fields to admin assignment creation.
- Added WhatsApp activation instructions and admin-only membership verification.
- Added admin assignment opening/closing controls.
- Added submission notification email to admin and client billing email action.
- Added idempotent billing ledger: successful client billing email creates pending worker pay; admin approval makes it withdrawable.
- Updated worker earnings/withdrawal balance calculations to use available assignment earnings.
- Preserved withdrawal email verification and manual admin payout recording.
- Added PostgreSQL schema migrations for assignments, claims, earnings and WhatsApp verification.

The old application, session and lesson tables remain in the database for safe compatibility with existing data, but their public navigation and admin dashboard sections are hidden from the new assignment workflow.

## Local database support update
- Added a selectable MySQL/MariaDB backend for local XAMPP testing using PyMySQL.
- Kept PostgreSQL as the default backend so existing live deployments continue to use `DATABASE_URL` unless `DB_BACKEND` is explicitly changed.
- Added MySQL schema conversion for the Acadexa tables, parameter placeholders, settings upserts, and insert-ID handling.
- Updated local setup instructions to use the `acadexa_local` database created in phpMyAdmin.
- The MySQL adapter received static/unit checks in this build environment; a live connection to the user's XAMPP server is still required to complete database integration testing.

- Updated the worker journey so unactivated members can browse open assignments and view full details, while Handle Assignment remains gated.
- Added email OTP verification, phone capture, admin-confirmed WhatsApp membership, and unique per-worker activation codes with expiry, attempt limits, one-use handling and cross-account reuse prevention.
- Replaced the old sample-assignment action with a one-time 1,000-assignment catalogue generator.
- Improved the worker dashboard with earnings summaries, assignment activity, profile, inbox and earnings shortcuts.
- Expanded My Profile with profile-picture upload and editable contact/bio details; changing the WhatsApp phone resets activation for re-verification.
- Added a direct My earnings navigation route while preserving the existing email-verified withdrawal queue.

## Withdrawal and email reliability follow-up
- Withdrawal verification email must be accepted by Brevo before the request is committed.
- Failed initial email delivery rolls back the unverified request; failed resend preserves the prior code.
- Unverified withdrawals no longer reduce available balance; cancellation leaves the balance unchanged.
- Added admin Brevo test-email page and detailed, credential-safe API error logging.
- Permanent worker deletion now clears notification, WhatsApp activation, education-level and saved-assignment foreign-key children.

## 2026-11-20 – Assignment availability email preference
- Removed email delivery for newly available/suggested assignments from previous clients.
- Removed email delivery for 48-hour "assignment still available" reminders on the worker dashboard and scheduled notification job.
- Kept both notifications in Acadexa's in-app notification centre.
- Preserved transactional and important emails, including assignment deadline reminders, security/activation messages, billing, payment and withdrawal notifications.


## 2026-11-20 – Admin new-member and assignment-capacity controls
- Added an admin-only New Members page with a live first-withdrawal 10-day countdown; naturally eligible members leave the queue automatically.
- Added a reason-required, audited per-worker waiver to remove the first-withdrawal waiting restriction without changing registration data or other workers' eligibility.
- Retired the active-assignment slot page and all per-worker slot-grant restrictions.
- Workers can receive unlimited active assignments; the administrator remains in control of every allocation.


## 2026-11-20 – Withdrawal request redesign
- Replaced the always-visible withdrawal form with a polished modal opened by a Withdraw button, including a top-right close control.
- Added Safaricom M-Pesa, Airtel Money and bank transfer payout methods.
- Mobile money numbers require exactly 10 digits; payout details can be saved beside the number field. Bank name, account holder and account number are supported.
- Added a live KES estimate beneath the USD amount field and retained the existing USD balance, minimum, exchange-rate and withdrawal-window rules.
- Added an initial email verification code and 15-second resend wait; the first resend invalidates the previous code. Two code sends are allowed, and a third resend attempt starts a 10-minute lockout countdown.
- Added additive user and withdrawal columns to store payout preferences and resend throttling without rewriting existing withdrawal history.

## 2026-11-20 – Withdrawal success and inline payout saving
- Added a check-mark success confirmation after valid withdrawal-code verification, with an OK action returning to My Earnings.
- The confirmation accurately states that the request is awaiting administrator processing and does not imply that the actual transfer has already been paid.
- Payout-detail Save actions now save asynchronously and keep the withdrawal modal, amount, and entered details in place.
- Saved Kenyan mobile numbers display in 07xxxxxxxx format, including normalization of older 2547xxxxxxxx / 7xxxxxxxx values.
- Retained server-side 10-digit validation and the existing admin payout confirmation workflow.

## 2026-11-20 – Worker-selected payout destinations, activation-code email queue and bulk paid withdrawals
- Withdrawal requests now preserve the worker-selected payout method and destination in each withdrawal snapshot; administrators see the destination and do not select a different payment method.
- Bank payout profiles now store bank country, bank name, optional SWIFT/BIC, account holder and account number for reuse. The country selector uses the ISO country list from `pycountry`; bank name search offers common-bank suggestions while permitting any official bank name to be typed.
- Added an admin bulk mark-paid workflow for verified pending/processing withdrawals. Each selected withdrawal requires its own unique actual transfer reference; the action is transactional, idempotent against already-processed requests, allocates paid earnings and sends an individual payment-confirmation email/in-app notification.
- The payment-confirmation email is sent only after an administrator records the actual external transfer as paid. Acadexa does not itself initiate M-Pesa, Airtel or bank transfers.
- Admin activation codes can now be saved without sending, encrypted at rest, sent individually after saving, or sent in bulk to selected account owners. Bulk save validates all selected codes before saving any. A code's 24-hour validity starts when its email is successfully sent.
- Added `cryptography` for authenticated encryption of saved activation codes and `pycountry` for the complete ISO country selector.


## Latest restructuring — Client task allocation workflow

- Replaced worker-facing public catalogue access and self-claiming with administrator-controlled Client–Worker Actions and worker-only My Tasks.
- Added permanent Worker IDs and Client IDs, saved worker education level, premium-level unlock codes/history, loyalty events, star-rating review and central Help Desk contact settings.
- Added task deadlines, 50%/75% in-app reminders, one-time 2-point late deductions and task-specific allocation audit logs.
- Mark Well Done now archives and automatically bills a task; each task receives an individual billing reference and bulk actions also receive a batch reference.
- Preserved PDF/DOCX submission records, client/worker financial histories, withdrawals, activation records and existing data.
- Both the former rolling 3-submissions-per-24-hours rule and the former 3-active-unfinished-task limit are removed. Workload history is informational only.
- The old catalogue generator remains internal only. Telegram membership confirmation remains manual; bot automation is deferred.


## 2026-11-20 – Unlimited worker assignments and worker-management Add Assignment
- Removed the three-active-assignment validation from new-task and existing-task allocation routes.
- Added an **Add Assignment to this Worker** action to the worker management/history page. It opens the existing Client–Worker Actions form with the worker preselected.
- Retired active-slot navigation and redirected legacy slot-management URLs to the current allocation workflow.
- Added regression coverage for workers already holding more than three active tasks and worker preselection.


## 2026-11-21 – Automatic Telegram membership lock and administrator-only task activation
- Removed the separate email verification-code step from worker activation. No code is sent to verify Telegram membership.
- The activation record marks the account email as verified from the authenticated Acadexa account; Telegram bot linking and channel membership remain the automatic membership proof.
- Kept one final task-unlocking code: only an administrator can save and email it, and only after Telegram membership is confirmed.
- When Telegram reports that a linked worker left the official channel, Acadexa immediately clears task activation, invalidates the previous activation code and creates an in-app lock notification.
- When the worker rejoins, membership is reconfirmed automatically and the worker returns to the admin queue; a new administrator-issued code is required to unlock tasks.
- Added automatic activation-page status checks, automatic redirect to the lock/activation page after membership loss, 8-second partial refresh of the admin activation panel, and 5-second worker notification/badge polling.
- Reworked the verified activation view to hide Telegram instructions after confirmation, show the linked account/membership status and code-entry field, and use a green WhatsApp Help Desk icon button without displaying the phone number.
