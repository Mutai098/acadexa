Acadexa administrator withdrawal queue

- Verified withdrawal requests appear in the administrator's pending withdrawal queue only after the worker enters the one-time email code.
- The administrator may mark a request paid only after sending the manual payout.
- The application guards against duplicate processing and keeps paid and pending requests separate.
- Preserve the current .env and database when installing an update over an existing environment. This release excludes .env and does not include a database snapshot.
