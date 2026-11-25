"""
Users blueprint — profile, settings, password, delete, conversations, AI digest/memory,
preferences, practice progress.

Routes:
  GET/PUT  /api/users/profile
  GET/PUT  /api/users/settings
  PUT      /api/users/password
  DELETE   /api/users/delete
  GET/POST /api/users/conversations
  GET/PUT/DELETE /api/users/conversations/<id>
  GET/PUT  /api/users/ai-digest
  GET/PUT  /api/users/ai-memory
  GET/PUT  /api/users/preferences
  GET/PUT  /api/users/practice-progress
"""

import json
import logging
import time
from datetime import datetime

from flask import Blueprint, g, jsonify, request

import config
import core.cache as cache
import core.pagination as utils
import core.storage as storage
from core.audit import audit, audit_commit
from core.auth import (
    bump_user_token_version,
    hash_password,
    require_auth,
    validate_email,
    validate_fields,
    verify_password,
)
from core.database import get_db_connection
from core.extensions import csrf_exempt
from repositories import user_repository as user_repo

logger = logging.getLogger(__name__)
bp = Blueprint("users", __name__)


@bp.route("/api/users/profile", methods=["GET"])
@require_auth
@cache.cache_response(ttl=60, key_prefix="profile")
def get_profile():
    """Get user profile"""
    try:
        user_id = g.user_id
        conn = get_db_connection()

        result = user_repo.get_profile(conn, user_id)
        if not result:
            return jsonify({"error": "User not found"}), 404

        return (
            jsonify(
                {
                    "id": result[0],
                    "name": result[1],
                    "email": result[2],
                    "fullName": result[3],
                    "bio": result[4],
                    "profilePicture": result[5],
                }
            ),
            200,
        )

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/profile", methods=["PUT"])
@csrf_exempt
@require_auth
def update_profile():
    """Update user profile"""
    try:
        data = request.json or {}
        user_id = g.user_id
        full_name = data.get("fullName")
        email = data.get("email")
        bio = data.get("bio")
        profile_picture = data.get("profilePicture")

        errors = validate_fields(
            data,
            [
                ("fullName", False, config.MAX_NAME_LENGTH),
                ("email", False, config.MAX_EMAIL_LENGTH),
                ("bio", False, config.MAX_GENERIC_TEXT_LENGTH),
            ],
        )
        if errors:
            return jsonify({"error": errors[0]}), 400

        if email and not validate_email(email):
            return jsonify({"error": "Invalid email address"}), 400

        conn = get_db_connection()

        if email:
            user_repo.update_user_email(conn, user_id, email)
        if full_name:
            user_repo.update_user_name(conn, user_id, full_name)

        user_repo.upsert_profile(conn, user_id, full_name, bio, profile_picture)
        audit(conn, "UPDATE_PROFILE", resource_type="user", resource_id=user_id)
        conn.commit()

        cache.invalidate_cache(f"profile:{user_id}")
        return jsonify({"success": True}), 200

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/settings", methods=["GET"])
@require_auth
def get_settings():
    """Get user settings"""
    try:
        user_id = g.user_id
        conn = get_db_connection()

        result = user_repo.get_settings(conn, user_id)
        if not result:
            return jsonify({"emailNotifications": False}), 200

        return jsonify({"emailNotifications": result[0]}), 200

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/settings", methods=["PUT"])
@csrf_exempt
@require_auth
def update_settings():
    """Update user settings"""
    try:
        data = request.json
        user_id = g.user_id
        email_notifications = data.get("emailNotifications")
        email_notifications = (
            bool(email_notifications) if email_notifications is not None else False
        )

        conn = get_db_connection()
        user_repo.upsert_settings(conn, user_id, email_notifications)
        conn.commit()

        return jsonify({"success": True}), 200

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/password", methods=["PUT"])
@csrf_exempt
@require_auth
def update_password():
    """Update user password"""
    conn = None
    try:
        data = request.json or {}
        user_id = g.user_id
        current_password = data.get("currentPassword")
        new_password = data.get("newPassword")

        errors = validate_fields(
            data,
            [
                ("currentPassword", True, config.MAX_PASSWORD_LENGTH),
                ("newPassword", True, config.MAX_PASSWORD_LENGTH),
            ],
        )
        if errors:
            return jsonify({"error": errors[0]}), 400

        if new_password and len(new_password) < config.MIN_PASSWORD_LENGTH:
            return (
                jsonify(
                    {
                        "error": f"New password must be at least {config.MIN_PASSWORD_LENGTH} characters"
                    }
                ),
                400,
            )

        conn = get_db_connection()

        stored_hash = user_repo.get_password_hash(conn, user_id)
        if stored_hash is None:
            return jsonify({"error": "User not found"}), 404

        is_valid, _ = verify_password(current_password, stored_hash)
        if not is_valid:
            return jsonify({"error": "Current password is incorrect"}), 401

        new_hash = hash_password(new_password)
        user_repo.update_password_hash(conn, user_id, new_hash)
        # Revoke all outstanding JWTs (including this session) — the user must
        # re-authenticate with the new password.
        bump_user_token_version(conn, user_id)
        audit(conn, "UPDATE_PASSWORD", resource_type="user", resource_id=user_id)
        conn.commit()

        return jsonify({"success": True}), 200

    except Exception as e:
        if conn:
            conn.rollback()
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/export", methods=["GET"])
@require_auth
def export_my_data():
    """Export the authenticated user's own data as a JSON download (GDPR/FERPA).

    Best-effort per section: a section whose query fails is returned as null
    rather than failing the whole export.
    """
    import json as _json
    from flask import Response

    user_id = g.user_id
    conn = get_db_connection()
    data = {"exported_at": datetime.utcnow().isoformat() + "Z", "user_id": user_id}

    def _section(name, fn):
        try:
            data[name] = fn()
        except Exception as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.warning("export: section %s failed: %s", name, exc)
            data[name] = None

    def _rows(sql, params):
        cur = conn.cursor()
        cur.execute(sql, params)
        cols = [d[0] for d in cur.description]
        out = [dict(zip(cols, row)) for row in cur.fetchall()]
        cur.close()
        return out

    def _one(sql, params):
        rows = _rows(sql, params)
        return rows[0] if rows else {}

    _section(
        "account",
        lambda: _one(
            "SELECT user_id, name, email, role, account_status, created_at, last_login "
            "FROM users WHERE user_id = %s",
            (user_id,),
        ),
    )
    if not data.get("account"):
        return jsonify({"error": "User not found"}), 404

    _section("profile", lambda: _one("SELECT * FROM user_profiles WHERE user_id = %s", (user_id,)))
    _section("settings", lambda: _one("SELECT * FROM user_settings WHERE user_id = %s", (user_id,)))
    _section(
        "preferences",
        lambda: _one("SELECT * FROM user_preferences WHERE user_id = %s", (user_id,)),
    )
    _section(
        "ai_digest",
        lambda: _one("SELECT * FROM ai_agent_digest WHERE user_id = %s", (user_id,)),
    )
    _section(
        "ai_memory",
        lambda: _rows("SELECT * FROM ai_agent_memory WHERE user_id = %s", (user_id,)),
    )
    _section(
        "owned_classes",
        lambda: _rows(
            "SELECT class_id, name, description, created_at FROM classes WHERE professor_id = %s",
            (user_id,),
        ),
    )
    _section(
        "enrolled_classes",
        lambda: _rows(
            "SELECT c.class_id, c.name, ce.enrolled_at "
            "FROM class_enrollments ce JOIN classes c ON c.class_id = ce.class_id "
            "WHERE ce.student_id = %s",
            (user_id,),
        ),
    )
    _section(
        "exercise_attempts",
        lambda: _rows(
            "SELECT exercise_id, score, accuracy, time_spent, attempt_number, attempted_at "
            "FROM exercise_attempts WHERE user_id = %s ORDER BY attempted_at DESC LIMIT 1000",
            (user_id,),
        ),
    )
    _section(
        "practice_progress",
        lambda: _rows("SELECT * FROM practice_progress WHERE user_id = %s", (user_id,)),
    )
    _section(
        "conversations",
        lambda: _rows("SELECT * FROM conversations WHERE user_id = %s LIMIT 500", (user_id,)),
    )

    # FERPA: record the disclosure. This is a self-access (actor == subject),
    # but it is still a record of who exported education data and when.
    audit_commit(conn, "EXPORT_USER_DATA", resource_type="user", resource_id=user_id)

    payload = _json.dumps(data, indent=2, default=str)
    email = (data.get("account") or {}).get("email") or user_id
    safe_name = str(email).replace("@", "_").replace(".", "_")
    return Response(
        payload,
        mimetype="application/json",
        headers={"Content-Disposition": f'attachment; filename="analytiq_data_{safe_name}.json"'},
    )


@bp.route("/api/users/delete", methods=["DELETE"])
@csrf_exempt
@require_auth
def delete_user():
    """Delete the caller's own account, its rows and its stored files.

    Account deletion is destructive and cascades across every child table, so
    the caller re-proves who they are first (D-049). A password-backed account
    either supplies its current password or presents a token from a sign-in in
    the last ``ACCOUNT_DELETE_REAUTH_MINUTES`` — which is how a student who
    only ever signs in by magic link can delete without a password they may
    never have used. Only a real sign-in stamps ``auth_time``; a refreshed or
    impersonation token never counts as fresh. SSO/LTI-only accounts
    (password_hash IS NULL) have no password to check, so the valid session
    token is the only credential they have.

    Files go before rows (D-050). The student's photos and PDFs live in
    storage under ``students/<user_id>/``, outside the database, so the
    cascade cannot reach them. If they cannot be removed, nothing is deleted
    and the caller is told to try again: the other order would leave files no
    account owns and nobody can find, after telling the student they were gone.
    """
    conn = None
    try:
        user_id = g.user_id
        conn = get_db_connection()

        stored_hash = user_repo.get_password_hash(conn, user_id)
        data = request.get_json(silent=True) or {}
        password = data.get("password") or data.get("currentPassword")
        # A password that was typed is always checked, recent sign-in or not.
        # The window only stands in for a password that was left blank; it
        # must never turn a wrong one into a yes (caught by trying it in a
        # browser: a mistyped password deleted the account).
        if stored_hash and (password or not _signed_in_recently()):
            if not password:
                return jsonify({"error": "Password confirmation required"}), 400
            is_valid, _ = verify_password(password, stored_hash)
            if not is_valid:
                # 403, not 401. The caller IS signed in; they typed the wrong
                # password. Every client treats 401 as "session expired" — the
                # web app's authFetch refreshes and then signs the student out,
                # and a native app's request layer will do the same — so a
                # typo here used to end the session it was confirming.
                return jsonify({"error": "Password is incorrect"}), 403

        if not _delete_stored_files(user_id):
            return (
                jsonify(
                    {
                        "error": "We could not remove your uploaded files, so nothing "
                        "was deleted. Please try again in a minute."
                    }
                ),
                503,
            )

        user_repo.delete_user(conn, user_id)
        audit(conn, "DELETE_USER", resource_type="user", resource_id=user_id)
        conn.commit()

        return jsonify({"success": True}), 200

    except Exception as e:
        if conn:
            conn.rollback()
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


def _signed_in_recently():
    """True when this request's token comes from a sign-in within the window.

    An impersonating superadmin never qualifies: they did not prove they are
    this user, and deletion is the one action that cannot be undone.
    """
    if getattr(g, "impersonator_id", None):
        return False
    auth_time = getattr(g, "auth_time", None)
    if not isinstance(auth_time, (int, float)):
        return False
    age = time.time() - auth_time
    return 0 <= age <= config.ACCOUNT_DELETE_REAUTH_MINUTES * 60


def _delete_stored_files(user_id):
    """Remove the account's student files. True when it is safe to go on.

    ``delete_student_files`` returns the count removed, or -1 when listing
    the bucket failed. Storage that is not configured at all (local
    development, the unit tests) holds no files for anyone, so there is
    nothing to leave behind.
    """
    try:
        removed = storage.delete_student_files(user_id)
    except ValueError:
        logger.warning("Storage not configured; no student files to delete for %s", user_id)
        return True
    if removed < 0:
        logger.error("Account delete refused: student files for %s could not be listed", user_id)
        return False
    logger.info("Account delete: removed %d stored files for %s", removed, user_id)
    return True


@bp.route("/api/users/conversations", methods=["GET"])
@require_auth
def get_conversations():
    """Get all conversations for a user"""
    try:
        user_id = g.user_id
        archived = request.args.get("archived", "false").lower() == "true"
        limit, offset = utils.get_pagination_params(request.args)

        conn = get_db_connection()

        total_count = user_repo.count_conversations(conn, user_id, archived)
        rows = user_repo.get_conversations(conn, user_id, archived, limit, offset)

        conversations = [
            {
                "id": row[0],
                "title": row[1],
                "archived": row[2],
                "date": row[4].isoformat() if row[4] else row[3].isoformat(),
            }
            for row in rows
        ]

        response = utils.build_paginated_response(
            conversations, total_count, limit, offset, "conversations"
        )
        return jsonify(response), 200

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/conversations", methods=["POST"])
@csrf_exempt
@require_auth
def create_conversation():
    """Create a new conversation"""
    try:
        data = request.json
        user_id = g.user_id
        conversation_id = data.get("conversation_id") or str(int(datetime.now().timestamp() * 1000))
        title = data.get("title", "New Conversation")

        conn = get_db_connection()
        conv_id = user_repo.upsert_conversation(conn, conversation_id, user_id, title)
        conn.commit()

        return jsonify({"conversation_id": conv_id}), 201

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/conversations/<conversation_id>", methods=["GET"])
@csrf_exempt
@require_auth
def get_conversation(conversation_id):
    """Get a specific conversation with messages"""
    try:
        user_id = g.user_id
        conn = get_db_connection()

        conv = user_repo.get_conversation(conn, conversation_id, user_id)
        if not conv:
            return jsonify({"error": "Conversation not found"}), 404

        msg_rows = user_repo.get_conversation_messages(conn, conversation_id)
        messages = [{"role": row[0], "content": row[1], "order": row[2]} for row in msg_rows]

        return (
            jsonify(
                {
                    "id": conv[0],
                    "title": conv[1],
                    "archived": conv[2],
                    "date": conv[4].isoformat() if conv[4] else conv[3].isoformat(),
                    "messages": messages,
                }
            ),
            200,
        )

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/conversations/<conversation_id>", methods=["PUT"])
@csrf_exempt
@require_auth
def update_conversation(conversation_id):
    """Update conversation (title, archive status, etc)"""
    conn = None
    try:
        data = request.json
        user_id = g.user_id
        title = data.get("title")
        archived = data.get("archived")
        messages = data.get("messages", [])

        conn = get_db_connection()

        update_fields = []
        params = []
        if title is not None:
            update_fields.append("title = %s")
            params.append(title)
        if archived is not None:
            update_fields.append("archived = %s")
            params.append(archived)

        if update_fields:
            user_repo.update_conversation_fields(
                conn, conversation_id, user_id, update_fields, params
            )

        if messages:
            user_repo.replace_conversation_messages(conn, conversation_id, messages)

        conn.commit()
        return jsonify({"success": True}), 200

    except Exception as e:
        if conn:
            conn.rollback()
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/conversations/<conversation_id>/messages", methods=["POST"])
@csrf_exempt
@require_auth
def append_conversation_message(conversation_id):
    """Append a single message to a conversation (append-only, no full replace)."""
    conn = None
    try:
        data = request.json or {}
        user_id = g.user_id
        role = data.get("role")
        content = data.get("content")

        if role not in ("user", "model"):
            return jsonify({"error": "role must be 'user' or 'model'"}), 400
        if not content or not isinstance(content, str):
            return jsonify({"error": "content is required"}), 400
        if len(content) > 50000:
            return jsonify({"error": "Message content too large"}), 413

        conn = get_db_connection()

        conv = user_repo.get_conversation(conn, conversation_id, user_id)
        if not conv:
            return jsonify({"error": "Conversation not found"}), 404

        user_repo.append_conversation_message(conn, conversation_id, role, content)
        conn.commit()

        return jsonify({"success": True}), 201

    except Exception as e:
        if conn:
            conn.rollback()
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/conversations/<conversation_id>", methods=["DELETE"])
@csrf_exempt
@require_auth
def delete_conversation(conversation_id):
    """Delete (soft delete) a conversation"""
    try:
        user_id = g.user_id
        conn = get_db_connection()

        user_repo.soft_delete_conversation(conn, conversation_id, user_id)
        conn.commit()

        return jsonify({"success": True}), 200

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/ai-digest", methods=["GET"])
@require_auth
def get_ai_digest():
    """Get AI agent digest for user"""
    try:
        user_id = g.user_id
        conn = get_db_connection()

        result = user_repo.get_ai_digest(conn, user_id)
        if not result:
            return (
                jsonify(
                    {
                        "goal": "",
                        "constraints": [],
                        "decisions": [],
                        "current_state": [],
                        "open_questions": [],
                    }
                ),
                200,
            )

        def parse_array(value):
            if not value:
                return []
            try:
                parsed = json.loads(value)
                return parsed if isinstance(parsed, list) else []
            except (json.JSONDecodeError, TypeError):
                return [value] if value else []

        return (
            jsonify(
                {
                    "goal": result[0] or "",
                    "constraints": parse_array(result[1]),
                    "decisions": parse_array(result[2]),
                    "current_state": parse_array(result[3]),
                    "open_questions": parse_array(result[4]),
                }
            ),
            200,
        )

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/ai-digest", methods=["PUT"])
@csrf_exempt
@require_auth
def update_ai_digest():
    """Update AI agent digest"""
    try:
        data = request.json
        user_id = g.user_id
        digest = data.get("digest", {})

        def serialize_array(value):
            if isinstance(value, list):
                return json.dumps(value)
            if isinstance(value, str):
                try:
                    json.loads(value)
                    return value
                except json.JSONDecodeError:
                    return json.dumps([value] if value else [])
            return json.dumps([])

        conn = get_db_connection()
        user_repo.upsert_ai_digest(
            conn,
            user_id,
            digest.get("goal", ""),
            serialize_array(digest.get("constraints", [])),
            serialize_array(digest.get("decisions", [])),
            serialize_array(digest.get("current_state", [])),
            serialize_array(digest.get("open_questions", [])),
        )
        conn.commit()

        return jsonify({"success": True}), 200

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/ai-memory", methods=["GET"])
@require_auth
def get_ai_memory():
    """Get AI agent memory for user"""
    try:
        user_id = g.user_id
        conn = get_db_connection()

        memory = user_repo.get_ai_memory(conn, user_id)
        return jsonify({"memory": memory}), 200

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/ai-memory", methods=["PUT"])
@csrf_exempt
@require_auth
def update_ai_memory():
    """Update AI agent memory (replaces all)"""
    try:
        data = request.json
        user_id = g.user_id
        memory_items = data.get("memory", [])

        conn = get_db_connection()
        user_repo.replace_ai_memory(conn, user_id, memory_items)
        conn.commit()

        return jsonify({"success": True}), 200

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/preferences", methods=["GET"])
@csrf_exempt
@require_auth
def get_preferences():
    """Get user preferences"""
    try:
        user_id = g.user_id
        conn = get_db_connection()

        result = user_repo.get_preferences(conn, user_id)
        if not result:
            return (
                jsonify(
                    {
                        "currentLanguage": "python",
                        "geminiModel": "gemini-3.5-flash",
                        "aiProvider": "gemini",
                    }
                ),
                200,
            )

        return (
            jsonify(
                {
                    "currentLanguage": result[0] or "python",
                    "geminiModel": result[1] or "gemini-3.5-flash",
                    "aiProvider": result[2] or "gemini",
                }
            ),
            200,
        )

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/preferences", methods=["PUT"])
@csrf_exempt
@require_auth
def update_preferences():
    """Update user preferences"""
    conn = None
    try:
        data = request.json
        user_id = g.user_id
        current_language = data.get("currentLanguage")
        gemini_model = data.get("geminiModel")
        ai_provider = data.get("aiProvider")

        conn = get_db_connection()

        update_fields = []
        insert_fields = []
        insert_placeholders = []
        params_insert = [user_id]
        params_update = []

        if current_language is not None:
            insert_fields.append("current_language")
            insert_placeholders.append("%s")
            params_insert.append(current_language)
            update_fields.append("current_language = %s")
            params_update.append(current_language)

        if gemini_model is not None:
            insert_fields.append("gemini_model")
            insert_placeholders.append("%s")
            params_insert.append(gemini_model)
            update_fields.append("gemini_model = %s")
            params_update.append(gemini_model)

        if ai_provider is not None:
            insert_fields.append("ai_provider")
            insert_placeholders.append("%s")
            params_insert.append(ai_provider)
            update_fields.append("ai_provider = %s")
            params_update.append(ai_provider)

        if update_fields:
            user_repo.upsert_preferences(
                conn,
                user_id,
                insert_fields,
                insert_placeholders,
                params_insert,
                update_fields,
                params_update,
            )

        conn.commit()
        return jsonify({"success": True}), 200

    except Exception as e:
        if conn:
            conn.rollback()
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/practice-progress", methods=["GET"])
@require_auth
def get_practice_progress():
    """Get practice progress for user"""
    try:
        user_id = g.user_id
        exercise_id = request.args.get("exercise_id")

        conn = get_db_connection()

        if exercise_id:
            result = user_repo.get_practice_progress_single(conn, user_id, exercise_id)
            if result:
                return (
                    jsonify(
                        {
                            "exercise_id": result[0],
                            "exercise_title": result[1],
                            "best_score": result[2] or 0,
                            "best_accuracy": float(result[3]) if result[3] else 0,
                            "best_time": result[4],
                            "total_attempts": result[5] or 0,
                            "last_attempt_score": result[6] or 0,
                            "completed": result[7] or False,
                            "last_completed_at": result[8].isoformat() if result[8] else None,
                        }
                    ),
                    200,
                )
            else:
                return jsonify({}), 200
        else:
            rows = user_repo.get_practice_progress_all(conn, user_id)
            progress = [
                {
                    "exercise_id": row[0],
                    "exercise_title": row[1],
                    "best_score": row[2] or 0,
                    "best_accuracy": float(row[3]) if row[3] else 0,
                    "total_attempts": row[4] or 0,
                    "completed": row[5] or False,
                    "last_completed_at": row[6].isoformat() if row[6] else None,
                }
                for row in rows
            ]
            return jsonify(progress), 200

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500


@bp.route("/api/users/practice-progress", methods=["PUT"])
@csrf_exempt
@require_auth
def update_practice_progress():
    """Update practice progress"""
    try:
        data = request.json
        user_id = g.user_id
        exercise_id = data.get("exercise_id")

        if not exercise_id:
            return jsonify({"error": "Missing exercise_id"}), 400

        exercise_title = data.get("exercise_title", "")
        score = data.get("score", 0)
        accuracy = data.get("accuracy", 0)
        time_spent = data.get("time_spent", 0)
        progress_data = data.get("progress_data", {})

        if progress_data:
            exercise_title = progress_data.get("exercise_title", exercise_title)

        conn = get_db_connection()

        if not user_repo.user_exists(conn, user_id):
            return jsonify({"error": "User not found in database. Please sign up first."}), 404

        existing = user_repo.get_current_progress(conn, user_id, exercise_id)
        current_best_score = existing[0] if existing and existing[0] else 0
        current_attempts = existing[1] if existing and existing[1] else 0

        # SECURITY: the client-submitted score is NOT trusted as the source of
        # truth. Cap it to the maximum score the server actually graded (written
        # into exercise_attempts by /api/exercises/<id>/grade). Every scoring
        # flow calls /grade first, so honest clients are unaffected, while a
        # client that posts an inflated score is capped to the real grade.
        try:
            client_score = float(score)
        except (TypeError, ValueError):
            client_score = 0.0
        client_score = max(0.0, min(100.0, client_score))
        server_max = user_repo.get_max_attempt_score(conn, user_id, exercise_id)
        score = int(round(min(client_score, float(server_max)))) if server_max is not None else 0

        is_new_best = score > current_best_score
        new_best_score = max(score, current_best_score)

        try:
            accuracy = float(progress_data.get("accuracy", 0)) if progress_data else 0.0
        except (TypeError, ValueError):
            accuracy = 0.0
        accuracy = max(0.0, min(1.0, accuracy))
        time_spent_seconds = time_spent if time_spent else 0

        class_id = data.get("class_id")
        class_exercise_id = data.get("class_exercise_id") or exercise_id

        user_repo.upsert_practice_progress(
            conn,
            user_id,
            exercise_id,
            progress_data.get("exercise_title", exercise_id) if progress_data else exercise_id,
            new_best_score,
            accuracy,
            time_spent_seconds,
            current_attempts + 1,
            score,
            is_new_best,
            class_id,
            class_exercise_id,
        )

        user_repo.insert_exercise_attempt(
            conn,
            user_id,
            exercise_id,
            score,
            accuracy,
            time_spent_seconds,
            current_attempts + 1,
        )

        audit(
            conn,
            "EXERCISE_SUBMISSION",
            resource_type="exercise",
            resource_id=exercise_id,
            details={"score": score, "accuracy": accuracy, "is_new_best": is_new_best},
        )
        conn.commit()

        return (
            jsonify({"success": True, "is_new_best": is_new_best, "best_score": new_best_score}),
            200,
        )

    except Exception as e:
        logger.error("Unexpected error: %s", e, exc_info=True)
        return jsonify({"error": "An unexpected error occurred. Please try again."}), 500
