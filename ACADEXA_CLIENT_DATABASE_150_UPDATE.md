ACADEXA CLIENT DATABASE AND CLIENT-FIRST PREPARATION UPDATE

WHAT CHANGED
- Added a saved education_level field to client records using a safe additive database migration.
- Added an authenticated database endpoint used by the preparation screen to fetch the selected client's complete saved profile.
- Selecting a client now loads the saved reference, name, country, state/region, institution, education level, email, phone and billing arrangement from the database.
- The preparation screen now filters repository questions by country and education level, then provides separate subject and subject-title selectors. Task prompts and instructions are displayed after a title is selected.
- Repository selection is validated server-side against the client's country and education level.
- File-upload tasks inherit the client's saved education level; the administrator no longer chooses a different level for that client.
- Added education-level fields to client registration/editing and the client export.
- Added an active client-directory limit of 150.
- Added a one-time versioned seed for up to 150 synthetic client profiles: USA (Florida and Texas), Canada (Ontario and Alberta), and United Kingdom (Greater London). Each seeded region has three institutions, with ten students at one education level in each institution; all three levels occur in every region.
- The new references use country/region codes such as US-FL-1001, CA-ON-2001 and UK-LON-3001.
- The migration archives only the old generated DEMO-CL profiles. It does not delete client records, assignments, submissions, billing, worker accounts or historical records.

IMPORTANT DATA NOTE
The 150 seeded profiles are synthetic test profiles, not verified real customers. Their email addresses use the reserved .invalid domain. Replace details with verified client information before real billing or communication.

INSTALLATION
1. Back up the current project folder and database before applying the update.
2. Stop the running Acadexa server (Ctrl+C).
3. Extract the ZIP into the existing C:\project\acadexa folder and allow the included files to be replaced.
4. Keep your existing .env, .venv, venv, database, uploads and backups. The ZIP intentionally excludes .env and virtual environments.
5. Activate the existing virtual environment in PowerShell:
   Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
   .\.venv\Scripts\Activate.ps1
6. Start Acadexa normally. Its existing database initialization performs the additive education_level migration and one-time client-directory seed. Do not reset or recreate the database.
7. Open Admin > Client Database and confirm the active client count and education levels.
8. Open Prepare Assignments, select a client and confirm the profile status changes to “Client profile loaded successfully from the database.” Choose a source, subject, title and questions.
9. Run the test suite:
   python -m unittest discover -s tests -v

VERIFICATION
The updated app.py passes Python syntax compilation. The changed templates pass Jinja parsing, and the client-preparation JavaScript passes Node syntax checking. Full Flask application tests and live database migration tests could not be run in the packaging environment because Flask and the project's runtime dependencies were unavailable there. Run the test command above in the project's Windows virtual environment before using the update operationally.
