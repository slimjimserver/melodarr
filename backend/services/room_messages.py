"""Public Rooms vocabulary. Unknown exception or stored text must never leave the server."""

from .plex_rooms import NO_ACTIVE_PLAYBACK

ROOM_FAILED = "The Room request could not be completed. Retry shortly."
QUEUE_FAILED = "The Plex queue request could not be completed. Retry shortly."
SYNC_FAILED = "Room synchronization failed. Retry shortly."
SYNC_BUSY = "Room synchronization is busy. Retry shortly."

# Return only reviewed constants (never the candidate, even when it matches).
# Adding a new exception message does not implicitly make it public.
QUEUE_MESSAGES = (
    NO_ACTIVE_PLAYBACK,
    "An interrupted Plex addition is ambiguous. Inspect the selected Plex player and restart the Room.",
    "Configure Plex Media Server before starting a Room.",
    "Link your Plex account in Account settings before starting a Room.",
    "Multiple active Plex music sessions found. Stop playback on your other players and retry.",
    "Playback or Up Next changed during the queue update. Room intent is saved; retry shortly.",
    "Plex Media Server could not be identified. Check its configuration and retry.",
    "Plex did not confirm Room queue initialization. Room intent is saved; retry synchronization.",
    "Plex did not confirm the Room queue order. Room intent is saved; retry shortly.",
    "Plex did not confirm the new queue entry. Room intent is saved; retry shortly.",
    "Plex music playback changed during startup. Retry the Room handoff.",
    "Plex music playback changed while observing its queue. Retry shortly.",
    "Plex music playback could not be resolved. Keep the selected Plex player playing and retry shortly.",
    "Plex music playback is no longer active. Resume it on the Room's original device and retry.",
    "Plex playback advanced during startup. Retry the Room handoff.",
    "Plex playback advanced while its queue was loading. Retry shortly.",
    "Plex queue synchronization failed. Room intent is saved; retry shortly.",
    "Plex returned an ambiguous or different queue. Retry shortly.",
    "Plex returned an incomplete queue. Use a smaller Plex music queue and retry.",
    "Plex returned an unplayable queue item. Retry shortly.",
    "Plex returned invalid playback sessions. Retry shortly.",
    "Room queue item identities are ambiguous. Restart the Room.",
    "The configured Plex server changed. End this Room before starting another.",
    "The live protected queue changed during the addition. Room intent is saved; retry shortly.",
    "The live protected queue changed. Room intent is saved; retry shortly.",
    "The playing item could not be found. Keep Plex music playback active and retry.",
    "The recording's selected Plex music library could not be resolved.",
    "The selected Plex player switched queues. End this Room and start another while playback is active.",
    "This Room's Plex music playback is no longer active. Resume playback on its original player and retry.",
)
SYNC_MESSAGES = (*QUEUE_MESSAGES, SYNC_FAILED, SYNC_BUSY)

ROOM_MESSAGES = (
    *SYNC_MESSAGES,
    "Add at least one more song to the Plex player's Up Next, then retry starting your Room.",
    "Artwork unavailable.",
    "Choose a track from the Room search results.",
    "Choose a track from this Room's recent search results.",
    "Choose an active Plex music player.",
    "Could not allocate a Room code. Retry starting the Room.",
    "Cross-origin Room requests are not allowed.",
    "Guest names must be text of 60 characters or fewer.",
    "Invalid Room request fields.",
    "Invalid Room request origin.",
    "Invalid or missing CSRF token.",
    "Invalid or missing Room CSRF token.",
    "Join this Room before using it.",
    "Only an upcoming entry in this Room can be removed.",
    "Only this Room's host can do that.",
    "Only this Room's host can end it.",
    "Only this Room's host can manage its queue.",
    "Plex playback advanced during startup. Retry starting the Room.",
    "Provide the upcoming Room entry IDs.",
    "Realtime connections are busy. Retry shortly.",
    "Reorder exactly the upcoming Room entry IDs.",
    "Room invitations are unavailable. Restore the persistent server key.",
    "Room not found or unavailable.",
    "Room requests require JSON and the Room request header.",
    "Search for tracks using 2 to 200 characters.",
    "The Room changed. Reload its queue and retry.",
    "The Room queue is full. Ask the host to remove an upcoming entry.",
    "This Plex copy changed. Search for the track again.",
    "This Room has ended.",
    "This Room has reached its guest limit.",
    "This host or Plex queue already has an active Room. Reload Rooms.",
    "Too many Room requests. Retry in a minute.",
    "Up Next is locked. Room edits must stay after it.",
    "Use a valid invite link from the Room host to join.",
    "You already have an active Room.",
)


def public_sync_error(value):
    """Normalize both new failures and legacy database rows before exposing them."""
    if value is None:
        return None
    return next((message for message in SYNC_MESSAGES if value == message), SYNC_FAILED)
