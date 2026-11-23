# Acadexa — Client Task Allocation & Worker Earnings

Acadexa is a Flask application for managing client work, allocating tasks to workers, reviewing submissions, billing clients and processing worker earnings. The existing account, database, payment, withdrawal, archive and upload history is retained.

## 1. Technology

- Python 3.10+ and Flask
- MySQL/MariaDB for local XAMPP development or PostgreSQL for the live host
- Brevo transactional email
- ReportLab and python-docx for submission PDF/DOCX records
- OpenPyXL for spreadsheet exports

## 2. Safe update instructions

**When updating an existing Acadexa installation, do not create a new database, delete records, or reset migrations.**

1. Back up the existing database and the complete `uploads/` folder.
2. Extract this ZIP into a separate working copy of the existing project.
3. Keep the existing `.env` file unchanged. Do not replace it with `.env.example`.
4. Keep the existing MySQL/PostgreSQL database and its credentials.
5. In PowerShell, open the extracted `acadexa` folder and activate the virtual environment:
   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
   If the virtual environment already exists, activate it instead of recreating it.
6. Start the web application:
   ```powershell
   python app.py
   ```
7. Start the scheduled notification worker in a **second PowerShell window**:
   ```powershell
   .\.venv\Scripts\Activate.ps1
   python notification_worker.py
   ```
   The notification worker checks task deadlines and withdrawal-window reminders once per minute. It must remain running for scheduled reminders to be delivered.
8. Open `http://127.0.0.1:5000` (or your configured public URL).

The startup migrations are additive. They add worker/client identity fields, task allocation metadata, reminder tracking, premium-level and loyalty history, star reviews, action logs and per-task billing references. Existing database records and file paths are not intentionally reset or deleted. Back up before the first updated startup.

## 3. Configuration

Keep the existing database and Brevo settings in `.env`. The following optional settings are supported:

```env
PUBLIC_BASE_URL=https://your-acadexa-domain.example
ACADEXA_HELP_DESK_NUMBER=0753209886
ADMIN_NOTIFICATION_EMAIL=your-admin-report-address@example.com
```

- `PUBLIC_BASE_URL` is used when constructing task links in worker emails.
- `ACADEXA_HELP_DESK_NUMBER` controls the Help Desk WhatsApp number displayed in worker instructions.
- `ADMIN_NOTIFICATION_EMAIL` receives consolidated billing reconciliation reports.
- Brevo must be configured for activation, task allocation, withdrawal and payment approval emails. If it is not configured, in-app records still work but email delivery cannot be completed.

Do not paste real API keys or database passwords into source code or share them in screenshots.

## 4. Administrator workflow

Admin sign-in remains separate at `/admin/login`. The main task workflow is **Admin Dashboard → Client–Worker Actions**.

1. Create or select a client in **Client Database**. Each client receives a permanent Client ID such as `CL-000123`.
2. Select the client and a worker. Workers have permanent IDs in the format two letters plus five digits, such as `AB48291`.
3. Enter the task title and instructions, country, institution/locality if relevant, education level, subject, client price, worker payable amount, premium level and exact deadline date/time.
4. Allocate the task. The selected worker must have the matching education level, must have unlocked the selected premium level, and must have an available active-task slot.
5. The worker receives an in-app notification and an Acadexa email. The task appears only in that worker's **My Tasks** page.
6. Monitor submissions from Client–Worker Actions. Review a task and choose **Mark Well Done** when the client is satisfied.
7. Mark Well Done automatically archives the submission and records client billing. Each task gets its own billing reference, even when several tasks are processed in one batch.
8. Worker pay is recorded using the worker-payable amount, not the client charge. It remains pending until an administrator approves all or part of it in **Worker Payment Approval**.

Prepared or legacy unallocated tasks can also be allocated from the unallocated-task list. Public catalogue publishing and worker self-claiming are disabled.

## 5. Worker workflow

1. A worker registers and selects one education level in their profile. The education level is saved to the profile and is used when tasks are allocated.
2. The worker joins the official Acadexa Telegram channel and links their Telegram account through the Acadexa verification bot. The bot confirms membership automatically; no email code is sent to prove membership.
3. Once membership is confirmed, an administrator manually issues the final task-unlocking code. Acadexa emails that code only to a worker whose Telegram channel membership is confirmed. The worker enters the code to unlock My Tasks.
4. Telegram `chat_member` updates monitor membership. If a linked worker leaves the channel, Acadexa automatically locks task access, invalidates the previous activation code and notifies the worker. After rejoining, the worker returns to the administrator queue for a fresh code.
4. The worker opens **My Tasks** to see only tasks allocated to their account. They can open/continue a task, save progress and submit it using **Submit to Client**.
5. The task remains in history while awaiting review, completed, billed or paid. Submission PDF and DOCX records are generated and retained as versioned documents.
6. Workers can see their Worker ID, education level, premium level, loyalty points, ten-star rating and premium-level activation history.

## 6. Task rules and reminders

- A worker can receive an **unlimited number of assignments**. The former three-active-task ceiling and slot-grant workflow have been removed.
- Administrators control all allocation. From a worker's management/history page, choose **Add Assignment to this Worker**; the Client–Worker Actions form opens with that worker preselected, then the administrator chooses the client and task.
- The former rolling 24-hour submission limit has also been removed; workload history remains informational and does not block allocation.
- There is no public Available Tasks catalogue, no worker claim button and no Saved for Tomorrow/bookmark feature.
- Tasks have a specific deadline date and time. The notification worker sends in-app reminders at 50% and 75% of the allocated task duration. For a 7-hour task, these occur at approximately 3.5 hours elapsed and 5.25 hours elapsed.
- Reminders are recorded to prevent duplicates and stop after submission.
- Submitting after the deadline deducts **2 loyalty points once per task**. The deduction is recorded in the worker loyalty history and the worker is notified.

## 7. Premium levels, loyalty and stars

- Level 0 is the free starter level. Workers can receive tasks at Level 0; those tasks generally have lower-paying prices. Higher levels can unlock access to better-paying opportunities.
- Levels 1–5 unlock separately and sequentially. A worker must unlock each lower level before the next one can be unlocked.
- An administrator issues a worker-bound, single-use code for the next eligible level. The worker enters the code in My Tasks.
- Each successful level upgrade adds **4 loyalty points** (maximum 100) and **1 star** (maximum 10).
- New Level 0 workers start with 12 loyalty points and 3 stars.
- Acadexa calculates a suggested star rating using loyalty and deadline punctuality (a base rating, a loyalty component and a punctuality adjustment). An administrator reviews and confirms the rating.
- The Help Desk contact is managed centrally in **Contact Settings**.

## 8. Review, billing and worker payments

- Individual or bulk **Mark Well Done** actions archive the work and automatically create client billing records.
- Each task has an individual billing reference; bulk actions also have a batch reference.
- Failed/rejected billing must not create worker earnings. Billing rejection retains the task and submission history and requires a reason.
- Worker pay uses the stored worker-payable amount. It begins as pending pay.
- Administrators can approve full or partial amounts, including bulk selections. Unapproved amounts remain pending.
- After an approval operation, each affected worker receives one consolidated Acadexa email listing task references, individual approved amounts, the total approved in that operation and the current available balance.
- Clients are not emailed after billing. If a client has an Acadexa account matching the client record email, client updates are delivered in-app.
- The administrator receives a consolidated billing reconciliation report when `ADMIN_NOTIFICATION_EMAIL` is configured.

## 9. Withdrawals

Existing withdrawal and payment records are retained.

- The first withdrawal becomes eligible after 10 complete days from registration. Workers can continue working and earning before then.
- Supported payout methods remain Safaricom, Airtel and bank transfer.
- Kenyan mobile numbers must be entered as 10 digits. Kenya is the default bank country; the country field is searchable and bank suggestions are provided.
- Payout details can be saved from the withdrawal form without losing the form state. The form uses an asynchronous save action.
- Verification codes have a resend countdown. The initial code plus one resend are allowed; a further request triggers a 10-minute cooldown. Resending invalidates the previous code.
- Bulk withdrawal approval moves eligible requests to Processing, not Paid. A withdrawal is marked Paid only after the real transfer is made and an individual payout reference is recorded.

## 10. Administration pages

- `/admin` — dashboard and counters
- `/admin/client-worker-actions` — create and allocate tasks, view submissions and mark tasks Well Done
- `/admin/assignments` — search and manage prepared task records
- `/admin/clients` — client database, permanent Client IDs and client history
- `/admin/activation-codes` — search workers by Worker ID and save activation codes
- `/admin/premium-workers` — Level 1–5 worker tables and code issuance
- `/admin/worker-star-reviews` — suggested ratings and administrator confirmation
- `/admin/contact-settings` — central Help Desk number
- `/admin/completed-assignments` — permanent archive, billing and payment history
- `/admin/worker-payments` — pending-to-available worker payment approval
- `/admin/audit-log` and `/admin/search` — administrator audit and global search

The legacy catalogue-generation code is retained internally for compatibility/testing, but workers cannot browse or claim from a generated catalogue.

## 11. Backups

Run `python backup_acadexa.py` after configuring `.env`. The script creates a database dump and a separate ZIP of private uploads. Store both backups securely away from the application computer. The script intentionally does not include `.env`; keep the existing `.env` in a separate secure backup.

## 12. Tests

Run:

```powershell
python -m unittest discover -s tests -v
```

The included 33 tests cover task allocation, worker-only My Tasks access, deadline reminders, late loyalty deductions, Worker/Client ID formats, premium upgrades, loyalty caps, star confirmation, activation-code delivery, archive snapshots, PDF/DOCX submission versions, individual/bulk billing, billing references, partial worker-pay approvals, withdrawal rules and payout allocation.

The automated suite uses isolated in-memory test databases. A live MySQL/PostgreSQL migration and a live Brevo email-delivery check must still be performed against the deployment's configured services before production use.


## 13. Deferred enhancements

- Telegram membership is verified automatically through the configured bot webhook; final task activation remains administrator-issued.
- A native mobile application and push-notification integration are not included in this Flask web release. The in-app notification events and task links are available as the web workflow foundation.
