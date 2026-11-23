# Acadexa Education Prompt and YouTube Getting-Started Link

## Changes
- After a worker successfully enters the administrator-issued task activation code, Acadexa opens the worker dashboard with an education-level selection modal.
- The modal includes an X close control. Closing it leaves the worker on the normal dashboard and does not reverse activation.
- Workers can save one to three education levels in the modal or later from My Profile.
- Workers without a saved education level can still open their dashboard and My Tasks. They remain ineligible for task allocation until at least one education level is saved; the existing allocation eligibility check remains in place.
- The dashboard and profile display a reminder while no education level is saved.
- The profile includes a shortcut to the existing premium-level upgrade page.
- Admin Contact Settings now includes a YouTube tutorial URL field. When saved, the public home page displays a “How to get started” button that opens the configured video in a new tab.

## Installation
1. Stop the local Acadexa server with Ctrl+C.
2. Extract this ZIP into the existing project folder (for example, `C:\project\acadexa`).
3. Allow the files to replace existing files. Do not delete or replace `.env`, uploads, database files, backups, or your existing virtual environment.
4. Start the application with `python app.py`.
5. Sign in as admin and open **Contact Settings**. Paste the YouTube video URL and save.
6. Test with a worker account that has not yet selected an education level: enter its administrator-issued activation code, close the education modal with X, and confirm the dashboard/My Tasks remain accessible. Then open My Profile and save at least one education level.

## Notes
- The YouTube URL is stored in the existing `app_settings` table under `youtube_tutorial_url`; no destructive migration is required.
- Supported URL forms include `https://www.youtube.com/...` and `https://youtu.be/...`.
- This patch does not include `.env`, database data, uploads, or virtual-environment files.
