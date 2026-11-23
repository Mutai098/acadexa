ACADEXA TWO REMAINING TEST CORRECTIONS

Overlay these files into the root of your existing C:\project\acadexa folder.

Files:
- templates/admin_allocate_prepared_batch.html
  Updates the no-eligible-worker message to retain the wording expected by the
  existing eligibility test while preserving the full explanation.
- tests/test_acadexa_extensions.py
  Replaces the outdated legacy test that expected an already-assigned worker
  to be rejected. It now verifies that the worker can receive another task.
- test_acadexa_extensions.py
  Keeps the duplicate root-level test file in sync.

No application database, uploads, .env, secrets, or existing project data are
included or changed by this patch.

After extracting, run:
  python -m unittest discover -s tests -v

Note: The modified Python files passed syntax compilation and the patch
contents were checked. A full test run could not be executed in this build
environment because Flask is not installed here and package downloads are
unavailable. Your local environment already has the dependencies installed.
