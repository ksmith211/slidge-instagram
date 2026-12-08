from __future__ import annotations

INITIAL_INBOX_LIMIT = 20
INITIAL_INBOX_LIMIT__DOC = "Number of Instagram threads to fetch during initial sync."

INITIAL_THREAD_MESSAGE_LIMIT = 10
INITIAL_THREAD_MESSAGE_LIMIT__DOC = (
    "Number of recent messages requested alongside the initial inbox sync."
)

CONTACT_HISTORY_LIMIT = 20
CONTACT_HISTORY_LIMIT__DOC = (
    "How many recent DM messages to replay to XMPP when a contact is first added."
)

SEARCH_LIMIT = 10
SEARCH_LIMIT__DOC = "Maximum number of Instagram user search results returned to XMPP."

MQTT_KEEPALIVE = 60
MQTT_KEEPALIVE__DOC = "MQTT keepalive in seconds for the Instagram realtime connection."

FFMPEG_BINARY = "ffmpeg"
FFMPEG_BINARY__DOC = "ffmpeg binary used for video/audio conversion when required."

EXPERIMENTAL_EDITS = True
EXPERIMENTAL_EDITS__DOC = (
    "Use the best-effort Instagram edit path. This is based on reverse-engineered behavior."
)

META_BACKEND_BINARY = "instagram-backend"
META_BACKEND_BINARY__DOC = "Path to the experimental current Instagram protocol backend."
