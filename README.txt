Acadexa - Submitted Work action update

Purpose:
- In Client-Worker > All worker tasks, the action column is now labelled Submitted work.
- Rows with status submitted show a Submitted Work button linking to the task history/review page, where submitted files and versions are listed.
- Other statuses retain a View progress link.
- This table does not mark tasks done or trigger billing. Billing remains a separate review/processing step.

Install:
1. Stop the Acadexa Flask server.
2. Back up acadexa/templates/admin_client_worker_actions.html.
3. Extract the included acadexa folder into C:\project\acadexa and overwrite the template when prompted.
4. Restart the server and open Client-Worker > All worker tasks.

No database, uploads, .env, or user records are changed.
