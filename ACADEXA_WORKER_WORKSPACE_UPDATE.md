# Acadexa worker workspace and allocation eligibility update

## Implemented in this update

- Reworked **My Tasks** into individual assignment cards using the existing Acadexa assignment-card styling.
- Each worker card displays the task title, client name and permanent client reference, subject, education level, premium level, deadline, worker payable amount, status and task reference.
- The **Handle Assignment** action opens the existing assignment work route, retaining the original questions, answer-writing, save/resume, upload and Submit to Client workflow.
- Added a top-right **Upgrade** link and **My Profile** link on My Tasks.
- Added a dedicated Upgrade page with the current level, next sequential level, instructions, code entry, Unlock action and upgrade history.
- Upgrade code redemption checks the worker's current database level and accepts only a valid, unused code for the immediate next level. Code use and level change are conditionally updated to prevent a stale or reused code from advancing a worker twice.
- My Tasks no longer displays loyalty points or stars. My Profile displays Worker ID, education level, premium level, loyalty points and star rating.
- Added the requested no-assignment empty state. Workers without a saved education level can still open My Tasks and see this state.
- Changed the administrator Client–Worker workspace's allocated-task activity from a table to individual task cards, retaining review and bulk Well Done actions.
- The initial allocation worker dropdown now excludes accounts that have not completed one-time administrator activation, verified their email, enabled task access, saved an education level, or that already have an assignment.
- The allocation backend repeats these checks; it does not rely on the dropdown alone.
- The worker-management history page displays the reasons a worker is not eligible for an initial allocation.
- The Add Assignment workflow opened from a worker's management page can still add tasks to an already-assigned worker, provided activation, email verification, task access and education checks pass. This is separate from initial allocation eligibility.
- The administrator no longer manually chooses the premium level in the allocation form; the worker's actual unlocked level is used.
- Simplified the worker dashboard activation banner to only “Your account is ready” and “Complete activation →”.

## Verification

- `python -m py_compile app.py notification_worker.py tests/test_acadexa_extensions.py` — passed.
- Jinja parsing of the modified templates — passed.
- `python -m unittest discover -s tests -v` — **40 tests passed**.
- Added regression coverage for unactivated/unverified workers being excluded, initial allocation being blocked when a worker already has assignments, the My Tasks empty state and navigation, the original Handle Assignment workspace link, and the worker profile details.
- No database schema migration was required for these changes.

## Scope note

This update implements the worker-side changes and eligibility rules listed above. It does not claim that every item in the wider Acadexa master checklist (including the full searchable repository, multi-assignment allocation batches and all dependent dropdown workflows) is complete.
