# Client review and Well Done confirmation update

## Behaviour
- The assignment preparation form now includes an explicit **Retrieve client information from database** link below the client selector. Changing the selected client continues to load the profile automatically.
- When a worker submits an assignment, Acadexa creates a random, single-use client review link and emails it to the assignment's saved client email address.
- The review link expires after 14 days. The client can open the submitted file(s) and confirm **Mark as Well Done**.
- Confirmation changes the claim from `submitted` to `completed`, archives the completed submission, closes the assignment, and creates the worker's earning with status `pending` (idempotently).
- The client confirmation does not make funds withdrawable. An administrator must still use the existing pending earning approval workflow.
- The raw review token is never stored; only its SHA-256 hash is stored. Old links are invalidated when a newer submission version is issued.

## Installation
1. Back up the current project and database.
2. Stop Acadexa.
3. Extract this update into the project folder, replacing the included files.
4. Keep the existing `.env`, `.venv`, database, uploads and backups.
5. Start Acadexa normally so the additive `client_confirmation_tokens` table is created.
6. Run `python -m unittest discover -s tests -v` in the existing Windows virtual environment.

## Important
The email must be deliverable to the client's saved email address. Seed profiles using reserved `.invalid` email addresses are test data and cannot receive messages. Live email delivery, public URL reachability, and client review from an external browser must be tested in the deployed environment.
