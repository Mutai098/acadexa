Acadexa patch: Save Progress / client review test setup

Files in this patch:
- app.py
- tests/test_acadexa_extensions.py

Changes:
1. Updated three stale test expectations to match the requested user-facing "Tasks" terminology.
2. Added the client_confirmation_tokens table to the SQLite test fixture, with a schema check, so client-review token logic is tested against the table it uses.
3. Added an additive migration for assignment_claims.answers_json. Existing rows are preserved; the new column is nullable and the save route already treats an empty/NULL value as an empty answer set.

Install:
1. Stop the Acadexa server.
2. Back up your current app.py and tests/test_acadexa_extensions.py.
3. Extract this ZIP into the Acadexa project root, allowing app.py to overwrite and placing the tests folder in its existing location.
4. Do not replace .env, .venv, uploads, backups, or your database.
5. Restart the app and run:
   python -m unittest discover -s tests -v

This patch was syntax-compiled in the build environment. The full unittest suite could not be executed here because the uploaded Windows virtual-environment contains platform-specific binary dependencies that cannot be imported in this Linux test container. Run the command above in your Windows .venv and share the complete output if anything fails.
