"""
AnalytIQ Configuration
Centralized configuration management for the application
"""

import os
from datetime import timedelta

# ============================================================================
# ENVIRONMENT
# ============================================================================

ENV = os.getenv("FLASK_ENV", "development")
DEBUG = ENV == "development"
TESTING = ENV == "testing"

# ============================================================================
# FLASK APPLICATION
# ============================================================================

SEND_FILE_MAX_AGE_DEFAULT = 0
MAX_CONTENT_LENGTH = 500 * 1024 * 1024  # 500MB max file size
UPLOAD_FOLDER = "Course Content"

# ============================================================================
# DATABASE
# ============================================================================

# Connection Pool Configuration
DB_POOL_MIN_CONNECTIONS = int(os.getenv("DB_POOL_MIN", 1))
DB_POOL_MAX_CONNECTIONS = int(os.getenv("DB_POOL_MAX", 5))

# Connection Timeouts
DB_CONNECTION_TIMEOUT = int(os.getenv("DB_CONNECTION_TIMEOUT", 10))  # seconds
DB_STATEMENT_TIMEOUT = int(os.getenv("DB_STATEMENT_TIMEOUT", 30))  # seconds

# ============================================================================
# FILE UPLOAD
# ============================================================================

# File Size Limits
MAX_PDF_SIZE_MB = int(os.getenv("MAX_PDF_SIZE_MB", 50))
MAX_PDF_SIZE_BYTES = MAX_PDF_SIZE_MB * 1024 * 1024

# Allowed Extensions
ALLOWED_EXTENSIONS = {"pdf", "csv", "xlsx", "xls", "json", "txt", "ipynb", "docx"}

# PDF chunked extraction (see reports/product-engineer/PDF_TRUNCATION_FIX_PLAN.md).
# PDF_CHUNK_SIZE is unchanged from the pre-fix single-slice truncation limit, so a
# chapter that fits in one chunk gets byte-identical prompt behavior to before this
# fix. PDF_CHUNK_OVERLAP keeps content that straddles a chunk boundary from being
# lost from both chunks. PDF_MAX_CHUNKS caps total chunks per chapter to protect API
# cost and the demo's 60-second budget; content beyond the cap triggers the visible
# content_warning instead of being silently dropped. All three are env-overridable,
# following the MAX_PDF_SIZE_MB pattern above, so they can be tuned without a
# code change. Gated behind FEATURE_PDF_CHUNKING (see FEATURE FLAGS below).
PDF_CHUNK_SIZE = int(os.getenv("PDF_CHUNK_SIZE", 10_000))
PDF_CHUNK_OVERLAP = int(os.getenv("PDF_CHUNK_OVERLAP", 500))
PDF_MAX_CHUNKS = int(os.getenv("PDF_MAX_CHUNKS", 6))

# PDF Validation
PDF_HEADER_CHECK_BYTES = 1024
PDF_CONTENT_SAMPLE_BYTES = 10240  # 10KB for malicious content detection

# Suspicious PDF Patterns
SUSPICIOUS_PDF_PATTERNS = [
    b"/JavaScript",  # Embedded JavaScript
    b"/JS",  # JavaScript shorthand
    b"/Launch",  # Launch external programs
    b"/EmbeddedFile",  # Embedded executables
]

# ============================================================================
# RATE LIMITING
# ============================================================================

# Default Rate Limits — every route without its own limit (much higher in
# development so localhost doesn't hit 429).
#
# 1,000/hour and 10,000/day per account, or per IP for a request with no
# token (D-055). Was 50/hour and 200/day, which one student using the app
# normally exceeds: solve polls every 1.5 s for up to 80 polls, the scan
# screen every 2 s, and each reviewed card is a request. Page loads carry no
# token, so a classroom on one network shares the per-IP count; 1,000 covers
# fifteen students opening the app thirty times each. The routes that spend
# money keep their own, much tighter limits, so this number guards the
# server, not the AI budget. tests/unit/test_default_rate_limit.py.
_default_day = 10000
_default_hour = 1000
if ENV == "development" or DEBUG:
    _default_day = 50000
    _default_hour = 2000
RATE_LIMIT_DEFAULT_PER_DAY = int(os.getenv("RATE_LIMIT_DAY", _default_day))
RATE_LIMIT_DEFAULT_PER_HOUR = int(os.getenv("RATE_LIMIT_HOUR", _default_hour))

# Endpoint-Specific Limits
RATE_LIMIT_SIGNUP_PER_HOUR = int(os.getenv("RATE_LIMIT_SIGNUP", 5))
RATE_LIMIT_SIGNIN_PER_MINUTE = int(os.getenv("RATE_LIMIT_SIGNIN", 10))
RATE_LIMIT_FORGOT_PASSWORD_PER_HOUR = int(os.getenv("RATE_LIMIT_FORGOT_PW", 3))
RATE_LIMIT_RESET_PASSWORD_PER_HOUR = int(os.getenv("RATE_LIMIT_RESET_PW", 5))

# ============================================================================
# PLATFORM OWNER
# ============================================================================

# The platform owner has unrestricted superadmin access (can delete/impersonate
# any account including other superadmins). Override via env var if needed.
#
# .com, not .org (D-047). This default used to be aelharouchi@myanalytiq.org.
# That registration is being allowed to lapse, and a default naming a domain
# nobody owns is the strongest form of the hole D-047 closes: whoever bought
# myanalytiq.org could create that exact mailbox and inherit unrestricted
# access to every account on the platform.
PLATFORM_OWNER_EMAIL = os.getenv("PLATFORM_OWNER_EMAIL", "aelharouchi@myanalytiq.com")

# ============================================================================
# SECURITY
# ============================================================================

# Password Hashing
BCRYPT_LOG_ROUNDS = int(os.getenv("BCRYPT_ROUNDS", 12))

# Session
SECRET_KEY = os.getenv("SECRET_KEY", "dev-secret-key-change-in-production")
SESSION_COOKIE_SECURE = ENV == "production"
SESSION_COOKIE_HTTPONLY = True
# "None" required for LTI 1.3: the tool runs inside an LMS iframe (cross-origin),
# so SameSite=Lax/Strict blocks the session cookie entirely.
# SameSite=None is safe here because SESSION_COOKIE_SECURE=True in production.
SESSION_COOKIE_SAMESITE = "None" if ENV == "production" else "Lax"

# JWT Authentication
JWT_SECRET_KEY = os.getenv("JWT_SECRET_KEY", SECRET_KEY)
JWT_ACCESS_TOKEN_EXPIRES_HOURS = int(os.getenv("JWT_EXPIRY_HOURS", 168))  # legacy (unused default)
# Short-lived access token + long-lived refresh token (see /api/users/refresh).
# Conservative default (24h) for a safe rollout; lower to 1 once the refresh
# flow is verified in staging. Fully env-tunable — no code change/deploy needed.
JWT_ACCESS_TTL_HOURS = int(os.getenv("JWT_ACCESS_TTL_HOURS", 24))
JWT_REFRESH_TTL_DAYS = int(os.getenv("JWT_REFRESH_TTL_DAYS", 30))
JWT_ALGORITHM = "HS256"

# ============================================================================
# LTI 1.3
# ============================================================================
# RSA key pair (PEM format). Generate with: python3 scripts/generate_lti_keys.py
LTI_PRIVATE_KEY = os.getenv("LTI_PRIVATE_KEY", "")
LTI_PUBLIC_KEY = os.getenv("LTI_PUBLIC_KEY", "")
LTI_KEY_ID = os.getenv("LTI_KEY_ID", "analytiq-lti-key-1")
# Canonical base URL of this tool — used in deep linking and JWKS references
LTI_TOOL_URL = os.getenv("LTI_TOOL_URL", "https://myanalytiq.com")
# Lifetime of LTI launch sessions stored in DB (seconds)
LTI_SESSION_TTL = int(os.getenv("LTI_SESSION_TTL", 3600))

# CORS — in production an explicit allowlist must be provided via the
# CORS_ORIGINS env var; if it is missing the list is empty so no cross-origin
# request is permitted (same-origin only). Non-production envs keep the "*"
# convenience default. This prevents an accidentally wide-open prod deployment.
_cors_default = "" if ENV == "production" else "*"
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", _cors_default).split(",") if o.strip()]
CORS_MAX_AGE = int(os.getenv("CORS_MAX_AGE", 3600))

# Shared secret injected by Cloudflare (Transform Rule → X-Origin-Verify header).
# When set, requests missing the matching header are refused (except /api/health),
# so the origin only serves traffic that came through Cloudflare — which makes
# CF-Connecting-IP trustworthy. Unset → enforcement disabled.
ORIGIN_VERIFY_SECRET = os.getenv("ORIGIN_VERIFY_SECRET")

# ============================================================================
# API CONFIGURATION
# ============================================================================

# Gemini API
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-flash-latest")
GEMINI_TIMEOUT = int(os.getenv("GEMINI_TIMEOUT", 60))  # seconds

# ---------------------------------------------------------------------------
# AnalytIQ Mobile — student extraction (Phase 2)
# ---------------------------------------------------------------------------

# Vision model for reading a page. Falls back to GEMINI_STUDENT_FALLBACK_MODEL
# when the primary fails: with one provider configured (docs/DECISIONS.md
# D-006) a second model is the real fallback, and it is the failure that
# actually happened at the Luxor demo.
GEMINI_STUDENT_MODEL = os.getenv("GEMINI_STUDENT_MODEL", "gemini-flash-latest")
GEMINI_STUDENT_FALLBACK_MODEL = os.getenv("GEMINI_STUDENT_FALLBACK_MODEL", "gemini-2.5-flash")

# Attempts per model before moving on, and the base for exponential backoff.
STUDENT_AI_MAX_ATTEMPTS = int(os.getenv("STUDENT_AI_MAX_ATTEMPTS", 2))
STUDENT_AI_BACKOFF_SECONDS = float(os.getenv("STUDENT_AI_BACKOFF_SECONDS", 1.0))

# Pages below this confidence are flagged for the student to check (spec §8.1).
STUDENT_CONFIDENCE_THRESHOLD = float(os.getenv("STUDENT_CONFIDENCE_THRESHOLD", 0.7))

# Cost control (spec §5.6, docs/DECISIONS.md D-007). The daily limit is a
# conservative default until Phase 2 has measured a real cost per page; the
# monthly cap is the backstop that keeps a runaway from running up the bill.
STUDENT_DAILY_PAGE_LIMIT = int(os.getenv("STUDENT_DAILY_PAGE_LIMIT", 30))
STUDENT_MONTHLY_PAGE_CAP = int(os.getenv("STUDENT_MONTHLY_PAGE_CAP", 5000))

# Solve mode (spec §8.5, Phase 4b). SymPy can take arbitrarily long on a
# pathological integral, so every solution's expressions are evaluated in a
# child process under this wall-clock budget, shared across all its steps.
# Raising it does not make more problems solvable; it makes a stuck one hold a
# worker slot for longer. 20s is comfortably above a normal solve (<1s).
STUDENT_SOLVE_TIMEOUT_SECONDS = float(os.getenv("STUDENT_SOLVE_TIMEOUT_SECONDS", 20.0))

# Short-answer marking (spec §8.6, Phase 4c). Its own cap rather than a share
# of the page allowance: marking costs one AI call per answer, and a student
# who marks ten answers should still be able to scan their lecture (D-034).
STUDENT_DAILY_GRADING_LIMIT = int(os.getenv("STUDENT_DAILY_GRADING_LIMIT", 40))

# "Ask about this card": one AI call per question, while the student waits.
# Its own cap for the same reason as marking (D-034, D-058).
STUDENT_DAILY_QUESTION_LIMIT = int(os.getenv("STUDENT_DAILY_QUESTION_LIMIT", 30))

# Token prices, per million tokens, for the cost figures in
# services/student/analytics.py. Configuration rather than constants because
# model prices change without warning and a stale constant would quietly make
# every cost number wrong — including the one D-007 wants the daily page
# limit set from. Unset means the dashboard reports "no price configured"
# rather than inventing a figure.
GEMINI_PRICE_PER_MTOK_IN = float(os.getenv("GEMINI_PRICE_PER_MTOK_IN", 0) or 0)
GEMINI_PRICE_PER_MTOK_OUT = float(os.getenv("GEMINI_PRICE_PER_MTOK_OUT", 0) or 0)

# Magic-link sign-in (spec §6, D-003). A link is single-use and short-lived:
# it arrives in an inbox, which is a less private place than a password field,
# so the window in which a forwarded or logged URL is worth anything is small.
MAGIC_LINK_EXPIRY_MINUTES = int(os.getenv("MAGIC_LINK_EXPIRY_MINUTES", 15))

# How recent a sign-in counts as proof of identity for deleting the account,
# in place of re-typing the password (D-049). A magic-link user may never have
# used their password; a fresh link is as strong a proof as the password is.
ACCOUNT_DELETE_REAUTH_MINUTES = int(os.getenv("ACCOUNT_DELETE_REAUTH_MINUTES", 10))

# Test/staging switch: makes the primary model fail so the fallback path can be
# exercised against the real API, not only against mocks. Never set in
# production — config.validate() rejects it there.
STUDENT_AI_FORCE_PRIMARY_FAILURE = (
    os.getenv("STUDENT_AI_FORCE_PRIMARY_FAILURE", "False").lower() == "true"
)

# ============================================================================
# EMAIL CONFIGURATION
# ============================================================================

# SMTP settings. Nothing sends over SMTP -- core/email.py uses Resend -- so
# these are inert, kept only because removing a public config name is a
# breaking change for anyone who set one. MAIL_DEFAULT_SENDER is the live one:
# it is the From address Resend puts on every message, and it must be on a
# domain verified in Resend or delivery fails.
MAIL_SERVER = os.getenv("MAIL_SERVER", "smtp.gmail.com")
MAIL_PORT = int(os.getenv("MAIL_PORT", 587))
MAIL_USE_TLS = os.getenv("MAIL_USE_TLS", "True").lower() == "true"
MAIL_USERNAME = os.getenv("MAIL_USERNAME")
MAIL_PASSWORD = os.getenv("MAIL_PASSWORD")
MAIL_DEFAULT_SENDER = os.getenv("MAIL_DEFAULT_SENDER", "adamelharouchi@myanalytiq.org")
RESEND_API_KEY = os.getenv("RESEND_API_KEY")

# Shown on /support and in the privacy policy (D-071). It has to be a mailbox
# somebody reads. Empty means neither page shows an address and the contact
# form is the only way in, which is better than printing one that bounces.
SUPPORT_EMAIL = os.getenv("SUPPORT_EMAIL", "").strip()

# ============================================================================
# LOGGING
# ============================================================================

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO" if ENV == "production" else "DEBUG")
LOG_FORMAT = os.getenv("LOG_FORMAT", "json")  # 'json' or 'text'

# ============================================================================
# PAGINATION
# ============================================================================

DEFAULT_PAGE_SIZE = int(os.getenv("DEFAULT_PAGE_SIZE", 20))
MAX_PAGE_SIZE = int(os.getenv("MAX_PAGE_SIZE", 100))

# ============================================================================
# HEALTH CHECK
# ============================================================================

HEALTH_CHECK_TIMEOUT = int(os.getenv("HEALTH_CHECK_TIMEOUT", 5))  # seconds

# ============================================================================
# PASSWORD RESET
# ============================================================================

PASSWORD_RESET_TOKEN_EXPIRY_HOURS = int(os.getenv("PW_RESET_EXPIRY_HOURS", 24))
PASSWORD_RESET_TOKEN_EXPIRY = timedelta(hours=PASSWORD_RESET_TOKEN_EXPIRY_HOURS)

# ============================================================================
# FEATURE FLAGS
# ============================================================================

FEATURE_AI_EXERCISES = os.getenv("FEATURE_AI_EXERCISES", "True").lower() == "true"
FEATURE_EMAIL_NOTIFICATIONS = os.getenv("FEATURE_EMAIL", "False").lower() == "true"
FEATURE_ANALYTICS = os.getenv("FEATURE_ANALYTICS", "True").lower() == "true"
FEATURE_CSRF_PROTECTION = os.getenv("FEATURE_CSRF", "True").lower() == "true"
# Default ON since Phase 2: student extraction cannot run synchronously —
# a 20-page scan outlives any request timeout (spec §5.5). The professor
# product is frozen, so flipping this globally has no live blast radius.
FEATURE_ASYNC_TASKS = os.getenv("FEATURE_ASYNC_TASKS", "True").lower() == "true"
# Chunked PDF extraction (services/exercise_generator.py). DEFAULTS TO OFF —
# merging the code that reads this flag must not change production behavior;
# a dense chapter keeps silently truncating at PDF_CHUNK_SIZE until Adam
# explicitly flips this to True in a specific, approved deploy. See
# reports/product-engineer/PDF_TRUNCATION_FIX_PLAN.md and the regression test
# tests/unit/test_pdf_truncation_regression.py.
FEATURE_PDF_CHUNKING = os.getenv("FEATURE_PDF_CHUNKING", "False").lower() == "true"


# ============================================================================
# CSRF PROTECTION
# ============================================================================

# CSRF Configuration
WTF_CSRF_ENABLED = FEATURE_CSRF_PROTECTION
WTF_CSRF_TIME_LIMIT = int(os.getenv("CSRF_TIME_LIMIT", 3600))  # 1 hour default
WTF_CSRF_SSL_STRICT = ENV == "production"
WTF_CSRF_CHECK_DEFAULT = FEATURE_CSRF_PROTECTION


# ============================================================================
# SUPABASE STORAGE
# ============================================================================

# Supabase Configuration
SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
SUPABASE_BUCKET = os.getenv("SUPABASE_BUCKET", "pdfs")


# ============================================================================
# SSO (Single Sign-On)
# ============================================================================

FEATURE_SSO = os.getenv("FEATURE_SSO", "False").lower() == "true"

# When True, the nonce-based script-src moves from Report-Only into the ENFORCED
# CSP (see core/factory.py). Safe only because CSP Phase 2 removed every inline
# handler / javascript: URI and nonced every inline <script>. Kept a runtime env
# flag (default False) so enforcement can be turned on — and instantly reverted —
# from the Render env without a redeploy.
CSP_ENFORCE = os.getenv("CSP_ENFORCE", "False").lower() == "true"

# When True (default), the app applies pending DB migrations on startup — the
# historical behaviour, safe because it runs under a Postgres advisory lock.
# Set to False once migrations run in a dedicated deploy step (H-8): run
# `python db_migrate.py` as the release/preDeployCommand (see render.yaml) and the
# app no longer migrates on every worker boot.
RUN_MIGRATIONS_ON_BOOT = os.getenv("RUN_MIGRATIONS_ON_BOOT", "True").lower() == "true"
# Dedicated key for encrypting stored SSO client secrets (Fernet). Falls back to
# SECRET_KEY when unset. Set a distinct value so rotating SECRET_KEY/JWT does not
# invalidate stored SSO secrets. Changing it requires re-entering client secrets.
SSO_ENCRYPTION_KEY = os.getenv("SSO_ENCRYPTION_KEY")
# Seconds an OAuth2 state token remains valid in Redis
SSO_STATE_TTL = int(os.getenv("SSO_STATE_TTL", 600))  # 10 minutes
# Base URL used to build SSO callback URIs and post-login redirects
FRONTEND_URL = os.getenv("FRONTEND_URL", "https://myanalytiq.com")

# ---------------------------------------------------------------------------
# Two domains, one deployment
# ---------------------------------------------------------------------------
# myanalytiq.org is the institutional front door — a static page for
# universities and for anyone evaluating AnalytIQ. myanalytiq.com is the
# product. One Render service serves both; core/factory.py routes on the Host
# header, so there is no second deployment and no second bill.
#
# Everything except the marketing page itself redirects .org -> .com. That is
# not tidiness: the JWT lives in localStorage, which is per-origin, so a
# student who ended up signed in on .org would be signed out the moment any
# link sent them to .com. Keeping exactly one origin for the app avoids a
# class of "it logged me out for no reason" bug entirely.
#
# Set MARKETING_HOST empty to turn the whole thing off.
MARKETING_HOST = os.getenv("MARKETING_HOST", "myanalytiq.org")
APP_HOST = os.getenv("APP_HOST", "myanalytiq.com")
SSO_REDIRECT_BASE_URL = FRONTEND_URL

# ---------------------------------------------------------------------------
# Native app (N1, docs/NATIVE_APP_PLAN.md)
# ---------------------------------------------------------------------------
# A shipped app cannot be force-updated, so the server has to be able to say
# "this build is too old" (D-051). A native client sends its version in
# X-AnalytIQ-App-Version; below APP_MIN_VERSION it gets a 426 telling it to
# update. Empty means no minimum. Browsers never send the header, so the web
# app is unaffected.
APP_MIN_VERSION = os.getenv("APP_MIN_VERSION", "").strip()
APP_STORE_URL_IOS = os.getenv("APP_STORE_URL_IOS", "").strip()
APP_STORE_URL_ANDROID = os.getenv("APP_STORE_URL_ANDROID", "").strip()

# Universal links / App Links (D-053): what lets a magic link in an email
# open the app instead of Safari. All empty until the developer accounts and
# the bundle ID exist; the /.well-known files 404 until then rather than
# publishing an association to an app that does not exist.
APPLE_TEAM_ID = os.getenv("APPLE_TEAM_ID", "").strip()
IOS_BUNDLE_ID = os.getenv("IOS_BUNDLE_ID", "").strip()
ANDROID_PACKAGE_NAME = os.getenv("ANDROID_PACKAGE_NAME", "").strip()
ANDROID_SHA256_CERT_FINGERPRINTS = [
    f.strip() for f in os.getenv("ANDROID_SHA256_CERT_FINGERPRINTS", "").split(",") if f.strip()
]

# ============================================================================
# REDIS CACHING
# ============================================================================

# Redis Configuration
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CACHE_DEFAULT_TTL = int(os.getenv("CACHE_TTL", 300))  # 5 minutes default
# How long the worker waits before trying again once the Redis plan's requests
# are used up (D-075).
REDIS_QUOTA_RETRY_SECONDS = int(os.getenv("REDIS_QUOTA_RETRY_SECONDS", 900))
FEATURE_CACHING = os.getenv("FEATURE_CACHING", "False").lower() == "true"


# ============================================================================
# CODE EXECUTION SANDBOX
# ============================================================================
# Student-submitted code (playground "Run" + deterministic grading) executes in
# services/code_runner.py. C-1 stripped secrets from the child env and pinned a
# neutral cwd, but that child still runs on the HOST: the Python import blocklist
# and read-only-open() shims are in-process defences (bypassable via os.system,
# os.open, ctypes, etc.), and the live "Run" path keeps network open so
# pd.read_csv(url) works — which also exposes internal network / cloud metadata.
#
# SANDBOX_USE_CONTAINER moves that execution into a locked-down, ephemeral
# container (see services/container_runner.py + docker/sandbox.Dockerfile):
# --network none, --read-only rootfs, tmpfs scratch, cgroup memory/cpu/pid caps,
# all caps dropped, no-new-privileges, non-root uid. Kernel-enforced isolation
# instead of in-process shims.
#
# Default False → the current host runner stays in effect until an operator has
# validated the container path on a Docker-capable host (Render's standard web/
# worker dynos cannot run Docker — see docs/SANDBOX_CONTAINER.md). If the flag is
# on but Docker is unavailable, execution FAILS CLOSED (returns an error) rather
# than silently falling back to the host runner, so enabling it can never give a
# false sense of isolation.
SANDBOX_USE_CONTAINER = os.getenv("SANDBOX_USE_CONTAINER", "False").lower() == "true"

# Sandbox image tag (must be built + present on the execution host, or pullable).
SANDBOX_CONTAINER_IMAGE = os.getenv("SANDBOX_CONTAINER_IMAGE", "analytiq-sandbox:latest")

# Path to the `docker` (or compatible, e.g. `podman`) CLI.
SANDBOX_CONTAINER_CLI = os.getenv("SANDBOX_CONTAINER_CLI", "docker")

# Optional OCI runtime override, e.g. "runsc" for gVisor kernel isolation. Empty
# = the daemon default (runc). gVisor is strongly recommended for real untrusted
# multi-tenant workloads.
SANDBOX_CONTAINER_RUNTIME = os.getenv("SANDBOX_CONTAINER_RUNTIME", "")

# Docker network mode per execution kind. Grading is deterministic and needs no
# network, so it defaults to "none" (hard SSRF/exfil block). The live "Run"
# playground defaults to "none" too — flip SANDBOX_CONTAINER_NETWORK_RUN to a
# purpose-built egress-filtered network (one that blocks RFC1918 + 169.254.169.254
# but allows public HTTPS) if you need pd.read_csv(url) back. Do NOT use "bridge"
# in production: it grants unrestricted egress to the internal network.
SANDBOX_CONTAINER_NETWORK_TEST = os.getenv("SANDBOX_CONTAINER_NETWORK_TEST", "none")
SANDBOX_CONTAINER_NETWORK_RUN = os.getenv("SANDBOX_CONTAINER_NETWORK_RUN", "none")

# Resource caps (cgroups). Memory mirrors the in-process RLIMIT_AS ceilings.
SANDBOX_CONTAINER_MEMORY = os.getenv("SANDBOX_CONTAINER_MEMORY", "512m")
SANDBOX_CONTAINER_CPUS = os.getenv("SANDBOX_CONTAINER_CPUS", "1.0")
SANDBOX_CONTAINER_PIDS = int(os.getenv("SANDBOX_CONTAINER_PIDS", 64))
# Writable tmpfs mounted at /sandbox/scratch (bytes as a docker size string).
SANDBOX_CONTAINER_TMPFS_SIZE = os.getenv("SANDBOX_CONTAINER_TMPFS_SIZE", "64m")
# Seconds added to the per-run timeout to allow for container spin-up before the
# host-side subprocess.run() kill-switch fires.
SANDBOX_CONTAINER_STARTUP_GRACE = int(os.getenv("SANDBOX_CONTAINER_STARTUP_GRACE", 10))


# ============================================================================
# INPUT FIELD LIMITS
# ============================================================================

# User fields
MAX_EMAIL_LENGTH = 254  # RFC 5321
MAX_NAME_LENGTH = 100
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 72  # bcrypt hard limit

# Class / chapter fields
MAX_CLASS_NAME_LENGTH = 200
MAX_CLASS_DESCRIPTION_LENGTH = 2000
MAX_CHAPTER_TITLE_LENGTH = 300

# Exercise fields
MAX_EXERCISE_TITLE_LENGTH = 300
MAX_EXERCISE_DESCRIPTION_LENGTH = 5000
MAX_SOLUTION_CODE_LENGTH = 20000

# AI chat
MAX_AI_MESSAGE_LENGTH = 50_000  # ~50KB per message
MAX_AI_CONVERSATION_MESSAGES = 100

# Generic text
MAX_GENERIC_TEXT_LENGTH = 10_000

# Portfolio
PORTFOLIO_ENABLED = True
PORTFOLIO_MAX_ITEMS = 100
PORTFOLIO_MAX_CODE_LENGTH = 50_000
PORTFOLIO_EXECUTION_TIMEOUT = 30  # seconds
PORTFOLIO_AUTOSAVE_INTERVAL = 30_000  # milliseconds (frontend)

# GitHub OAuth (for portfolio GitHub sync)
GITHUB_CLIENT_ID = os.getenv("GITHUB_CLIENT_ID")
GITHUB_CLIENT_SECRET = os.getenv("GITHUB_CLIENT_SECRET")
GITHUB_REDIRECT_URI = os.getenv("GITHUB_REDIRECT_URI")
GITHUB_DEFAULT_REPO_NAME = "analytiq-portfolio"


# ============================================================================
# VALIDATION
# ============================================================================


def validate_config():
    """Validate critical configuration values"""
    errors = []

    # Check database URL
    if not os.getenv("DATABASE_URL"):
        errors.append("DATABASE_URL environment variable is required")

    # Check Gemini API key if AI features enabled
    if FEATURE_AI_EXERCISES and not GEMINI_API_KEY:
        errors.append("GEMINI_API_KEY required when FEATURE_AI_EXERCISES is enabled")

    # The forced-failure switch exists so the provider fallback can be tested
    # against the real API. In production it would break every scan, so it is
    # rejected rather than merely warned about.
    if STUDENT_AI_FORCE_PRIMARY_FAILURE and os.getenv("FLASK_ENV") == "production":
        errors.append("STUDENT_AI_FORCE_PRIMARY_FAILURE must not be set in production")

    # Check email config if notifications enabled.
    #
    # This asked for MAIL_USERNAME and MAIL_PASSWORD until 2026-11-24, which
    # was wrong in both directions: nothing in the application sends over SMTP
    # (there is no smtplib anywhere), and the credential that *does* send --
    # RESEND_API_KEY, used by core/email.py -- was never checked. Turning
    # FEATURE_EMAIL on would have demanded two unused secrets and then failed
    # at the first send for the want of a third.
    if FEATURE_EMAIL_NOTIFICATIONS:
        if not RESEND_API_KEY:
            errors.append("RESEND_API_KEY is required when FEATURE_EMAIL is enabled")
        if not MAIL_DEFAULT_SENDER:
            errors.append("MAIL_DEFAULT_SENDER is required when FEATURE_EMAIL is enabled")

    # Check secret key in production
    if ENV == "production" and SECRET_KEY == "dev-secret-key-change-in-production":
        errors.append("SECRET_KEY must be changed in production")

    return errors


def config_security_warnings():
    """Non-fatal security warnings surfaced at startup (logged; do not block boot)."""
    warnings = []
    if ENV == "production":
        if JWT_SECRET_KEY == SECRET_KEY:
            warnings.append(
                "JWT_SECRET_KEY is not set separately from SECRET_KEY — set a distinct "
                "JWT_SECRET_KEY so rotating one key does not affect the other."
            )
        if FEATURE_SSO and not SSO_ENCRYPTION_KEY:
            warnings.append(
                "SSO_ENCRYPTION_KEY is unset — stored SSO client secrets are encrypted "
                "with SECRET_KEY; set a dedicated SSO_ENCRYPTION_KEY."
            )
        if not ORIGIN_VERIFY_SECRET:
            warnings.append(
                "ORIGIN_VERIFY_SECRET is unset — the origin does not verify Cloudflare, "
                "so CF-Connecting-IP could be spoofed via direct-to-origin requests."
            )
        if not SANDBOX_USE_CONTAINER:
            warnings.append(
                "SANDBOX_USE_CONTAINER is off — student code runs on the host with only "
                "in-process import/open shims and (for the Run playground) open network. "
                "Enable the container sandbox once validated on a Docker-capable host."
            )
        elif SANDBOX_CONTAINER_NETWORK_RUN == "bridge":
            warnings.append(
                "SANDBOX_CONTAINER_NETWORK_RUN=bridge grants student code unrestricted "
                "egress to the internal network (SSRF/exfil). Use 'none' or an "
                "egress-filtered network instead."
            )
    return warnings


# ============================================================================
# CONFIGURATION SUMMARY
# ============================================================================


def get_config_summary():
    """Get configuration summary for logging"""
    return {
        "environment": ENV,
        "debug": DEBUG,
        "database": {
            "pool_min": DB_POOL_MIN_CONNECTIONS,
            "pool_max": DB_POOL_MAX_CONNECTIONS,
            "connection_timeout": DB_CONNECTION_TIMEOUT,
            "statement_timeout": DB_STATEMENT_TIMEOUT,
        },
        "file_upload": {"max_pdf_size_mb": MAX_PDF_SIZE_MB},
        "rate_limiting": {
            "default_per_day": RATE_LIMIT_DEFAULT_PER_DAY,
            "default_per_hour": RATE_LIMIT_DEFAULT_PER_HOUR,
        },
        "features": {
            "ai_exercises": FEATURE_AI_EXERCISES,
            "email_notifications": FEATURE_EMAIL_NOTIFICATIONS,
            "analytics": FEATURE_ANALYTICS,
        },
    }
