# User management (optional)

Read only when the project needs accounts or login.

## Scope

- Accounts are optional. Tools, libraries and single-user utilities don't get them.
- *Owner's choice:* SSO, cookie sessions, shared workspaces and a super-admin tier are **not** default. If a project may need one (for example company SSO on an on-prem deployment), ask before adding it.
  *Why:* each is a separate design with its own risks; the default stays small.

## Accounts and bootstrap

- Two roles: `admin` and `user`.
- Store salted **Argon2id** password hashes through a maintained library (`pwdlib[argon2]` by default). Run the hashing off the async request path and bound how many hashes run at once, so login cannot exhaust the server. Validate inputs; return user representations that exclude hashes and secrets.
  *Why:* Argon2id is deliberately slow and memory-hard, so stolen hashes are expensive to crack; slow hashing on the event loop would freeze every other request.
- Generate the initial admin password into private config when absent (see [configuration.md](configuration.md)). Create the first admin once ("seed once"), serialized against concurrent bootstrap.
  Restarting or changing bootstrap settings must never reset a password, reactivate a disabled user or grant a role to an existing account; those need explicit admin actions.
  *Why:* a routine restart must not be a way back into a disabled account.
- Preserve the **last active administrator** and guard against accidental self-lockout. Do the check and the change in one transaction with a row lock, so two concurrent admin changes cannot both pass a count check.
- Provide login and current-user endpoints plus only the account operations the product needs (password change/reset, disabling, expiry). Do not invent unrelated features. Admin checks live on the backend.

## JWT bearer tokens

- Use PyJWT (a maintained library). Require `exp`, `iss`, `sub` and `aud`, configure the expected issuer and audience, and test missing claims and wrong audience. Serve production over HTTPS. Generate a strong private signing secret, or use the deployment's configured keys.
- Fix the allowed algorithms **on the server** (*Why:* a token must never be able to pick its own, weaker, algorithm). Validate signature, issuer, subject and expiry; add issued-at and a token ID when the invalidation design needs them. Keep lifetimes bounded and configurable.
- Clients send `Authorization: Bearer <token>`. Browser storage is a documented choice; bearer tokens do not require `localStorage`. Keep tokens out of URLs, logs and error messages. If refresh tokens or cookies are added, define expiry, revocation, rotation and CSRF protection.
- Re-check account status and current permissions on every authenticated request, so disabling a user or changing a role takes effect immediately.
- Be honest about logout and password reset: clearing a browser token is not server-side revocation. Use a per-user token version or a revocation list when immediate invalidation is required.
- Add bounded login throttling (shared across workers when there is more than one) and generic failed-login responses (no hint whether the username exists). *Why:* throttling stops password guessing; generic messages stop account discovery.
- Protect application endpoints, downloads and streams consistently. Liveness and login may stay public.

## Ownership

- Scope ordinary records to their owner, enforced in backend queries or services. Admin access follows the product's actual needs; a role does not automatically mean access to everyone's data.
  *Why:* the most common bug in AI-written apps is that login works but any logged-in user can read another's data by changing an ID. Authentication alone does not enforce ownership.

## Verification

Test: anonymous requests rejected, wrong password, expired and malformed JWTs, disabled users, admin-only operations, cross-user access denied, bootstrap rerun leaves existing accounts unchanged, last-admin protection, and any logout or reset invalidation the app promises.
