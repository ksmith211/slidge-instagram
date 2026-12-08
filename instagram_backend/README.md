# Experimental Instagram protocol adapter

This is an unfinished adapter around the Instagram client in mautrix-meta. The slidge
gateway can opt into it using browser cookies; the legacy Android path remains available.
It currently exposes cookie login, mailbox retrieval, and a few raw GraphQL
operations over newline-delimited JSON on stdin/stdout. The adapter also exposes
the upstream Android login step engine and session export and restore operations;
the caller is responsible for handling every returned step and persisting secrets.
The `connect` operation
also forwards raw realtime events over the same pipe. The operation parameters
and results use the upstream `slidetypes` JSON schemas; they are not yet a stable
interface. Do not use it as a standalone service or expose its pipes to other users.

The adapter needs Go 1.26 or newer. From this directory, run `go test ./...` or
`go build -o instagram-backend .`. The upstream version is pinned in `go.mod`.
Mautrix-meta and this adapter are licensed under AGPL-3.0-or-later.

Still needed for full gateway support: XMPP forms for native login
and challenge handling, persistent session and cookie updates, durable event processing and
reconnection, thread and message conversion, media, safe lifecycle management and
deployment integration. Event delivery to the pipe is not an acknowledgement that
slidge has processed or stored an event. An authenticated account is needed for
end-to-end verification.
