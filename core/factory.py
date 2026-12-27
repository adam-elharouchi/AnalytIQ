"""
Application factory helpers.

create_app() in app.py calls these functions in order. Each function handles
one concern, making the startup sequence explicit and independently testable.

Import graph (no circular imports):
    app.py  →  core.factory  →  config, core.*, blueprints.*
"""

from __future__ import annotations

import logging
import os
import secrets
import uuid

import config

logger = logging.getLogger("analytiq")


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


def setup_logging(app) -> None:
    """Configure structured JSON logging with per-request tracing."""
    try:
        from pythonjsonlogger import jsonlogger
    except ImportError:
        logging.basicConfig(level=logging.INFO)
        logger.warning("python-json-logger not installed; using plain text logging")
        return

    logger.setLevel(logging.INFO)

    handler = logging.StreamHandler()
    formatter = jsonlogger.JsonFormatter(
        "%(asctime)s %(name)s %(levelname)s %(request_id)s %(message)s",
        rename_fields={"asctime": "timestamp", "levelname": "level", "name": "service"},
    )
    handler.setFormatter(formatter)

    class _RequestIdFilter(logging.Filter):
        """Inject g.request_id into every log record for distributed tracing."""

        def filter(self, record):
            try:
                from flask import g as _g

                record.request_id = getattr(_g, "request_id", "-")
            except RuntimeError:
                record.request_id = "-"
            return True

    _filter = _RequestIdFilter()
    handler.addFilter(_filter)
    logging.root.addFilter(_filter)

    logger.addHandler(handler)
    logger.info(
        "Application starting",
        extra={
            "environment": os.getenv("ENVIRONMENT", "development"),
            "port": os.getenv("PORT", "5001"),
        },
    )


# ---------------------------------------------------------------------------
# App config
# ---------------------------------------------------------------------------


def configure_app(app) -> None:
    """Apply Flask config values from the centralized config module."""
    app.config["SECRET_KEY"] = config.SECRET_KEY
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = config.SEND_FILE_MAX_AGE_DEFAULT
    app.config["MAX_CONTENT_LENGTH"] = config.MAX_CONTENT_LENGTH
    app.config["UPLOAD_FOLDER"] = config.UPLOAD_FOLDER
    os.makedirs(app.config["UPLOAD_FOLDER"], exist_ok=True)

    # Fail fast on a misconfigured production boot (B14, approved 2026-08-13).
    # validate_config() has existed since the config centralization ADR and has
    # never had a caller outside tests, while five documents credited it with
    # exactly this behaviour. This is the wiring those documents described.
    #
    # Production only, and deliberately so. FEATURE_AI_EXERCISES defaults to True,
    # so validate_config() reports a missing GEMINI_API_KEY as an error — and CI
    # sets no GEMINI_API_KEY. Raising unconditionally would fail every CI run and
    # every developer's first boot rather than catching a bad deploy. In production
    # a missing key means the core feature is dead on arrival and refusing to start
    # is the honest outcome; anywhere else it is noise that trains people to ignore
    # startup errors.
    _config_errors = config.validate_config()
    if _config_errors:
        for _error in _config_errors:
            logger.error("Config error: %s", _error)
        if config.ENV == "production":
            raise RuntimeError("Refusing to start, misconfigured: " + "; ".join(_config_errors))

    # Surface non-fatal security warnings (coupled secrets, missing origin verify).
    try:
        for _warning in config.config_security_warnings():
            logger.warning("Config security warning: %s", _warning)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Sentry
# ---------------------------------------------------------------------------


def setup_sentry(app) -> None:
    """Initialize Sentry error tracking if configured."""
    try:
        from core.sentry import init_sentry

        init_sentry(app)
    except ImportError:
        logger.warning("core.sentry not available — Sentry inactive")
    except Exception as e:
        logger.warning("Failed to initialize Sentry: %s", e)


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------


def setup_rate_limiting(app) -> None:
    """Initialize Flask-Limiter with Redis (prod) or memory (dev) storage."""
    from core.extensions import limiter

    try:
        storage = config.REDIS_URL if not config.DEBUG else "memory://"
        app.config["RATELIMIT_DEFAULT"] = (
            f"{config.RATE_LIMIT_DEFAULT_PER_DAY} per day;"
            f"{config.RATE_LIMIT_DEFAULT_PER_HOUR} per hour"
        )
        app.config["RATELIMIT_STORAGE_URL"] = storage
        app.config["RATELIMIT_STRATEGY"] = "fixed-window"
        limiter.init_app(app)
        logger.info(
            "Rate limiting enabled (storage: %s)",
            "redis" if "redis" in storage else "memory",
        )
    except Exception:
        logger.warning("Rate limiting could not be configured")


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------


def setup_csrf(app) -> None:
    """
    Initialize Flask-WTF CSRF protection.

    WTF_CSRF_CHECK_DEFAULT is always False because every route in this app is
    an API endpoint protected by JWT Bearer tokens.  Browsers cannot set the
    Authorization header cross-origin without a CORS preflight, so CSRF is not
    a meaningful threat vector here.  The CSRFProtect instance is still
    registered so generate_csrf() / the /api/csrf-token endpoint are available
    if a future traditional form-submit route needs explicit @csrf.protect.
    """
    try:
        from flask_wtf.csrf import CSRFProtect, generate_csrf  # noqa: F401
        from core import extensions as _ext

        app.config["WTF_CSRF_ENABLED"] = config.WTF_CSRF_ENABLED
        app.config["WTF_CSRF_TIME_LIMIT"] = config.WTF_CSRF_TIME_LIMIT
        app.config["WTF_CSRF_SSL_STRICT"] = config.WTF_CSRF_SSL_STRICT
        # Always False: auto-enforcement is disabled app-wide.
        # JWT Bearer auth makes per-route CSRF redundant (see docstring).
        app.config["WTF_CSRF_CHECK_DEFAULT"] = False

        csrf_instance = CSRFProtect()
        if config.FEATURE_CSRF_PROTECTION:
            csrf_instance.init_app(app)
            _ext.csrf = csrf_instance
            logger.info("CSRF protection enabled (check_default=False; JWT Bearer auth)")
        else:
            logger.info("CSRF protection disabled (FEATURE_CSRF_PROTECTION=False)")
    except ImportError:
        logger.warning("Flask-WTF not installed — CSRF protection unavailable")


# ---------------------------------------------------------------------------
# Swagger / API docs
# ---------------------------------------------------------------------------


def setup_swagger(app) -> None:
    """Register Swagger UI blueprint and the /api/docs/spec.json endpoint."""
    try:
        from flask import jsonify
        from flask_swagger_ui import get_swaggerui_blueprint
        import blueprints.api_docs as api_docs

        SWAGGER_URL = "/api/docs"
        API_SPEC_URL = "/api/docs/spec.json"

        swaggerui_bp = get_swaggerui_blueprint(
            SWAGGER_URL,
            API_SPEC_URL,
            config={
                "app_name": "AnalytIQ API Documentation",
                "docExpansion": "list",
                "defaultModelsExpandDepth": 3,
                "displayRequestDuration": True,
            },
        )
        app.register_blueprint(swaggerui_bp, url_prefix=SWAGGER_URL)

        @app.route(API_SPEC_URL, methods=["GET"])
        def get_api_spec():
            return jsonify(api_docs.get_openapi_spec_dict())

        logger.info("API documentation available at /api/docs")
    except ImportError:
        logger.warning("flask-swagger-ui not installed — API docs unavailable")


# ---------------------------------------------------------------------------
# Celery
# ---------------------------------------------------------------------------


def setup_celery(app) -> None:
    """Import Celery app so tasks are registered; log feature-flag state."""
    global FEATURE_ASYNC_TASKS
    try:
        from workers.celery_app import celery_app as _celery  # noqa: F401

        FEATURE_ASYNC_TASKS = config.FEATURE_ASYNC_TASKS
        if FEATURE_ASYNC_TASKS:
            logger.info("Celery async tasks enabled")
        else:
            logger.info("Celery async tasks disabled (FEATURE_ASYNC_TASKS=False)")
    except ImportError:
        logger.warning("Celery not installed — async task processing unavailable")
        FEATURE_ASYNC_TASKS = False


FEATURE_ASYNC_TASKS: bool = False


# ---------------------------------------------------------------------------
# Request hooks
# ---------------------------------------------------------------------------


def register_request_hooks(app) -> None:
    """Register before/after request hooks: request-ID, CORS, OPTIONS, security headers."""
    from flask import g, request

    from core.middleware import check_ip_blocklist, check_origin_verify

    # Origin-verify runs first: reject traffic that bypassed Cloudflare (opt-in).
    app.before_request(check_origin_verify)
    app.before_request(check_ip_blocklist)

    @app.before_request
    def assign_request_id():
        g.request_id = str(uuid.uuid4())
        # Per-request CSP nonce. Exposed to templates as {{ csp_nonce }} and
        # embedded in the CSP header (see after_request) so inline <script> tags
        # can be allow-listed by nonce instead of 'unsafe-inline'.
        g.csp_nonce = secrets.token_urlsafe(16)
        try:
            import sentry_sdk

            sentry_sdk.set_tag("request_id", g.request_id)
        except Exception:
            pass

    @app.context_processor
    def inject_csp_nonce():
        """Make the per-request CSP nonce available to every Jinja template."""
        return {"csp_nonce": getattr(g, "csp_nonce", "")}

    @app.context_processor
    def inject_support_email():
        """The public contact address, or "" to show none (D-071)."""
        return {"support_email": config.SUPPORT_EMAIL}

    def _get_cors_origin():
        origin = request.headers.get("Origin", "")
        allowed = config.CORS_ORIGINS
        if "*" in allowed:
            return "*"
        if origin in allowed:
            return origin
        if not origin or origin == "null":
            return "*" if config.DEBUG else None
        return None

    @app.before_request
    def handle_options():
        if request.method == "OPTIONS":
            response = app.response_class()
            cors_origin = _get_cors_origin()
            if cors_origin:
                response.headers["Access-Control-Allow-Origin"] = cors_origin
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            response.headers["Access-Control-Max-Age"] = str(config.CORS_MAX_AGE)
            response.status_code = 200
            return response

    @app.after_request
    def after_request(response):
        if request.path.startswith("/api"):
            cors_origin = _get_cors_origin()
            if cors_origin:
                response.headers["Access-Control-Allow-Origin"] = cors_origin
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
            response.headers["Access-Control-Allow-Credentials"] = "false"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["X-Frame-Options"] = "DENY"
            response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
            if not config.DEBUG:
                response.headers[
                    "Strict-Transport-Security"
                ] = "max-age=31536000; includeSubDomains"
            # Prevent CDN/proxy from caching auth-gated API responses
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
        else:
            if not config.DEBUG:
                is_asset = request.path.endswith(
                    (
                        ".css",
                        ".js",
                        ".png",
                        ".jpg",
                        ".jpeg",
                        ".gif",
                        ".svg",
                        ".ico",
                        ".woff",
                        ".woff2",
                    )
                )
                # The service worker is the exception that matters. It is a
                # .js file, so it matched is_asset and was being handed a
                # 24-hour cache — which would mean a bad worker could not be
                # replaced for a day, turning one bad deploy into a permanent
                # one for everybody who had already loaded it. Its own route
                # sets no-store; this is what was overriding it.
                if request.path == "/sw.js":
                    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
                    response.headers["Pragma"] = "no-cache"
                elif is_asset:
                    response.headers["Cache-Control"] = "public, max-age=86400"
                else:
                    response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
                    response.headers["Pragma"] = "no-cache"

        # ---- Content-Security-Policy ----
        # object-src 'none'  → blocks <object>/<embed>/plugin-based injection
        # base-uri 'self'    → blocks <base>-tag hijacking of relative URLs
        # These two are always enforced (they don't depend on inline scripts).
        #
        # script-src: the CSP Phase 2 refactor removed every inline event handler
        # and javascript: URI and nonced every inline <script>, so a nonce-based
        # script-src is now safe to enforce. Because flipping the whole app's
        # script policy is outward-facing, it is gated behind config.CSP_ENFORCE
        # (default False) so it can be toggled from the Render env without a
        # redeploy and reverted instantly if a page misbehaves:
        #   - CSP_ENFORCE off → script-src stays Report-Only (nothing blocked).
        #   - CSP_ENFORCE on  → script-src moves into the enforced policy.
        # No 'strict-dynamic', so external scripts stay allowed by host
        # ('self' + the three CDNs actually used); no 'unsafe-inline', so only
        # nonced inline scripts run.
        _nonce = getattr(g, "csp_nonce", "")
        _script_src = (
            f"script-src 'self' 'nonce-{_nonce}' "
            "https://cdn.jsdelivr.net https://cdnjs.cloudflare.com https://unpkg.com"
        )

        if "Content-Security-Policy" not in response.headers:
            _enforced = "object-src 'none'; base-uri 'self'"
            if config.CSP_ENFORCE:
                _enforced += "; " + _script_src
            response.headers["Content-Security-Policy"] = _enforced

        # Report-Only monitors the directives that are NOT enforced yet (default/
        # style/img/connect/font/frame-ancestors), plus script-src while
        # CSP_ENFORCE is off so violations keep surfacing pre-flip.
        _report_only = "default-src 'self'; "
        if not config.CSP_ENFORCE:
            _report_only += _script_src + "; "
        _report_only += (
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "font-src 'self'; "
            "frame-ancestors 'none'"
        )
        response.headers["Content-Security-Policy-Report-Only"] = _report_only
        response.headers["X-Request-ID"] = getattr(g, "request_id", "")
        return response


# ---------------------------------------------------------------------------
# Error handlers
# ---------------------------------------------------------------------------


def register_error_handlers(app) -> None:
    """Register the global catch-all error handler."""
    from flask import jsonify, request
    from werkzeug.exceptions import HTTPException

    @app.errorhandler(Exception)
    def handle_unexpected_error(e):
        if isinstance(e, HTTPException):
            if request.path.startswith("/api"):
                return jsonify({"error": e.description}), e.code
            return e
        logger.error("Unhandled exception: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


# ---------------------------------------------------------------------------
# Blueprints
# ---------------------------------------------------------------------------


def register_blueprints(app) -> None:
    """Register all domain blueprints."""
    from blueprints.health import bp as health_bp
    from blueprints.ai import bp as ai_bp
    from blueprints.auth import bp as auth_bp
    from blueprints.users import bp as users_bp
    from blueprints.chapters import bp as chapters_bp
    from blueprints.exercises import bp as exercises_bp
    from blueprints.classes import bp as classes_bp
    from blueprints.lti import bp as lti_bp
    from blueprints.superadmin import bp as superadmin_bp
    from blueprints.content_import import bp as content_import_bp
    from blueprints.platform import bp as platform_bp
    from blueprints.sso import bp as sso_bp
    from blueprints.tenant_admin import bp as tenant_admin_bp
    from blueprints.flywheel import bp as flywheel_bp
    from blueprints.portfolio import bp as portfolio_bp
    from blueprints.student import bp as student_bp
    from blueprints.student_analytics import bp as student_analytics_bp
    from blueprints.mobile import bp as mobile_bp

    for bp in (
        health_bp,
        ai_bp,
        auth_bp,
        users_bp,
        chapters_bp,
        exercises_bp,
        classes_bp,
        lti_bp,
        superadmin_bp,
        content_import_bp,
        platform_bp,
        sso_bp,
        tenant_admin_bp,
        flywheel_bp,
        portfolio_bp,
        student_bp,
        student_analytics_bp,
        mobile_bp,
    ):
        app.register_blueprint(bp)


# ---------------------------------------------------------------------------
# Frontend routes
# ---------------------------------------------------------------------------


def register_marketing_host(app) -> None:
    """Serve the institutional page on MARKETING_HOST, send everything else to the app.

    One deployment, two domains (see config.MARKETING_HOST):

        myanalytiq.org/          -> the static institutional page
        myanalytiq.org/static/*  -> served normally, so that page has its CSS
        myanalytiq.org/anything  -> 301 to the same path on myanalytiq.com
        myanalytiq.com/*         -> untouched

    The redirect is the point, not a nicety. Authentication is a JWT in
    localStorage, which is per-origin: a student signed in on .org would be
    silently signed out as soon as any link moved them to .com. Keeping one
    origin for the app removes that failure mode rather than documenting it.

    Inactive unless the Host header actually matches, so local development,
    the tests and Render's own *.onrender.com hostname are unaffected.
    """
    if not config.MARKETING_HOST:
        logger.info("MARKETING_HOST is unset; both domains serve the app")
        return

    marketing_hosts = {
        config.MARKETING_HOST.lower(),
        f"www.{config.MARKETING_HOST.lower()}",
    }

    @app.before_request
    def _route_marketing_host():
        from flask import redirect, render_template, request

        # request.host includes the port; compare on the hostname alone so a
        # non-standard port in front of the app does not defeat the match.
        host = (request.host or "").split(":")[0].lower()
        if host not in marketing_hosts:
            return None

        path = request.path or "/"

        # The page's own assets must load from the same host, or it renders
        # unstyled while the redirect bounces them away.
        if path.startswith("/static/") or path == "/favicon.ico":
            return None

        if path == "/":
            return render_template("marketing.html")

        # Everything else belongs to the app, which lives on one origin.
        target = f"https://{config.APP_HOST}{path}"
        if request.query_string:
            target = f"{target}?{request.query_string.decode('utf-8', 'ignore')}"

        # 301 for a GET — permanent, and search engines stop asking. For any
        # other method 308, which preserves the method and body: a 301 on a
        # POST is downgraded to a GET by the browser, so a form or API call
        # aimed at the wrong host would arrive stripped of its payload and
        # fail in a way nobody could diagnose from the response.
        code = 301 if request.method in ("GET", "HEAD") else 308
        return redirect(target, code=code)

    logger.info(
        "Marketing host active: %s serves the institutional page, everything else -> %s",
        config.MARKETING_HOST,
        config.APP_HOST,
    )


def register_frontend_routes(app) -> None:
    """Register the catch-all and named page routes for Jinja2 templates."""
    import os as _os
    from flask import jsonify, redirect, render_template, send_from_directory
    from jinja2 import TemplateNotFound
    from werkzeug.routing import BaseConverter

    _ROOT = _os.path.abspath(app.root_path)

    class NoApiPathConverter(BaseConverter):
        """Match any path that does NOT start with 'api' — keeps /api/* out of the catch-all."""

        regex = r"(?!api(?:\/|$)).+"

    app.url_map.converters["no_api_path"] = NoApiPathConverter

    @app.route("/api/csrf-token", methods=["GET"])
    def get_csrf_token():
        """Return a fresh CSRF token for AJAX requests."""
        try:
            from flask_wtf.csrf import generate_csrf

            token = generate_csrf()
        except Exception:
            token = ""
        resp = jsonify({"csrfToken": token})
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/sw.js", methods=["GET"])
    def serve_service_worker():
        """Serve the service worker from the root path.

        Scope is the reason this route exists. A worker fetched from
        /static/sw.js may only control /static/ — it would never see a
        navigation to /student/home, which is the entire point of having
        one. Serving the same file from / gives it scope over the whole
        origin without needing a Service-Worker-Allowed header.

        no-store on purpose: a cached service worker is a worker that
        cannot be replaced, which turns a bad deploy into a permanent one.
        """
        response = send_from_directory(
            _os.path.join(_ROOT, "static"), "sw.js", mimetype="application/javascript"
        )
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        response.headers["Service-Worker-Allowed"] = "/"
        return response

    @app.route("/", methods=["GET"])
    def serve_index():
        """The root is the student app (D-045).

        It used to be a marketing page for the professor platform. The
        product is a student app now, so the URL people type and share is
        the app itself rather than a pitch for something else.
        """
        return render_template("student/home.html")

    @app.route("/home", methods=["GET"])
    def serve_legacy_home():
        """Where the professor platform used to live.

        Kept as a permanent redirect rather than deleted: every professor
        bookmark and every link written before this change points here, and
        the platform itself is unchanged — only its address moved.
        """
        return redirect("/professor", 301)

    @app.route("/professor", methods=["GET"])
    def serve_professor():
        """The professor platform, at an address that says what it is.

        This resolved before this change too, but only by falling through
        the catch-all below to index.html. Declaring it means the platform
        no longer depends on an accident of routing order.
        """
        return render_template("index.html")

    @app.route("/<no_api_path:path>", methods=["GET"])
    def serve_frontend(path):
        safe = _os.path.normpath(path)
        if safe.startswith("..") or _os.path.isabs(safe):
            return jsonify({"error": "Forbidden"}), 403

        # Redirect legacy .html URLs to clean paths (permanent)
        if safe.endswith(".html"):
            clean = safe[:-5] or "/"
            return redirect(f"/{clean}", 301)

        # The student app's home moved to the root (D-045). This path is in
        # the manifest of every phone that has already installed the app, so
        # it has to keep working rather than 404.
        if safe == "student/home":
            return redirect("/", 301)

        # Jinja2 templates
        try:
            return render_template(f"{safe}.html")
        except TemplateNotFound:
            pass

        # Static files
        full = _os.path.join(_ROOT, safe)
        if _os.path.isfile(full):
            return send_from_directory(_ROOT, safe)

        # An unrecognised path lands in the student app, because that is what
        # this product is. It used to land on the professor platform, which
        # after this change would mean a typo took you to the other product.
        return render_template("student/home.html")


# ---------------------------------------------------------------------------
# API versioning
# ---------------------------------------------------------------------------


def register_api_versioning(app) -> None:
    """
    Auto-create /api/v1/* aliases for every /api/* route.

    This lets clients migrate to versioned URLs gradually without a hard
    cutover, while establishing a versioning convention for future breaking
    changes.
    """
    routes_to_alias = []

    for rule in app.url_map.iter_rules():
        if rule.rule.startswith("/api/") and not rule.rule.startswith("/api/v1/"):
            new_rule = rule.rule.replace("/api/", "/api/v1/", 1)
            view_func = app.view_functions.get(rule.endpoint)
            if view_func:
                routes_to_alias.append((new_rule, rule.endpoint + "_v1", view_func, rule.methods))

    for rule, endpoint, view_func, methods in routes_to_alias:
        valid = [m for m in methods if m not in ("HEAD", "OPTIONS")]
        if valid:
            try:
                app.add_url_rule(rule, endpoint, view_func, methods=valid)
            except AssertionError:
                pass  # Already registered
            except Exception:
                pass  # Non-critical — skip silently

    logger.info("Registered %d API v1 aliases", len(routes_to_alias))


# ---------------------------------------------------------------------------
# Database migrations
# ---------------------------------------------------------------------------


def run_migrations(app) -> None:
    """Apply pending SQL migrations at startup (idempotent — safe to call repeatedly).

    Gated behind config.RUN_MIGRATIONS_ON_BOOT (default True). Set it to False once
    migrations run in a dedicated deploy step (`python db_migrate.py`, e.g. Render
    preDeployCommand) so the app no longer migrates on every worker boot (H-8).
    """
    if not config.RUN_MIGRATIONS_ON_BOOT:
        logger.info("Startup migrations skipped (RUN_MIGRATIONS_ON_BOOT=false)")
        return
    try:
        from core.database import get_db_connection
        from db_migrate import run_migrations as _run

        with app.app_context():
            _run(get_db_connection())
    except Exception as e:
        logger.warning("Startup migration runner failed: %s", e)
