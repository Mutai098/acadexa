# Acadexa – Allocation, Workspace and Fresh-Start Update

## Changes made in this revision

1. Reworked Stage A preparation form into a guided sequence: client → subject → country/institution-filtered instructions → repository assignment titles → save prepared list.
2. Client selection automatically displays the saved permanent client reference, country, state and institution.
3. Repository choices are filtered in the browser by the selected client's country and institution, then by subject and matching instructions. The server continues to revalidate country and institution when the form is submitted.
4. Reworked Stage B allocation into a data table, one row per ready-made assignment, with separate worker-payable and deadline inputs.
5. Reworked the administrator Client–Worker workspace from assignment cards into a table containing task reference/title, client/reference, worker/Worker ID, payable amount, deadline, progress status, batch and action.
6. Added a worker Task History page and a My Tasks link. It shows submission, administrator review, billed status, payment approval/available balance and amounts paid through withdrawals.
7. Added `reset_work_history.py`, an explicit-confirmation reset utility. It clears old assignment work, submissions/versions/archives, assignment billing/earnings, worker withdrawals and withdrawal allocations, adjustment/lesson earning history, old allocation/preparation batches, task notifications and work-related audit events.
8. The reset utility preserves worker/client accounts, credentials, email verification, one-time activation status/codes, Worker IDs, education, premium levels, loyalty points, stars, account/activation payment records, settings and the central task repository.
9. The reset utility removes only submission files referenced by the deleted work records and only when they resolve inside the private uploads directory. Repository attachment files are preserved.

## Fresh-start reset – run on the deployment machine

The live database has not been modified by producing this ZIP. After extracting the project and confirming `.env` points to the intended database:

1. Run `python backup_acadexa.py`.
2. Verify the generated database dump and uploads ZIP in `backups/`.
3. Stop the Acadexa app and notification worker.
4. Run `python reset_work_history.py --backup-confirmed --confirm RESET-ACADEXA-WORK-HISTORY`.
5. Restart with `python app.py`.

The reset is destructive and should be run only once against the intended database. It does not delete or recreate accounts and does not change verified/unverified or activated/unactivated statuses.

## Remaining deployment checks

- Run the automated Flask test suite in the project's Windows virtual environment.
- Test the dropdown chain in a browser using clients from at least two countries and multiple institutions.
- Confirm the current client arrangement amounts and repository institution labels before allocation.
- Test a complete live cycle: prepare → allocate → worker save/upload → submit → admin Mark Well Done (automatic billing) → admin worker-payment approval (available balance) → withdrawal → mark paid.
- Verify Brevo delivery and MySQL/PostgreSQL reset behavior on the actual deployment database.

This revision does not claim that the live database reset or live email/payment delivery has been performed from this build environment.
