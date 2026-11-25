"""
Auth blueprint — signup, signin, password reset.

Routes:
  POST /api/users/signup
  POST /api/users/signin
  POST /api/users/forgot-password
  POST /api/users/reset-password
"""

import logging
import time
import uuid
from datetime import datetime

import config
import jwt
from flask import Blueprint, jsonify, request

from core.audit import audit
from core.auth import (
    DUMMY_PASSWORD_HASH,
    create_jwt_token,
    create_refresh_token,
    decode_jwt_token,
    detect_role_from_email,
    get_user_token_version,
    hash_password,
    validate_email,
    verify_password,
)
from core.database import get_db_connection
from core.extensions import csrf_exempt, get_client_ip, ip_and_email_key, limiter
from repositories import auth_repository as auth_repo

logger = logging.getLogger(__name__)
bp = Blueprint("auth", __name__)


@bp.route("/api/users/signup", methods=["POST"])
@csrf_exempt
@limiter.limit("5 per hour", key_func=ip_and_email_key)
@limiter.limit("50 per hour", key_func=get_client_ip)
def signup():
    """Sign up a new user"""
    try:
        data = request.json
        name = data.get("name")
        email = data.get("email")
        password = data.get("password")

        if not name or not email or not password:
            return jsonify({"error": "Missing required fields"}), 400

        if not validate_email(email):
            return jsonify({"error": "Invalid email address"}), 400

        if len(password) < config.MIN_PASSWORD_LENGTH:
            return (
                jsonify(
                    {"error": f"Password must be at least {config.MIN_PASSWORD_LENGTH} characters"}
                ),
                400,
            )
        if len(password) > config.MAX_PASSWORD_LENGTH:
            return (
                jsonify(
                    {"error": f"Password must be at most {config.MAX_PASSWORD_LENGTH} characters"}
                ),
                400,
            )

        conn = get_db_connection()

        if auth_repo.email_exists(conn, email):
            return jsonify({"error": "Email already registered"}), 400

        user_id = str(uuid.uuid4())
        password_hash = hash_password(password)
        role = detect_role_from_email(email)

        # Auto-assign tenant based on email domain
        email_domain = email.split("@", 1)[-1].lower() if "@" in email else None
        tenant_id = (
            auth_repo.find_tenant_by_email_domain(conn, email_domain) if email_domain else None
        )

        user = auth_repo.insert_user(
            conn, user_id, name, email, password_hash, role, tenant_id=tenant_id
        )
        if not user:
            return jsonify({"error": "Failed to create user"}), 500

        created_user_id = user[0]

        # New superadmin accounts (myanalytiq.org domain) require manual approval
        # by aelharouchi@myanalytiq.org before they can access the platform.
        pending_approval = False
        if role == "superadmin":
            try:
                cur = conn.cursor()
                cur.execute(
                    "UPDATE users SET account_status = 'pending_approval' WHERE user_id = %s",
                    (created_user_id,),
                )
                cur.close()
                pending_approval = True
            except Exception as e:
                logger.warning("Failed to set pending_approval status: %s", e)

        try:
            auth_repo.create_default_profile(conn, created_user_id)
        except Exception:
            logger.warning("Failed to create user_profiles", exc_info=True)

        try:
            auth_repo.create_default_settings(conn, created_user_id)
        except Exception:
            logger.warning("Failed to create user_settings", exc_info=True)

        try:
            auth_repo.create_default_preferences(conn, created_user_id)
        except Exception:
            logger.warning("Failed to create user_preferences", exc_info=True)

        try:
            auth_repo.create_default_ai_digest(conn, created_user_id)
        except Exception:
            logger.warning("Failed to create ai_agent_digest", exc_info=True)

        audit(
            conn,
            "CREATE_USER",
            resource_type="user",
            resource_id=created_user_id,
            details={"role": role},
        )
        conn.commit()

        user_role = user[3] if len(user) > 3 else role
        token = create_jwt_token(created_user_id, role=user_role, name=user[1], email=user[2])

        resp = {
            "id": created_user_id,
            "user_id": created_user_id,
            "name": user[1],
            "email": user[2],
            "role": user_role,
            "token": token,
            "refresh_token": create_refresh_token(created_user_id, token_version=0),
            "success": True,
        }
        if pending_approval:
            resp["pending_approval"] = True
            resp["message"] = (
                "Your account has been created and is pending approval by an administrator. "
                "You will be able to access the platform once approved."
            )
            # Notify aelharouchi@myanalytiq.org so they can approve from the dashboard
            try:
                from core.email import send_email

                send_email(
                    to_email="aelharouchi@myanalytiq.org",
                    subject="[AnalytIQ] New Admin Account Pending Approval",
                    html_content=(
                        f"<p>A new superadmin account requires your approval.</p>"
                        f"<ul>"
                        f"<li><strong>Name:</strong> {user[1]}</li>"
                        f"<li><strong>Email:</strong> {user[2]}</li>"
                        f"<li><strong>Role:</strong> {user_role}</li>"
                        f"</ul>"
                        f"<p>Log in to the <a href='https://myanalytiq.com/superadmin-dashboard.html'>"
                        f"Superadmin Dashboard</a> → Pending Approvals to review.</p>"
                    ),
                )
            except Exception as email_err:
                logger.warning("Failed to send admin approval notification: %s", email_err)

        return jsonify(resp), 201

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


def _account_status(conn, user_id):
    """(account_status, requires_password_reset) for a user, or None.

    Tolerates a database where the newer columns do not exist yet, which is
    why it is this long: a pre-migration deployment must still be able to
    sign people in rather than 500.
    """
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT account_status, requires_password_reset FROM users WHERE user_id = %s",
                (user_id,),
            )
            return cur.fetchone()
    except Exception:
        conn.rollback()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT account_status FROM users WHERE user_id = %s", (user_id,))
                row = cur.fetchone()
            return (row[0], False) if row else None
        except Exception:
            conn.rollback()
            return None


def _issue_session(conn, user_id, name, user_email, role, tenant_id):
    """Check the account may sign in, then mint its tokens.

    Extracted from `signin` so that magic-link sign-in goes through exactly
    the same gate. A second copy of these checks would be a privilege bug
    waiting for someone to add a status to one and not the other: a disabled
    account must not be able to walk in through the side door because that
    door forgot to look.

    Returns the Flask response tuple, so both callers end identically.
    """
    status_row = _account_status(conn, user_id)
    if status_row:
        if status_row[0] == "disabled":
            return jsonify({"error": "Account is disabled. Contact support."}), 403
        if status_row[0] == "pending_approval":
            return jsonify({"error": "Account pending approval by an administrator."}), 403
        if status_row[0] == "denied":
            return jsonify({"error": "Account registration was denied. Contact support."}), 403

    requires_reset = bool(status_row and status_row[1])

    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE users SET last_login = NOW() WHERE user_id = %s", (user_id,))
        conn.commit()
    except Exception:
        conn.rollback()

    _tv = get_user_token_version(conn, user_id)
    token = create_jwt_token(
        user_id,
        role=role,
        name=name,
        email=user_email,
        tenant_id=tenant_id,
        token_version=_tv,
        # The one place a real sign-in happens, for both password and magic
        # link. A refresh deliberately does not carry this forward (D-049).
        auth_time=time.time(),
    )
    resp = {
        "id": user_id,
        "user_id": user_id,
        "name": name,
        "email": user_email,
        "role": role,
        "token": token,
        "refresh_token": create_refresh_token(user_id, token_version=_tv),
    }
    if requires_reset:
        resp["requires_password_reset"] = True
    return jsonify(resp), 200


@bp.route("/api/users/signin", methods=["POST"])
@csrf_exempt
@limiter.limit("10 per minute", key_func=ip_and_email_key)
@limiter.limit("100 per minute", key_func=get_client_ip)
def signin():
    """Sign in a user"""
    conn = None
    try:
        data = request.json
        email = data.get("email")
        password = data.get("password")

        if not email or not password:
            return jsonify({"error": "Missing email or password"}), 400

        conn = get_db_connection()

        user = auth_repo.get_user_by_email(conn, email)
        if not user:
            # Run a real bcrypt comparison against a dummy hash so the response
            # time matches the "user exists" path — prevents email enumeration
            # via a timing side-channel.
            verify_password(password or "", DUMMY_PASSWORD_HASH)
            return jsonify({"error": "Invalid email or password"}), 401

        user_id, name, user_email, stored_hash, role, tenant_id = user

        is_valid, needs_rehash = verify_password(password, stored_hash)
        if not is_valid:
            return jsonify({"error": "Invalid email or password"}), 401

        if needs_rehash:
            try:
                new_hash = hash_password(password)
                auth_repo.update_password_hash(conn, user_id, new_hash)
                conn.commit()
                logger.info(
                    "Password migrated to bcrypt",
                    extra={"user_email": email, "migration": "legacy_to_bcrypt"},
                )
            except Exception:
                logger.warning("Password migration failed for %s", email, exc_info=True)
                conn.rollback()

        return _issue_session(conn, user_id, name, user_email, role, tenant_id)

    except Exception as e:
        if conn:
            conn.rollback()
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/refresh", methods=["POST"])
@csrf_exempt
@limiter.limit("60 per hour")
def refresh():
    """Exchange a valid refresh token for a fresh access + refresh token pair.

    The refresh token is validated for signature/expiry, its type=="refresh", and
    its tv against the user's current token_version (so a password change/reset or
    account disable revokes it). Role/name/email/tenant are re-read from the DB so
    changes take effect on refresh.
    """
    data = request.json or {}
    rtoken = (data.get("refresh_token") or "").strip()
    if not rtoken:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            rtoken = auth_header.split(" ", 1)[1]
    if not rtoken:
        return jsonify({"error": "refresh_token is required"}), 400

    try:
        payload = decode_jwt_token(rtoken)
    except jwt.ExpiredSignatureError:
        return jsonify({"error": "Session expired. Please sign in again."}), 401
    except jwt.InvalidTokenError:
        return jsonify({"error": "Invalid refresh token."}), 401

    if payload.get("type") != "refresh":
        return jsonify({"error": "Invalid refresh token."}), 401
    user_id = str(payload.get("user_id") or "")
    if not user_id:
        return jsonify({"error": "Invalid refresh token."}), 401

    try:
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute(
            "SELECT name, email, role, tenant_id, account_status, token_version "
            "FROM users WHERE user_id = %s",
            (user_id,),
        )
        row = cur.fetchone()
        cur.close()
    except Exception as e:
        logger.error("Refresh lookup failed: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500

    if not row:
        return jsonify({"error": "Invalid refresh token."}), 401
    name, email, role, tenant_id, account_status, tv = (
        row[0],
        row[1],
        row[2],
        row[3],
        row[4],
        row[5],
    )

    # Revocation: refresh token tv must still match the stored counter.
    if tv is not None and int(tv) != int(payload.get("tv", 0)):
        return jsonify({"error": "Session expired. Please sign in again."}), 401
    if account_status in ("disabled", "denied"):
        return jsonify({"error": "Account is not active. Contact support."}), 403
    if account_status == "pending_approval":
        return jsonify({"error": "Account pending approval by an administrator."}), 403

    tvv = int(tv or 0)
    new_access = create_jwt_token(
        user_id,
        role=role or "student",
        name=name,
        email=email,
        tenant_id=tenant_id,
        token_version=tvv,
    )
    new_refresh = create_refresh_token(user_id, token_version=tvv)
    return jsonify({"token": new_access, "refresh_token": new_refresh}), 200


def _send_reset_email(to_email, user_name, reset_link):
    """Send password reset email synchronously."""
    from core.email import send_email

    try:
        subject = "Password Reset Request"
        body = (
            f"Hello {user_name},<br><br>"
            f"Someone requested a password reset for your AnalytIQ account.<br><br>"
            f"Click here to reset your password: <a href='{reset_link}'>{reset_link}</a><br><br>"
            f"This link expires in 1 hour. If you did not request this, please ignore this email."
        )
        send_email(to_email=to_email, subject=subject, html_content=body)
        logger.info("Sent password reset email synchronously.")
    except Exception as e:
        logger.warning("Failed to queue password reset email: %s", e)


@bp.route("/api/users/forgot-password", methods=["POST"])
@csrf_exempt
@limiter.limit("3 per hour", key_func=ip_and_email_key)
@limiter.limit("30 per hour", key_func=get_client_ip)
def forgot_password():
    """Handle forgot password request"""
    try:
        data = request.json or {}
        email = data.get("email")

        if not email:
            return jsonify({"error": "Email is required"}), 400
        if not validate_email(email):
            return jsonify({"error": "Invalid email address"}), 400

        conn = get_db_connection()
        user_row = auth_repo.get_user_name_by_email(conn, email)

        if user_row:
            import secrets
            from datetime import timedelta

            token = secrets.token_urlsafe(32)
            expires_at = datetime.utcnow() + timedelta(hours=1)
            auth_repo.insert_password_reset_token(conn, email, token, expires_at)
            conn.commit()

            frontend_url = config.FRONTEND_URL
            if not frontend_url and request.host_url and "onrender.com" in request.host_url:
                frontend_url = "https://www.myanalytiq.com"
            base_url = (frontend_url or request.host_url).rstrip("/") + "/"
            reset_link = f"{base_url}reset-password.html?token={token}&email={email}"
            _send_reset_email(email, user_row[1], reset_link)

        return (
            jsonify(
                {
                    "success": True,
                    "message": "If an account exists with this email, you will receive password reset instructions.",
                }
            ),
            200,
        )

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/reset-password", methods=["POST"])
@csrf_exempt
@limiter.limit("5 per hour")
def reset_password():
    """Reset password using token from email link."""
    conn = None
    try:
        data = request.json or {}
        token = data.get("token")
        email = data.get("email")
        new_password = data.get("newPassword")

        if not token or not email or not new_password:
            return jsonify({"error": "Token, email, and new password are required"}), 400

        if len(new_password) < config.MIN_PASSWORD_LENGTH:
            return (
                jsonify(
                    {"error": f"Password must be at least {config.MIN_PASSWORD_LENGTH} characters"}
                ),
                400,
            )
        if len(new_password) > config.MAX_PASSWORD_LENGTH:
            return (
                jsonify(
                    {"error": f"Password must be at most {config.MAX_PASSWORD_LENGTH} characters"}
                ),
                400,
            )

        conn = get_db_connection()

        row = auth_repo.validate_reset_token(conn, email, token, datetime.utcnow())
        if not row:
            return (
                jsonify(
                    {"error": "Invalid or expired reset link. Please request a new password reset."}
                ),
                400,
            )

        new_hash = hash_password(new_password)
        auth_repo.reset_password(conn, email, new_hash)
        auth_repo.delete_reset_token(conn, email, token)
        # Revoke all outstanding JWTs for this account (password changed).
        _revcur = conn.cursor()
        _revcur.execute(
            "UPDATE users SET token_version = COALESCE(token_version, 0) + 1 WHERE email = %s",
            (email,),
        )
        _revcur.close()
        audit(conn, "RESET_PASSWORD", resource_type="user", resource_id=email)
        conn.commit()

        return (
            jsonify({"success": True, "message": "Password has been reset. You can now sign in."}),
            200,
        )

    except Exception as e:
        if conn:
            conn.rollback()
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


# ---------------------------------------------------------------------------
# Magic-link sign-in (spec §6, D-003, Phase 5)
# ---------------------------------------------------------------------------


def _hash_magic_token(token):
    """SHA-256 of a magic-link token.

    The token is stored hashed and compared hashed. `password_resets` stores
    its tokens in plain text; that is not copied here, because a magic link
    is a bearer credential — whoever holds it *is* signed in — so a table of
    live plain tokens is a table of live sessions. SHA-256 rather than bcrypt
    on purpose: the token is 32 bytes of `secrets` output, not a human-chosen
    password, so there is nothing for a slow hash to defend against and the
    exchange stays a single indexed lookup.
    """
    import hashlib

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _send_magic_link_email(to_email, user_name, link, minutes):
    from core.email import send_email

    subject = "Your AnalytIQ sign-in link"
    body = f"""
      <p>Hello {user_name or "there"},</p>
      <p>Here is your sign-in link for AnalytIQ. It works once and expires in
         {minutes} minutes.</p>
      <p><a href="{link}">Sign in to AnalytIQ</a></p>
      <p>If you did not ask for this, you can ignore it — nothing has changed
         on your account, and the link cannot be used to change your password.</p>
    """
    send_email(to_email=to_email, subject=subject, html_content=body)


@bp.route("/api/auth/signin-methods", methods=["GET"])
def signin_methods():
    """Which sign-in methods this deployment can actually offer.

    The login page asks before showing the magic-link button. A button that
    accepts a click and sends nothing looks exactly like a lost email, and
    the student waits for a message that was never attempted. This mirrors
    how the SSO section already decides whether to appear.

    Deliberately unauthenticated and deliberately dull: it reports a
    deployment capability, the same one the login form would reveal by
    having the button at all.
    """
    return jsonify(
        {
            "password": True,
            "magic_link": bool(config.FEATURE_EMAIL_NOTIFICATIONS and config.RESEND_API_KEY),
        }
    )


@bp.route("/api/auth/magic-link", methods=["POST"])
@csrf_exempt
@limiter.limit("5 per hour", key_func=ip_and_email_key)
@limiter.limit("50 per hour", key_func=get_client_ip)
def request_magic_link():
    """Email a single-use sign-in link.

    Always answers the same way whether or not the address has an account.
    That is the whole reason this endpoint cannot tell you anything useful:
    a different response for a known address turns it into an oracle for
    which of your users exist, which is worth more to an attacker than the
    link itself.
    """
    import secrets
    from datetime import datetime, timedelta

    data = request.json or {}
    email = (data.get("email") or "").strip()

    same_answer = (
        jsonify(
            {
                "success": True,
                "message": "If that address has an account, a sign-in link is on its way.",
            }
        ),
        200,
    )

    if not email or not validate_email(email):
        return jsonify({"error": "Invalid email address"}), 400

    if not config.FEATURE_EMAIL_NOTIFICATIONS:
        # Saying so plainly beats accepting the request and silently sending
        # nothing, which looks identical to a lost email.
        return jsonify({"error": "Email sign-in is not enabled on this deployment."}), 503

    conn = None
    try:
        conn = get_db_connection()
        user = auth_repo.get_user_by_email(conn, email)
        if not user:
            return same_answer

        user_id, name = user[0], user[1]
        token = secrets.token_urlsafe(32)
        minutes = config.MAGIC_LINK_EXPIRY_MINUTES
        expires_at = datetime.utcnow() + timedelta(minutes=minutes)

        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO magic_link_tokens "
                "(user_id, email, token_hash, expires_at, requested_ip) "
                "VALUES (%s, %s, %s, %s, %s)",
                (user_id, email, _hash_magic_token(token), expires_at, request.remote_addr),
            )
        conn.commit()

        base = (config.FRONTEND_URL or request.host_url).rstrip("/")
        link = f"{base}/signin-link?token={token}"
        try:
            _send_magic_link_email(email, name, link, minutes)
        except Exception:
            # The row is already written; a send failure must not leak that
            # the address exists, so the answer does not change.
            logger.warning("Could not send a magic link to %s", email, exc_info=True)

        return same_answer

    except Exception:
        logger.error("Magic-link request failed", exc_info=True)
        if conn:
            conn.rollback()
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/auth/magic-link/consume", methods=["POST"])
@csrf_exempt
@limiter.limit("20 per hour")
def consume_magic_link():
    """Exchange a sign-in link for a session.

    Goes through `_issue_session`, the same gate as password sign-in, so a
    disabled or unapproved account cannot walk in through this door.

    The token is marked used **before** the session is issued and only if it
    was unused at that moment, so two simultaneous exchanges cannot both
    succeed: the UPDATE's own WHERE clause is the lock.
    """
    from datetime import datetime

    data = request.json or {}
    token = (data.get("token") or "").strip()
    if not token:
        return jsonify({"error": "Missing token"}), 400

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, user_id, expires_at, used_at FROM magic_link_tokens "
                "WHERE token_hash = %s",
                (_hash_magic_token(token),),
            )
            row = cur.fetchone()

        if row is None:
            return jsonify({"error": "That sign-in link is not valid."}), 400

        link_id, user_id, expires_at, used_at = row
        if used_at is not None:
            # Distinguished from "not valid" on purpose: a student who taps
            # the link twice should be told what happened, not accused of
            # something. It reveals nothing — you had to hold the token to
            # get this far.
            return jsonify({"error": "That sign-in link has already been used."}), 400
        if expires_at < datetime.utcnow():
            return jsonify({"error": "That sign-in link has expired."}), 400

        with conn.cursor() as cur:
            cur.execute(
                "UPDATE magic_link_tokens SET used_at = CURRENT_TIMESTAMP "
                "WHERE id = %s AND used_at IS NULL",
                (link_id,),
            )
            claimed = cur.rowcount
        conn.commit()

        if claimed == 0:
            return jsonify({"error": "That sign-in link has already been used."}), 400

        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, name, email, role, tenant_id FROM users WHERE user_id = %s",
                (user_id,),
            )
            user = cur.fetchone()
        if user is None:
            return jsonify({"error": "That sign-in link is not valid."}), 400

        return _issue_session(conn, user[0], user[1], user[2], user[3], user[4])

    except Exception:
        logger.error("Magic-link exchange failed", exc_info=True)
        if conn:
            conn.rollback()
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500
