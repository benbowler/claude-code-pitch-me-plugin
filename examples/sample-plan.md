---
title: Add user authentication to the dashboard
type: feat
date: 2026-05-22
---

# feat: User authentication for the dashboard

## Overview

The dashboard currently has no auth — anyone with the URL gets in. This
plan adds email-magic-link authentication using the existing SMTP setup,
with sessions stored in the existing Redis cache.

## Problem Statement

Three customers have asked for it in the last month. One has compliance
requirements that block them from deploying us until we ship it. The
dashboard exposes financial summary data, which makes the lack of auth
an active risk, not just a feature gap.

## Proposed Solution

Email magic-link flow:

1. User enters email on `/sign-in`.
2. Backend generates a single-use, 15-minute-expiry token, signs it,
   stores `(token_hash, email, expires_at)` in Redis.
3. Backend sends an email containing the link `https://app.example.com/sign-in/<token>`.
4. User clicks → backend verifies → creates a session → redirects to `/dashboard`.
5. Sessions live for 30 days, sliding window. Stored in Redis under
   `session:<id>` with the user's email and last-seen timestamp.

No passwords. No SSO yet (deferred to v0.2 once we have a customer who
actually needs it).

## Phases

### Phase 1 — Token generation + Redis storage
- Add `lib/auth/token.py` with `generate_token()` and
  `verify_token(raw) → email | None`.
- Add Redis keys with 15-minute TTL.
- Unit tests for token generation and verification, including expiry.

### Phase 2 — Email delivery + sign-in route
- Add `/sign-in` POST handler that triggers the email.
- Add the email template (`templates/auth/magic_link.html`).
- Rate-limit per email (5/hour) to prevent SMTP abuse.

### Phase 3 — Session creation + middleware
- Add `/sign-in/<token>` GET handler that verifies and creates a session.
- Add a session middleware that checks every dashboard route.
- Redirect unauthenticated requests to `/sign-in`.

## Risks

- **SMTP downtime locks everyone out.** Mitigate with a 1-hour grace
  window on existing sessions during outages, and a fallback admin
  bypass (env-flag, documented in the runbook).
- **Token enumeration.** Use cryptographically random 32-byte tokens,
  store only the hash in Redis, constant-time compare.
- **Migration of existing "users".** There are no real users yet —
  everyone just has the URL. We'll announce a 7-day grace period before
  enforcing auth.

## Open Questions

- Do we need 2FA in v1? **Decision deferred** to after customer feedback
  on the magic-link flow.
- Should the session middleware check on every request, or cache the
  result for N seconds? Start with every-request; benchmark and revisit.

## Success Criteria

- All dashboard routes require a valid session.
- A user can sign in via email in ≤ 60 seconds, no password.
- Sessions persist across page reloads and respect the 30-day window.
- Failed sign-in attempts are rate-limited and logged.
