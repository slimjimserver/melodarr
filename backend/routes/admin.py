"""Administrator-only user listing and account-management routes."""

import re
import sqlite3
import unicodedata

from flask import Blueprint, jsonify, request
from werkzeug.security import generate_password_hash

from ..request_progress import apply_request_progress, request_status_filter
from ..responses import api_error
from ..security import admin_required, current_user
from ..services import lastfm
from ..storage import (
    db,
    delete_recommendation_cache,
    get_lastfm_api_key,
)
from ..workers import recommendations as recommendation_worker
from .account import (
    _apply_history_metadata,
    _history_anime_links,
    _history_metadata,
    _needs_history_metadata,
    _profile_history_item,
    _profile_plex_index,
    _requested_page,
)

blueprint = Blueprint("admin", __name__)
USERNAME_PATTERN = re.compile(r"[A-Za-z0-9_.-]{3,32}")
REQUESTS_PAGE_SIZE = 100
EDITABLE_FIELDS = frozenset({
    "role",
    "localUsername",
    "password",
    "listenbrainzUsername",
    "lastfmUsername",
})
READ_ONLY_FIELDS = frozenset({
    "authProvider",
    "plexAvatar",
    "plexEmail",
    "plexId",
    "plexLinked",
    "plexUsername",
    "userType",
})
USER_LIST_QUERY = """
    SELECT
        users.id,
        users.username,
        users.role,
        users.plex_id,
        users.plex_username,
        users.plex_email,
        users.plex_avatar,
        users.listenbrainz_username,
        users.lastfm_username,
        users.created_at,
        COUNT(request_history.id) AS request_count
    FROM users
    LEFT JOIN request_history ON request_history.user_id = users.id
"""
REQUEST_HISTORY_FIELDS = (
    "kind",
    "mbid",
    "name",
    "artist_name",
    "release_type",
    "release_date",
    "anime_slug",
    "anime_name",
    "theme_id",
    "theme_label",
    "song_id",
    "song_title",
    "created_at",
)


def _user_payload(row):
    """Return the admin-list representation without account secrets."""
    is_plex_user = bool(row["plex_id"])
    return {
        "id": row["id"],
        "username": (
            row["plex_username"] or row["username"]
            if is_plex_user
            else row["username"]
        ),
        "localUsername": row["username"],
        "requestCount": row["request_count"],
        "userType": "plex" if is_plex_user else "local",
        "role": row["role"],
        "joinedAt": row["created_at"],
        "plexUsername": row["plex_username"] or "",
        "plexEmail": row["plex_email"] or "",
        "plexAvatar": row["plex_avatar"] or "",
        "listenbrainzUsername": row["listenbrainz_username"] or "",
        "lastfmUsername": row["lastfm_username"] or "",
        "lastfmConfigured": bool(
            row["lastfm_username"] and get_lastfm_api_key()
        ),
    }


def _get_user(connection, user_id):
    return connection.execute(
        USER_LIST_QUERY
        + """
        WHERE users.id = ?
        GROUP BY users.id
        """,
        (user_id,),
    ).fetchone()


def _requester_name(row):
    if row["source"] == "automation":
        return "Automation API"
    if row["plex_id"] and row["plex_username"]:
        return row["plex_username"]
    return row["local_username"]


def _requester_payload(row):
    """Describe a real account or the explicit automation origin."""
    if row["source"] == "automation":
        return {
            "id": None,
            "username": _requester_name(row),
            "userType": "automation",
        }
    is_plex_user = bool(row["plex_id"])
    return {
        "id": row["user_id"],
        "username": _requester_name(row),
        "localUsername": row["local_username"],
        "userType": "plex" if is_plex_user else "local",
        "role": row["role"],
        "plexUsername": row["plex_username"] or "",
        "plexEmail": row["plex_email"] or "",
        "plexAvatar": row["plex_avatar"] or "",
    }


@blueprint.get("/api/admin/users")
@admin_required
def users():
    with db() as connection:
        rows = connection.execute(
            USER_LIST_QUERY
            + """
            GROUP BY users.id
            ORDER BY users.created_at, users.id
            """
        ).fetchall()
    return jsonify({"users": [_user_payload(row) for row in rows]})


def _admin_search_key(text):
    """Preserve punctuation and match the admin UI's accent-insensitive search."""
    return re.sub(r"[\u0300-\u036f]", "", unicodedata.normalize("NFKD", text)).lower().strip()


def _matching_request_page(cursor, query, offset, plex_index):
    """Search the same fields the cards display, retaining just one matching page.

    Legacy rows can get their artist, type and date from the metadata cache or
    Plex. Scan in bounded batches so those fields are searchable too, without
    fetching lifecycle data or anime links for the entire history.
    """
    rows = []
    total = 0
    while batch := cursor.fetchmany(400):
        metadata = _history_metadata(batch, allow_expired=False)
        for row in batch:
            if _needs_history_metadata(row):
                row = dict(row)
                _apply_history_metadata(row, plex_index, metadata_cache=metadata)
            fields = (
                row["name"], row["artist_name"], row["release_type"], row["release_date"],
                _requester_name(row), row["local_username"], row["plex_email"],
            )
            if query not in _admin_search_key(" ".join(str(value) for value in fields if value)):
                continue
            if offset <= total < offset + REQUESTS_PAGE_SIZE:
                rows.append(row)
            total += 1
    return rows, total


def _request_page(page, query, kind, plex_index, status, availability):
    offset = (page - 1) * REQUESTS_PAGE_SIZE
    filters = []
    parameters = {"kind": kind, "limit": REQUESTS_PAGE_SIZE, "offset": offset}
    if kind != "all":
        filters.append("kind = :kind")
    if status != "all":
        filters.append("request_history_available(kind, mbid) = :available")
        parameters["available"] = int(status == "available")
    where = " WHERE " + " AND ".join(filters) if filters else ""
    sql = f"""
        WITH request_events AS (
            SELECT
                id AS request_id, 'user' AS source, user_id,
                kind, mbid, name, artist_name, release_type, release_date,
                anime_slug, anime_name, theme_id, theme_label,
                song_id, song_title, created_at
            FROM request_history{where}
            UNION ALL
            SELECT
                id AS request_id, source, user_id,
                kind, mbid, name, artist_name, release_type, release_date,
                NULL, NULL, NULL, NULL, NULL, NULL, created_at
            FROM automation_request_history{where}
        )
        SELECT
            request_events.*,
            users.username AS local_username,
            users.role,
            users.plex_id,
            users.plex_username,
            users.plex_email,
            users.plex_avatar
        FROM request_events
        LEFT JOIN users ON users.id = request_events.user_id
        WHERE request_events.source = 'automation' OR users.id IS NOT NULL
        ORDER BY request_events.created_at DESC,
                 request_events.request_id DESC, request_events.source DESC
    """

    with db() as connection:
        if status != "all":
            connection.create_function("request_history_available", 2, availability, deterministic=True)
        if query:
            return _matching_request_page(connection.execute(sql, parameters), query, offset, plex_index)

        # Keep ordinary browsing on the fast SQL pagination path. The count
        # and page should see the same snapshot if another request arrives.
        connection.execute("BEGIN")
        total = connection.execute(
            f"SELECT (SELECT COUNT(*) FROM request_history{where}) + "
            f"(SELECT COUNT(*) FROM automation_request_history{where}) AS total",
            parameters,
        ).fetchone()["total"]
        rows = connection.execute(sql + " LIMIT :limit OFFSET :offset", parameters).fetchall()
        return rows, total


@blueprint.get("/api/admin/requests")
@admin_required
def requests():
    """Return a combined page of user history and automation audit events."""
    page = _requested_page()
    if page is None:
        return api_error("Page must be a positive integer.")
    query = request.args.get("q", "").strip()
    if len(query) > 500:
        return api_error("Search must be 500 characters or fewer.")
    query = _admin_search_key(query)
    kind = request.args.get("kind", "all")
    if kind not in {"all", "artist", "release-group"}:
        return api_error("Kind must be all, artist, or release-group.")
    status = request.args.get("status", "all")
    if status not in {"all", "requested", "available"}:
        return api_error("Status must be all, requested, or available.")

    plex_index = _profile_plex_index()
    availability, snapshots = request_status_filter(status, plex_index)
    rows, total = _request_page(page, query, kind, plex_index, status, availability)
    lifecycle_rows = [
        {
            "id": (
                f"automation:{row['request_id']}"
                if row["source"] == "automation" else row["request_id"]
            ),
            "source": row["source"],
            **{field: row[field] for field in REQUEST_HISTORY_FIELDS},
        }
        for row in rows
    ]
    apply_request_progress(lifecycle_rows, plex_index, snapshots=snapshots, admin=True)
    anime_link_cache = _history_anime_links(lifecycle_rows)
    metadata_cache = {} if query else _history_metadata(lifecycle_rows, allow_expired=False)
    payload = []
    for row, lifecycle_row in zip(rows, lifecycle_rows):
        history_item = _profile_history_item(
            lifecycle_row,
            plex_index,
            anime_link_cache,
            metadata_cache=metadata_cache,
        )
        history_item["requester"] = _requester_payload(row)
        payload.append(history_item)
    response = jsonify({
        "requests": payload,
        "pagination": {
            "page": page,
            "pageSize": REQUESTS_PAGE_SIZE,
            "total": total,
            "totalPages": (
                (total + REQUESTS_PAGE_SIZE - 1) // REQUESTS_PAGE_SIZE
            ),
        },
    })
    response.cache_control.no_store = True
    return response


@blueprint.patch("/api/admin/users/<int:user_id>")
@admin_required
def update_user(user_id):
    values = request.get_json(silent=True)
    if not isinstance(values, dict):
        return api_error("Enter the user settings to save.")

    read_only_fields = sorted(READ_ONLY_FIELDS.intersection(values))
    if read_only_fields:
        return api_error(
            f"{read_only_fields[0]} is managed by Plex and cannot be changed."
        )
    unknown_fields = sorted(set(values).difference(EDITABLE_FIELDS))
    if unknown_fields:
        return api_error(f"Unknown user setting: {unknown_fields[0]}.")

    role = values.get("role")
    if role is not None and role not in {"admin", "user"}:
        return api_error("Role must be either admin or user.")

    local_username = values.get("localUsername")
    if local_username is not None:
        if not isinstance(local_username, str):
            return api_error("Local username must be text.")
        local_username = local_username.strip()
        if not USERNAME_PATTERN.fullmatch(local_username):
            return api_error(
                "Username must be 3–32 characters using letters, numbers, "
                "dots, underscores, or hyphens."
            )

    password = values.get("password")
    if password is not None and not isinstance(password, str):
        return api_error("Password must be text.")
    if password and len(password) < 12:
        return api_error("Password must be at least 12 characters.")

    recommendation_fields = (
        "listenbrainzUsername",
        "lastfmUsername",
    )
    for field in recommendation_fields:
        if field in values and values[field] is not None and not isinstance(
            values[field], str
        ):
            return api_error(f"{field} must be text.")

    recommendation_inputs_changed = False
    try:
        with db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if not existing:
                return api_error("User not found.", 404)

            if role == "user" and existing["role"] == "admin":
                if existing["id"] == current_user()["id"]:
                    return api_error(
                        "Administrators cannot change their own role.", 409
                    )
                admin_count = connection.execute(
                    "SELECT COUNT(*) FROM users WHERE role = 'admin'"
                ).fetchone()[0]
                if admin_count <= 1:
                    return api_error(
                        "The final administrator cannot be demoted.", 409
                    )

            updates = []
            parameters = []
            if role is not None and role != existing["role"]:
                updates.append("role = ?")
                parameters.append(role)
            if (
                local_username is not None
                and local_username != existing["username"]
            ):
                updates.append("username = ?")
                parameters.append(local_username)
            # A blank password intentionally preserves the existing hash.
            if password:
                updates.append("password_hash = ?")
                parameters.append(generate_password_hash(password))

            if "listenbrainzUsername" in values:
                listenbrainz_username = (
                    str(values["listenbrainzUsername"] or "").strip() or None
                )
                if listenbrainz_username != existing["listenbrainz_username"]:
                    updates.append("listenbrainz_username = ?")
                    parameters.append(listenbrainz_username)
                    recommendation_inputs_changed = True

            if "lastfmUsername" in values:
                lastfm_username = (
                    str(values["lastfmUsername"] or "").strip() or None
                )
                if lastfm_username != existing["lastfm_username"]:
                    # Clear the old private provider scope before committing
                    # the identity change. If cache deletion fails, the main
                    # transaction rolls back and a retry still knows which
                    # Last.fm scope must be removed.
                    lastfm.clear_user_cache(existing["lastfm_username"])
                    updates.extend([
                        "lastfm_username = ?",
                        "lastfm_api_key = NULL",
                    ])
                    parameters.append(lastfm_username)
                    recommendation_inputs_changed = True

            if updates:
                connection.execute(
                    f"UPDATE users SET {', '.join(updates)} WHERE id = ?",
                    (*parameters, user_id),
                )
            updated = _get_user(connection, user_id)
    except sqlite3.IntegrityError:
        return api_error("That username is already registered.", 409)

    if recommendation_inputs_changed:
        delete_recommendation_cache(user_id)
        recommendation_worker.request_refresh()

    return jsonify({
        "message": "User settings saved.",
        "user": _user_payload(updated),
    })


@blueprint.delete("/api/admin/users/<int:user_id>")
@admin_required
def delete_user(user_id):
    """Permanently remove an account and its user-owned data."""
    with db() as connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            "SELECT id, role, lastfm_username FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
        if not existing:
            return api_error("User not found.", 404)
        if existing["id"] == current_user()["id"]:
            return api_error(
                "Administrators cannot delete their own account.", 409
            )
        if existing["role"] == "admin":
            admin_count = connection.execute(
                "SELECT COUNT(*) FROM users WHERE role = 'admin'"
            ).fetchone()[0]
            if admin_count <= 1:
                return api_error(
                    "The final administrator cannot be deleted.", 409
                )

        # The external-response cache lives in a separate SQLite database and
        # has no foreign key to users. Remove its private scope before deleting
        # the durable account so failures cannot orphan listening-derived data.
        lastfm.clear_user_cache(existing["lastfm_username"])

        # The schema predates SQLite foreign-key cascades. Delete every
        # user-owned row explicitly so removal cannot leave orphaned account
        # data or background work behind on upgraded installations.
        connection.execute(
            "DELETE FROM plex_auth_flows WHERE user_id = ?", (user_id,)
        )
        connection.execute(
            "DELETE FROM pending_lidarr_search_requesters WHERE user_id = ?",
            (user_id,),
        )
        connection.execute(
            "DELETE FROM pending_lidarr_searches "
            "WHERE NOT EXISTS ("
            "SELECT 1 FROM pending_lidarr_search_requesters AS requesters "
            "WHERE requesters.job_id = pending_lidarr_searches.id)"
        )
        connection.execute(
            "DELETE FROM recommendation_cache WHERE user_id = ?", (user_id,)
        )
        connection.execute(
            "DELETE FROM plex_listens WHERE user_id = ?", (user_id,)
        )
        connection.execute(
            "DELETE FROM request_history WHERE user_id = ?", (user_id,)
        )
        connection.execute(
            "DELETE FROM account_invitations WHERE created_by = ?", (user_id,)
        )
        connection.execute("DELETE FROM users WHERE id = ?", (user_id,))

    return jsonify({"message": "User deleted."})
