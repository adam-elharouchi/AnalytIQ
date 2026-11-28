# AnalytIQ Security Reference

Last updated: 2026-03-22

---

## 1. Authentication

- **Mechanism:** JWT Bearer tokens, algorithm HS256 (`config.JWT_ALGORITHM`).
- **Expiry:** 168 hours (7 days) by default; overridden via `JWT_EXPIRY_HOURS` env var.
- **Secret:** `JWT_SECRET_KEY` env var (falls back to `SECRET_KEY`). `config.validate_config()`
  contains a check that `SECRET_KEY` is not the dev-default string in production, but that
  function is never called by application code (`config.py:359` — only exercised by
  `tests/unit/test_config_deep.py`) and does not run at startup. The control that does run at
  startup is `config_security_warnings()` (`core/factory.py:87`), which separately flags —
  as a non-fatal, logged warning, not a fail-fast check — the related case where
  `JWT_SECRET_KEY == SECRET_KEY` in production. It does not check for the dev-default secret
  value itself.
- **Token payload:** `user_id`, `role`, `iat`, `exp`; optionally `name` and `email`.
- **Transport:** `Authorization: Bearer <token>` header only; no cookies.

## 2. Authorization

- **`@require_auth`** (`core/auth.py`): extracts and verifies the Bearer token, sets
  `g.user_id` and `g.user_role`. Returns 401 on missing or expired tokens.
- **`@require_role(*roles)`** (`core/auth.py`): must be stacked after `@require_auth`;
  returns 403 when `g.user_role` is not in the allowed set.
- **TESTING bypass guard:** the bypass is gated on both `app.config["TESTING"] == True`
  AND `config.ENV != "production"`, so it cannot fire in a production process.
- **OPTIONS passthrough:** OPTIONS requests skip auth to support CORS preflight.

## 3. Password Policy

- **Minimum length:** 8 characters (`config.MIN_PASSWORD_LENGTH`).
- **Maximum length:** 72 characters (`config.MAX_PASSWORD_LENGTH`) — bcrypt hard limit.
- Enforced at **signup** (`POST /api/users/signup`) and **reset-password**
  (`POST /api/users/reset-password`).
- **Hashing:** bcrypt, 12 rounds (`config.BCRYPT_LOG_ROUNDS`), automatic salt.
- **Legacy hash migration:** on signin, if the stored hash is not a bcrypt hash (`$2b$`
  prefix), the legacy integer-XOR hash is verified and the password is transparently
  rehashed to bcrypt; `hash_password_legacy()` is kept only for this migration path.
  Run `python scripts/audit_legacy_hashes.py` against production to count remaining
  legacy-hash users; once the count reaches zero, `hash_password_legacy()` can be
  deleted from `core/auth.py`.
- **Reset tokens:** `secrets.token_urlsafe(32)`, stored in `password_resets` table,
  expire in 1 hour, deleted after use.

## 4. Rate Limiting

Flask-Limiter (Redis storage in production, in-memory in development).

| Endpoint                          | Limit                          |
|-----------------------------------|--------------------------------|
| `POST /api/users/signup`          | 5/hr per IP+email, 50/hr per IP |
| `POST /api/users/signin`          | 10/min per IP+email, 100/min per IP |
| `POST /api/users/forgot-password` | 3/hr per IP+email, 30/hr per IP |
| `POST /api/users/reset-password`  | 5 per hour                     |
| `POST /api/ai/chat`               | 20/min + 100/hr (per-user key) |
| `POST /api/auth/magic-link`       | 5/hr per IP+email, 50/hr per IP |
| All other endpoints (production)  | 10 000/day + 1 000/hr (default) |
| All other endpoints (development) | 50 000/day + 2 000/hr          |

Default limits overridden via `RATE_LIMIT_DAY` / `RATE_LIMIT_HOUR` env vars.

A signed-in request is counted against its **account** (from the verified
token), anything else against its IP (D-052). The production default was
200/day + 50/hr until N1, which one student's normal use exceeded (D-055).

## 5. Input Validation

- **`validate_fields(data, rules)`** (`core/auth.py`): checks presence and max-length for any field list.
- **`validate_email(email)`** (`core/auth.py`): RFC 5321 regex + 254-char cap.
- Field length limits (from `config.py`):

  | Field                   | Limit        |
  |-------------------------|--------------|
  | Email                   | 254 chars    |
  | Name                    | 100 chars    |
  | Class name              | 200 chars    |
  | Class description       | 2 000 chars  |
  | Chapter title           | 300 chars    |
  | Exercise title          | 300 chars    |
  | Exercise description    | 5 000 chars  |
  | Solution code           | 20 000 chars |
  | AI chat message         | 50 000 chars |
  | AI conversation history | 100 messages |

## 6. Security Headers

Applied by `after_request()` in `app.py` to all `/api/*` responses:

| Header                      | Value                                              |
|-----------------------------|----------------------------------------------------|
| `X-Content-Type-Options`    | `nosniff`                                          |
| `X-Frame-Options`           | `DENY`                                             |
| `Referrer-Policy`           | `strict-origin-when-cross-origin`                  |
| `Strict-Transport-Security` | `max-age=31536000; includeSubDomains` (non-debug)  |
| `Cache-Control`             | `no-store, no-cache, must-revalidate, max-age=0`   |

**Content-Security-Policy** is currently in **report-only mode** on all responses.
Directive: `default-src 'self'; script-src 'self' 'unsafe-inline' cdn.jsdelivr.net cdnjs.cloudflare.com unpkg.com; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'`

## 7. File Upload Security

- **`MAX_CONTENT_LENGTH`:** 500 MB (Flask hard reject before handler runs).
- **PDF-specific limit:** 50 MB (`config.MAX_PDF_SIZE_MB`).
- **Allowed extensions:** `pdf, csv, xlsx, xls, json, txt, ipynb, docx` (`config.ALLOWED_EXTENSIONS`).
- **PDF header check:** first 1 024 bytes must contain `%PDF` magic bytes.
- **Suspicious pattern scan:** first 10 KB scanned for `/JavaScript`, `/JS`, `/Launch`, `/EmbeddedFile`.

## 8. CSRF

- `WTF_CSRF_ENABLED` defaults to `True` (`FEATURE_CSRF` env var; set to `False` to disable).
- All API routes carry `@csrf_exempt` — CSRF protection is enforced only on form-based routes.
- **Rationale:** stateless JWT Bearer auth — `Authorization` header is not sent by cross-origin forms, so API routes are safe without CSRF tokens. The default-on posture protects any future form-based flows.

## 9. FERPA Audit Log

- Module: `core/audit.py`; table: `audit_log` (auto-created on first use).
- Schema: `id, user_id, action, resource_type, resource_id, ip_address, details (JSONB), created_at`.
- Indexed on `user_id` and `created_at DESC`.
- Audit row and business operation share the same transaction (atomic).
- `audit()` never raises; failures logged as warnings.

**13 audited action codes:** `CREATE_USER`, `RESET_PASSWORD`, `UPDATE_PROFILE`, `UPDATE_PASSWORD`,
`DELETE_USER`, `CREATE_CLASS`, `DELETE_CLASS`, `ENROLL_CLASS`, `CREATE_CHAPTER`, `DELETE_CHAPTER`,
`CREATE_EXERCISE`, `DELETE_EXERCISE`, `EXERCISE_SUBMISSION`

## 10. CI Security Scan

- **Tool:** Bandit (`bandit -r . -f json`), separate `security-scan` job on every push/PR.
- Report uploaded as GitHub Actions artifact `security-report/bandit-report.json`.
- Currently `continue-on-error: true` — failures do not block merge.

## 11. Known Limitations / TODO

- CSP is report-only; switch to enforcement after reviewing violations.
- Bandit `continue-on-error: true` should be removed so failures block CI.
- Delete `hash_password_legacy()` once `scripts/audit_legacy_hashes.py` exits 0 (zero non-bcrypt rows).
- `CORS_ORIGINS` defaults to `*`; set to `https://www.myanalytiq.org` in production.
