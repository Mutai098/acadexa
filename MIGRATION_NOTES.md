# Acadexa update – migration and preservation notes

This update is additive. It does not reset users, clients, assignments, worker balances, payment records, or existing uploads.

## Startup migration

The existing `init_db()` startup migration adds missing columns and creates these tables when the application starts:

- `assignment_archives`
- `assignment_submission_versions`
- `billing_batches`
- `billing_batch_items`
- `audit_logs`
- `withdrawal_earning_allocations`

It also adds `assignments.region`, `assignments.locality`, `assignments.institution`, `assignment_claims.completed_at`, `withdrawals.payout_reference`, and `assignment_earnings.approved_amount` if missing. Existing `available` earnings are backfilled to `approved_amount=amount` so previously approved balances are retained.

Do not delete or replace your existing MySQL database. Take a database and uploads backup before the first updated application startup. The application then applies the additive schema changes automatically.

## Apply the update

1. Keep a secure copy of the existing `.env`.
2. Back up the database and `uploads/` using `python backup_acadexa.py` (requires `mysqldump` or `pg_dump` on PATH).
3. Extract the updated ZIP over a copy of the working folder, preserving the existing `.env`, database and uploads.
4. Install/update dependencies: `pip install -r requirements.txt`.
5. Start the application normally. `init_db()` performs the additive migration.
6. Run tests with `python -m unittest discover -s tests`.

For a syntax/template-only check without connecting to the live database, set `ACADEXA_SKIP_DB_INIT=1` before importing `app`.

## Finance semantics

- Successful billing creates one assignment earnings record using that assignment's worker-payable amount.
- `approved_amount` tracks the portion of worker pay moved to Available Balance. The remaining amount stays Pending.
- A withdrawal is first approved for processing (`processing`); it is only marked `paid` after an administrator records its individual payout reference.
- Paid withdrawals are allocated to approved assignment earnings oldest-first for per-assignment payment history. This allocation does not subtract the withdrawal a second time from the worker balance.
- Rejected billing never creates worker earnings.


## Client task restructuring migrations

The current application startup adds columns and tables only. New columns include:
- `users.worker_id`, `premium_level`, `loyalty_points`, `star_rating`, `selected_education_level`
- `clients.public_id`
- `assignments.assigned_level`
- deadline reminder and one-time late-deduction fields on `assignment_claims`
- `billing_batch_items.billing_reference`

New tables include premium level codes/history, loyalty events, star reviews, deadline reminder events and client-worker action logs. Existing worker IDs and client IDs are backfilled without changing account primary keys. Existing billing items receive a stable legacy billing reference.

Back up the live database and uploads before the first updated startup. Do not run reset scripts or recreate the database.
