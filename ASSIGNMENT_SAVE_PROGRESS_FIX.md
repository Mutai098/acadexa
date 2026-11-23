# Acadexa save-progress fix

## Problem addressed
The worker save-progress endpoint now handles the draft form explicitly, reports malformed multipart requests, logs unexpected database/file errors, and preserves earlier answers when only some answer fields are edited.

## Safety
- Saving progress leaves `assignment_claims.status` as `claimed`.
- It does not submit work to the client.
- It does not create or release worker earnings.
- The existing submit-to-client endpoint remains responsible for final submission.
- An additive MySQL/MariaDB migration adds `assignments.questions_json` and `assignment_claims.answers_json` to older databases when absent.

## Install
Back up the project and database. Stop Acadexa, extract this patch into the project root, and replace the included files. Do not replace `.env`, `.venv`, database files, uploads or backups. Restart the app and run `python -m unittest discover -s tests -v`.
