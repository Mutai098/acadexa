# Acadexa Telegram automation + administrator-issued activation codes

## Agreed activation policy

1. The worker verifies their email address in Acadexa.
2. The worker joins the official public channel (`@AcadexaKe`).
3. The worker generates a one-time Telegram connection link from their logged-in Acadexa activation page.
4. The worker opens `@AcadexaVerifyBot` through that link and presses **Start**.
5. Acadexa automatically links the Telegram user ID to the worker account and checks actual channel membership using Telegram's `getChatMember` API.
6. Telegram `chat_member` webhook updates automatically keep the membership status current when a linked worker joins or leaves.
7. When email and Telegram checks are complete, the worker appears as eligible in the administrator activation queue.
8. **Only an authenticated administrator can click “Issue final activation code”.** That action generates the code and emails it. The Telegram webhook never generates or emails an activation code.

The final activation code expires 24 hours after successful email delivery. Failed email delivery leaves the administrator-generated code saved and available for an administrator to retry.

## Install

- Apply the patch files to the existing Acadexa project, preserving the existing `.env`, database, uploads, backups and user data.
- Do not run reset scripts or create a new database.
- Ensure the bot is an administrator of `@AcadexaKe`.
- Ensure `.env` contains the existing bot token, bot username, channel ID, webhook secret and the current public HTTPS `ACADEXA_PUBLIC_URL`.
- Keep the Flask app running and the HTTPS tunnel/domain online.
- From the activated project virtual environment, run:

  ```powershell
  python configure_telegram_webhook.py
  ```

This registers both `message` and `chat_member` updates. Re-run it whenever the public HTTPS URL changes. The bot must remain a channel administrator to receive membership updates and query channel membership.

## Verification

- Use a worker account to verify email, join the channel, and generate a Telegram connection link.
- Open the generated link with the Telegram account that joined the channel and press **Start**.
- The bot should confirm that the account is linked and membership is verified, and explain that an administrator must issue the final code.
- In Acadexa Admin > Telegram activation codes, the worker should show as eligible and have an **Issue final activation code** action.
- The code is emailed only after an administrator clicks that action.
- If the linked worker leaves the channel, the next `chat_member` event changes the membership status to unconfirmed.

## Security and data

Connection tokens are single-use and expire after 15 minutes. Telegram user IDs are unique across worker accounts. Manual administrator confirmation of Telegram membership remains disabled. This update does not require a database reset or change existing user/task records.
