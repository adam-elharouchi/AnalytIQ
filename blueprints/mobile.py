"""
Mobile blueprint — what a native app needs from the server that a browser
does not (N1, docs/NATIVE_APP_PLAN.md).

Routes (no auth required):
  GET  /api/v1/app/config                      minimum supported version, store links
  GET  /.well-known/apple-app-site-association iOS universal links
  GET  /.well-known/assetlinks.json            Android App Links

And one app-wide hook: a request carrying X-AnalytIQ-App-Version below
APP_MIN_VERSION is answered 426 before it reaches any route (D-051).
"""

import logging
import re

from flask import Blueprint, jsonify, request

import config

logger = logging.getLogger(__name__)
bp = Blueprint("mobile", __name__)

VERSION_HEADER = "X-AnalytIQ-App-Version"
PLATFORM_HEADER = "X-AnalytIQ-Platform"

# Paths a link in an email may point at, which the app should open rather
# than the browser. /signin-link is the magic link; /reset-password (and the
# .html form the reset email still uses) is the password reset (D-053).
UNIVERSAL_LINK_PATHS = ["/signin-link*", "/reset-password*", "/reset-password.html*"]

_VERSION_RE = re.compile(r"^\d+(\.\d+){0,2}$")


def parse_version(value):
    """'1.4.2' -> (1, 4, 2). None for anything that is not a plain version.

    Padded to three parts so '1.4' and '1.4.0' compare equal.
    """
    value = (value or "").strip()
    if not _VERSION_RE.match(value):
        return None
    parts = [int(p) for p in value.split(".")]
    return tuple(parts + [0] * (3 - len(parts)))


def _store_url(platform):
    if platform == "ios":
        return config.APP_STORE_URL_IOS or None
    if platform == "android":
        return config.APP_STORE_URL_ANDROID or None
    return None


@bp.before_app_request
def refuse_unsupported_app_versions():
    """426 for a native build older than APP_MIN_VERSION.

    Only a request that names its version is ever refused, and only browsers
    omit it, so neither the web app nor the professor platform can be
    affected. A malformed version is let through and logged: refusing it
    would lock out a build over a typo in its own header, which no server
    change could then undo.

    The config endpoint and health check stay reachable, so an old build can
    still find out *why* it is being refused.
    """
    sent = request.headers.get(VERSION_HEADER)
    if not sent or not config.APP_MIN_VERSION:
        return None
    if request.path in ("/api/v1/app/config", "/api/app/config") or request.path.startswith(
        "/api/health"
    ):
        return None
    minimum = parse_version(config.APP_MIN_VERSION)
    version = parse_version(sent)
    if minimum is None or version is None:
        logger.warning("Unparseable app version: sent=%r minimum=%r", sent, config.APP_MIN_VERSION)
        return None
    if version >= minimum:
        return None
    platform = (request.headers.get(PLATFORM_HEADER) or "").lower()
    return (
        jsonify(
            {
                "error": "This version of AnalytIQ is no longer supported. Please update the app.",
                "code": "update_required",
                "min_version": config.APP_MIN_VERSION,
                "store_url": _store_url(platform),
            }
        ),
        426,
    )


@bp.route("/api/v1/app/config", methods=["GET"])
def app_config():
    """What a native app asks on launch: is this build still supported?

    Public, because the answer has to reach a build too old to sign in.
    Holds nothing secret and nothing about any user.
    """
    return jsonify(
        {
            "api_version": "v1",
            "min_version": config.APP_MIN_VERSION or None,
            "store_urls": {
                "ios": config.APP_STORE_URL_IOS or None,
                "android": config.APP_STORE_URL_ANDROID or None,
            },
        }
    )


def _not_configured():
    # A real 404 rather than falling through to the frontend catch-all, which
    # answers any unknown path with the student app's HTML and a 200 — and an
    # HTML page at this address is exactly what iOS must not be handed.
    return jsonify({"error": "Not configured"}), 404


@bp.route("/.well-known/apple-app-site-association", methods=["GET"])
def apple_app_site_association():
    """iOS fetches this (through Apple's CDN) to decide which links open the app.

    Must be JSON, served directly with no redirect, at exactly this path.
    """
    if not (config.APPLE_TEAM_ID and config.IOS_BUNDLE_ID):
        return _not_configured()
    app_id = f"{config.APPLE_TEAM_ID}.{config.IOS_BUNDLE_ID}"
    resp = jsonify(
        {
            "applinks": {
                "details": [
                    {
                        "appIDs": [app_id],
                        "components": [{"/": path} for path in UNIVERSAL_LINK_PATHS],
                    }
                ]
            },
            # Lets iOS offer the saved password for myanalytiq.com in the app.
            "webcredentials": {"apps": [app_id]},
        }
    )
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@bp.route("/.well-known/assetlinks.json", methods=["GET"])
def android_asset_links():
    """Android's equivalent: which signed app may open myanalytiq.com links."""
    if not (config.ANDROID_PACKAGE_NAME and config.ANDROID_SHA256_CERT_FINGERPRINTS):
        return _not_configured()
    resp = jsonify(
        [
            {
                "relation": [
                    "delegate_permission/common.handle_all_urls",
                    "delegate_permission/common.get_login_creds",
                ],
                "target": {
                    "namespace": "android_app",
                    "package_name": config.ANDROID_PACKAGE_NAME,
                    "sha256_cert_fingerprints": config.ANDROID_SHA256_CERT_FINGERPRINTS,
                },
            }
        ]
    )
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp
