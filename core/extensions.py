"""
AnalytIQ Extensions
Shared Flask extension instances that are created without an app object
and later configured via init_app() in app.py.
"""

# ---------------------------------------------------------------------------
# Client IP resolution
# ---------------------------------------------------------------------------


def get_client_ip():
    """Return the real client IP, resistant to X-Forwarded-For spoofing.

    Prefers ``CF-Connecting-IP`` (Cloudflare sets this on every proxied request;
    a client going through Cloudflare cannot forge it), then falls back to the
    socket peer. Used as the rate-limit key and the audit-log IP so a client
    cannot rotate X-Forwarded-For to bypass per-IP limits or poison audit rows.

    NOTE: for complete protection the origin (Render) must only accept traffic
    from Cloudflare — otherwise a request sent directly to the origin URL could
    set a fake CF-Connecting-IP. Restrict origin ingress to Cloudflare ranges or
    require a shared secret header at the infra layer.
    """
    from flask import request

    cf = request.headers.get("CF-Connecting-IP")
    if cf:
        return cf.strip()
    return request.remote_addr or "127.0.0.1"


# ---------------------------------------------------------------------------
# Rate Limiting
# ---------------------------------------------------------------------------


def rate_limit_key():
    """Count a signed-in request against its account; anything else, its IP.

    Per-IP counting treats everyone behind one address as one person. On
    campus Wi-Fi or a phone network that is a whole class: before N1 the
    fifth student to sign up in a room was refused for an hour (D-052).

    The token's signature is verified, so a key cannot be forged to spend
    someone else's allowance or to escape your own. Revocation is not checked
    here — that costs a database read and is require_auth's job — so a revoked
    but unexpired token is still counted as its account, which only ever
    limits that account. Anything that does not decode is counted per IP,
    exactly as before.
    """
    from flask import request

    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        try:
            from core.auth import decode_jwt_token

            payload = decode_jwt_token(header.split(" ", 1)[1])
            if payload.get("type") != "refresh" and payload.get("user_id"):
                return f"user:{payload['user_id']}"
        except Exception:  # nosec B110 - an undecodable token is counted per IP
            pass
    return f"ip:{get_client_ip()}"


def ip_and_email_key():
    """For sign-in, sign-up and the emailed links: one person, one count.

    There is no account to count yet, and per IP alone is the classroom
    problem again. IP *and* email means a student retrying their own
    password is limited, while the student next to them is not. Routes using
    this also carry a looser per-IP ceiling, so trying many addresses from
    one machine is still bounded.
    """
    from flask import request

    data = request.get_json(silent=True) or {}
    email = str(data.get("email") or "").strip().lower()
    return f"ip:{get_client_ip()}|email:{email}"


try:
    from flask_limiter import Limiter

    limiter = Limiter(key_func=rate_limit_key)
except ImportError:
    limiter = None


def rate_limit(rate: str):
    """Apply a Flask-Limiter rate limit only when the limiter is available."""

    def decorator(f):
        if limiter is not None:
            return limiter.limit(rate)(f)
        return f

    return decorator


# ---------------------------------------------------------------------------
# CSRF Protection
# ---------------------------------------------------------------------------

# csrf is set to the CSRFProtect instance by app.py after init_app() is
# called (only when FEATURE_CSRF_PROTECTION is True).  It remains None when
# CSRF is disabled so that csrf_exempt() degrades gracefully.
csrf = None


def csrf_exempt(view_func):
    """
    Mark a view function as exempt from CSRF checks.

    Uses flask_wtf.csrf.csrf_exempt which stamps `view_func.csrf_exempt = True`
    on the function itself.  CSRFProtect reads that flag at *request* time, so
    this works correctly even though blueprints are decorated before app.py
    calls csrf_instance.init_app(app).  Falls back to a no-op when Flask-WTF
    is not installed.
    """
    try:
        from flask_wtf.csrf import csrf_exempt as _wtf_csrf_exempt

        return _wtf_csrf_exempt(view_func)
    except ImportError:
        return view_func
