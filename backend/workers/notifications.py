"""At-least-once notification delivery worker.

The lease is committed before SMTP/Web Push I/O. A process crash after a provider
accepts a request and before we mark sent can therefore duplicate a notification;
this is the intentional recoverable at-least-once tradeoff.
"""

import html
import json
import logging
import re
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path
from threading import Event

import requests

from ..artist_follows import ALERT_GRACE_DAYS
from ..config import VAPID_PRIVATE_KEY_FILE
from ..health import job_result
from ..provider_limits import ProviderDeferred, limited_request
from ..notifications import (
    delivery_email,
    global_channels,
    notification_config,
    wants_availability,
)
from ..storage import db

POLL_INTERVAL = 10
LEASE_SECONDS = 90
MAX_ATTEMPTS = 6
WEB_PUSH_TTL_SECONDS = 86400
FAILURE_BACKOFF_INITIAL_SECONDS = 1
FAILURE_BACKOFF_MAX_SECONDS = 60
logger = logging.getLogger(__name__)
wake_requested = Event()


class NoRedirectSession(requests.Session):
    """Prevent a push provider endpoint from redirecting worker traffic."""

    def post(self, url, *args, **kwargs):
        kwargs["allow_redirects"] = False
        return limited_request("Web Push", super().post, url, *args, **kwargs)


def claim_due_delivery():
    now = time.time()
    token = secrets.token_urlsafe(24)
    master, email_enabled, push_enabled = global_channels()
    channels = tuple(channel for channel, enabled in (("email", master and email_enabled), ("web-push", master and push_enabled)) if enabled)
    if not channels:
        return None
    placeholders = ",".join("?" for _ in channels)
    with db() as connection:
        connection.execute("""UPDATE notification_deliveries SET status='dead', lease_token=NULL,
            lease_until=NULL, last_error='attempt limit reached', updated_at=?
            WHERE attempts >= ? AND ((status='pending' AND next_attempt_at <= ?)
            OR (status='leased' AND lease_until <= ?)) AND channel IN (""" + placeholders + ")", (now, MAX_ATTEMPTS, now, now, *channels))
        row = connection.execute("""SELECT d.id FROM notification_deliveries d
            WHERE d.attempts < ? AND ((d.status='pending' AND d.next_attempt_at <= ?)
               OR (d.status='leased' AND d.lease_until <= ?)
            ) AND d.channel IN (""" + placeholders + ") ORDER BY d.next_attempt_at, d.id LIMIT 1", (MAX_ATTEMPTS, now, now, *channels)).fetchone()
        if not row:
            return None
        cursor = connection.execute("""UPDATE notification_deliveries SET status='leased', lease_token=?,
            lease_until=?, attempts=attempts+1, updated_at=? WHERE id=? AND
            attempts < ? AND ((status='pending' AND next_attempt_at <= ?) OR (status='leased' AND lease_until <= ?))""",
            (token, now + LEASE_SECONDS, now, row["id"], MAX_ATTEMPTS, now, now))
        if not cursor.rowcount:
            return None
        return connection.execute("""SELECT d.*, e.release_mbid, e.artist_mbid, e.artist_name, e.release_title,
            e.event_type, e.requester_username, u.username FROM notification_deliveries d
            JOIN notification_events e ON e.id=d.event_id
            JOIN users u ON u.id=d.user_id
            WHERE d.id=?""", (row["id"],)).fetchone()


def _header_text(value, fallback):
    value = re.sub(r"[\r\n]+", " ", str(value or fallback)).strip()
    return value or fallback


def build_email_message(delivery, *, test=False):
    """Build the same safe multipart message used for test and real delivery."""
    config = notification_config().get("email") or {}
    release = _header_text(delivery["release_title"], "Music")
    artist = _header_text(delivery["artist_name"], "your requested artist")
    username = _header_text(delivery.get("username") if hasattr(delivery, "get") else delivery["username"], "there")
    event_type = (
        delivery.get("event_type", "availability")
        if hasattr(delivery, "get")
        else delivery["event_type"]
    )
    requester = _header_text(
        delivery.get("requester_username", "")
        if hasattr(delivery, "get")
        else delivery["requester_username"],
        "Someone",
    )
    base_url = str(notification_config().get("applicationUrl") or "").rstrip("/")
    path = f"/albums/{delivery['release_mbid']}"
    destination = f"{base_url}{path}" if base_url else path
    message = EmailMessage()
    if event_type == "request" and not test:
        subject = "New Music Request"
        eyebrow = "New request"
        summary = f"{requester} requested {release} by {artist}."
        intro = html.escape(summary)
    elif event_type == "followed-release" and not test:
        subject = "New Release"
        eyebrow = "New release"
        summary = f"{artist} released {release}."
        intro = html.escape(summary)
    else:
        subject = "Music Now Available"
        eyebrow = "Now available"
        summary = f"{release} by {artist} is now available in Melodarr."
        intro = "Great news — music you care about is now available in your library."
    message["Subject"] = f"{subject} - {release} by {artist}"
    message["From"] = formataddr((_header_text(config.get("senderName"), "Melodarr"), config["sender"]))
    message["To"] = delivery["email_target"]
    test_line = "This is a representative Melodarr test notification.\n" if test else ""
    message.set_content(f"{test_line}{summary}\n{destination}\n")
    artwork = f"https://coverartarchive.org/release-group/{html.escape(str(delivery['release_mbid']), quote=True)}/front-500"
    escaped_release = html.escape(release)
    escaped_artist = html.escape(artist)
    escaped_user = html.escape(username)
    escaped_destination = html.escape(destination, quote=True)
    test_copy = "<p style=\"margin:0 0 18px;color:#d9d2cf;font:14px/1.55 Arial,sans-serif\">This is a representative Melodarr test notification; it does not indicate that a request became available.</p>" if test else ""
    markup = f'''<!doctype html><html><body style="margin:0;padding:0;background:#16131b"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="width:100%;background:#16131b"><tr><td align="center" style="padding:32px 16px"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:640px;background:#241f2b;border-radius:20px;overflow:hidden"><tr><td align="center" style="padding:34px 28px 22px;background:#30293a"><img src="cid:melodarr-logo" width="96" height="96" alt="Melodarr" style="display:block;border:0;max-width:96px;height:auto"><div style="margin-top:12px;color:#fff7f2;font:700 30px/1 Arial,sans-serif;letter-spacing:-1px">Melodarr</div></td></tr><tr><td style="padding:32px 28px"><h1 style="margin:0 0 12px;color:#fff7f2;font:700 28px/1.2 Arial,sans-serif">Hi, {escaped_user}!</h1><p style="margin:0 0 22px;color:#d9d2cf;font:16px/1.55 Arial,sans-serif">{intro}</p>{test_copy}<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="width:100%;border:1px solid #51465d;border-radius:14px;background:#1d1923"><tr><td style="padding:20px;vertical-align:middle"><div style="color:#c4b6d8;font:700 12px/1.2 Arial,sans-serif;letter-spacing:1px;text-transform:uppercase">{eyebrow}</div><div style="margin-top:8px;color:#fff7f2;font:700 21px/1.25 Arial,sans-serif">{escaped_release}</div><div style="margin-top:5px;color:#d9d2cf;font:15px/1.4 Arial,sans-serif">{escaped_artist}</div></td><td width="132" style="padding:12px 12px 12px 0;vertical-align:middle"><img src="{artwork}" width="120" height="120" alt="Cover art for {escaped_release}" style="display:block;width:120px;height:120px;max-width:100%;border:0;border-radius:10px;background:#51465d;color:#fff7f2;font:12px Arial,sans-serif;object-fit:cover"></td></tr></table><table role="presentation" cellpadding="0" cellspacing="0" style="margin:26px auto 0"><tr><td align="center" bgcolor="#c7593a" style="border-radius:999px"><a href="{escaped_destination}" style="display:inline-block;padding:15px 28px;color:#fffaf7;font:700 16px Arial,sans-serif;text-decoration:none">Open in Melodarr</a></td></tr></table></td></tr></table></td></tr></table></body></html>'''
    message.add_alternative(markup, subtype="html")
    logo_path = Path(__file__).resolve().parents[2] / "frontend" / "icons" / "melodarr-180.png"
    try:
        logo = logo_path.read_bytes()
    except OSError:
        logo = b""
    if logo:
        message.get_payload()[-1].add_related(logo, maintype="image", subtype="png", cid="<melodarr-logo>", filename="melodarr-180.png")
    return message


def _email(delivery, *, test=False):
    return limited_request("SMTP", _send_email, delivery, test=test)


def _send_email(delivery, *, test=False):
    config = notification_config().get("email") or {}
    message = build_email_message(delivery, test=test)
    cls = smtplib.SMTP_SSL if config.get("encryption") == "tls" else smtplib.SMTP
    tls_context = ssl.create_default_context()
    with (cls(config["host"], int(config.get("port") or 587), timeout=20, context=tls_context)
          if cls is smtplib.SMTP_SSL else cls(config["host"], int(config.get("port") or 587), timeout=20)) as server:
        if config.get("encryption") == "starttls":
            server.starttls(context=tls_context)
        if config.get("username"):
            server.login(config["username"], config.get("password") or "")
        server.send_message(message)


def _push(delivery, *, test=False):
    if not delivery["push_endpoint"]:
        raise RuntimeError("Push delivery snapshot is missing")
    try:
        from pywebpush import WebPushException, webpush
    except ImportError as exc:
        raise RuntimeError("pywebpush is not installed") from exc
    config = notification_config().get("webPush") or {}
    event_type = delivery.get("event_type", "availability") if hasattr(delivery, "get") else delivery["event_type"]
    requester = _header_text(delivery.get("requester_username", "") if hasattr(delivery, "get") else delivery["requester_username"], "Someone")
    release = _header_text(delivery["release_title"], "Music")
    artist = _header_text(delivery["artist_name"], "Unknown Artist")
    if test:
        contents = {"title": "Test Notification", "body": "This is a test notification. No new music added.", "url": "/"}
    elif event_type == "request":
        contents = {"title": f"{release} by {artist}", "body": f"{requester} requested a new release group", "url": f"/albums/{delivery['release_mbid']}"}
    elif event_type == "followed-release":
        contents = {"title": f"{release} by {artist}", "body": "New music from an artist you follow", "url": f"/albums/{delivery['release_mbid']}"}
    else:
        contents = {"title": f"{release} by {artist}", "body": "This Release Group is now available", "url": f"/albums/{delivery['release_mbid']}"}
    payload = json.dumps(contents)
    session = NoRedirectSession()
    try:
        webpush({"endpoint": delivery["push_endpoint"], "keys": {"p256dh": delivery["push_p256dh"], "auth": delivery["push_auth"]}}, payload, vapid_private_key=VAPID_PRIVATE_KEY_FILE, vapid_claims={"sub": config["contact"]}, ttl=WEB_PUSH_TTL_SECONDS, requests_session=session, timeout=20)
    except WebPushException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status in {404, 410}:
            exc.expired_subscription = True
        raise
    finally:
        session.close()


def _channel_enabled(channel):
    master, email_enabled, push_enabled = global_channels()
    return master and (email_enabled if channel == "email" else push_enabled)


def pause_delivery(delivery, delay=0):
    with db() as connection:
        connection.execute("""UPDATE notification_deliveries SET status='pending', attempts=MAX(attempts-1, 0),
            lease_token=NULL, lease_until=NULL, next_attempt_at=?, updated_at=? WHERE id=? AND lease_token=?""",
            (time.time() + delay, time.time(), delivery["id"], delivery["lease_token"]))


def complete_delivery(delivery, *, error=None, expired_subscription=False):
    now = time.time()
    with db() as connection:
        if error is None:
            connection.execute("UPDATE notification_deliveries SET status='sent', lease_token=NULL, lease_until=NULL, last_error=NULL, updated_at=? WHERE id=? AND lease_token=?", (now, delivery["id"], delivery["lease_token"]))
            return
        terminal = expired_subscription or delivery["attempts"] >= MAX_ATTEMPTS
        delay = min(30 * (2 ** min(max(delivery["attempts"] - 1, 0), 6)), 3600)
        if isinstance(error, ProviderDeferred):
            delay = max(delay, error.retry_after)
        updated = connection.execute("""UPDATE notification_deliveries SET status=?, lease_token=NULL, lease_until=NULL,
            next_attempt_at=?, last_error=?, updated_at=? WHERE id=? AND lease_token=?""",
            ("dead" if terminal else "pending", now if terminal else now + delay, type(error).__name__[:120], now, delivery["id"], delivery["lease_token"]))
        if updated.rowcount and expired_subscription and delivery["subscription_id"]:
            # A device can renew its keys while the provider call is in flight.
            connection.execute("""
                DELETE FROM web_push_subscriptions
                WHERE id=? AND user_id=? AND endpoint=? AND p256dh=? AND auth=?
            """, (delivery["subscription_id"], delivery["user_id"], delivery["push_endpoint"],
                  delivery["push_p256dh"], delivery["push_auth"]))


def _recipient_eligible(connection, delivery, pref):
    if not pref["enabled"]:
        return False
    if delivery["channel"] == "email":
        if not delivery["email_target"] or delivery_email(pref) != delivery["email_target"]:
            return False
    elif not pref["web_push_enabled"] or not pref["matching_subscription"]:
        return False

    if delivery["event_type"] == "request":
        return pref["role"] == "admin" and pref["admin_request_notifications"]
    if delivery["event_type"] == "availability":
        return wants_availability(connection, pref, delivery["release_mbid"], delivery["artist_mbid"])
    if delivery["event_type"] != "followed-release" or not pref["followed_releases"]:
        return False
    # A collaboration can still qualify through another followed artist.
    return connection.execute("""
        SELECT 1 FROM artist_follows f
        JOIN followed_artist_releases r ON r.artist_mbid=f.artist_mbid
        WHERE f.user_id=? AND r.release_mbid=?
        AND r.earliest_date=r.available_date AND r.available_date BETWEEN date('now', ?) AND date('now')
        AND date(f.followed_at, 'unixepoch') <= r.release_date
        AND NOT EXISTS (
            SELECT 1 FROM notification_mutes m WHERE m.user_id=f.user_id
            AND ((m.kind='artist' AND lower(m.mbid)=f.artist_mbid) OR (m.kind='release-group' AND lower(m.mbid)=r.release_mbid))
        ) LIMIT 1
    """, (delivery["user_id"], delivery["release_mbid"], f"-{ALERT_GRACE_DAYS - 1} days")).fetchone() is not None


def _cancel_obsolete_delivery(delivery):
    """Check the lease and current opt-in together. Never retarget queued content."""
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        pref = connection.execute("""
            SELECT p.*, u.plex_email, u.role, s.id AS matching_subscription
            FROM notification_deliveries d
            JOIN users u ON u.id=d.user_id
            LEFT JOIN user_notification_preferences p ON p.user_id=d.user_id
            LEFT JOIN web_push_subscriptions s ON s.id=d.subscription_id AND s.user_id=d.user_id
                AND s.endpoint=d.push_endpoint AND s.p256dh=d.push_p256dh AND s.auth=d.push_auth
            WHERE d.id=? AND d.lease_token=? AND d.status='leased' AND d.lease_until>?
        """, (delivery["id"], delivery["lease_token"], time.time())).fetchone()
        if pref is None:
            return True  # Already removed, expired or reclaimed by another worker.
        if _recipient_eligible(connection, delivery, pref):
            return False
        connection.execute("""
            DELETE FROM notification_deliveries WHERE id=? AND lease_token=?
        """, (delivery["id"], delivery["lease_token"]))
        return True


def process_one():
    delivery = claim_due_delivery()
    if not delivery:
        return False
    if not _channel_enabled(delivery["channel"]):
        pause_delivery(delivery)
        return False
    if _cancel_obsolete_delivery(delivery):
        return True
    try:
        if delivery["channel"] == "email":
            _email(delivery)
        else:
            _push(delivery)
    except ProviderDeferred as exc:
        if exc.attempted:
            complete_delivery(delivery, error=exc)
        else:
            pause_delivery(delivery, delay=exc.retry_after)
        return False
    except Exception as exc:  # provider errors are intentionally reduced before persisting
        complete_delivery(delivery, error=exc, expired_subscription=bool(getattr(exc, "expired_subscription", False)))
    else:
        complete_delivery(delivery)
    return True


def run():
    failure_backoff = FAILURE_BACKOFF_INITIAL_SECONDS
    while True:
        try:
            while process_one():
                pass
        except Exception:
            job_result("notifications", failed=True, retry_after=failure_backoff)
            # Keep the sole delivery loop alive when claiming, settings reads,
            # or lease completion has a transient persistence failure. Do not
            # include exception details here: they can contain provider or
            # settings data that does not belong in logs.
            logger.warning(
                "Notification delivery worker pass failed; retrying after %s seconds",
                failure_backoff,
            )
            wake_requested.wait(failure_backoff)
            wake_requested.clear()
            failure_backoff = min(failure_backoff * 2, FAILURE_BACKOFF_MAX_SECONDS)
            continue
        job_result("notifications")
        failure_backoff = FAILURE_BACKOFF_INITIAL_SECONDS
        wake_requested.wait(POLL_INTERVAL)
        wake_requested.clear()
