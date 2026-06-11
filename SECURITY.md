# Security Policy

## Reporting

Open a GitHub issue for non-sensitive security problems. For anything that includes secrets, credentials, or exploitable details, avoid posting the value publicly.

## Secret Handling

This repository should not contain:

- API keys or bearer tokens
- OAuth client secrets
- Service-account private keys
- Browser cookies or session storage
- Personal email inbox content
- Local logs or memory databases

If a secret is committed accidentally, rotate it immediately and remove it from history before reusing the repository.

