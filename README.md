# slidge-instagram

`slidge-instagram` is a slidge/XMPP bridge for Instagram DMs built on top of slidge and `mauigpapi` from `mautrix-instagram`.

It is designed for local testing first:

- Dockerized bridge image
- Local Prosody test server
- Works with Gajim on the same machine
- Instagram login through XMPP registration
- 2FA and checkpoint follow-up through ad-hoc/chat commands
- Helm chart for Kubernetes deployment behind `ingress-nginx`

## Current Scope

An **experimental** current-protocol path is available through the optional `cookies`
registration field. Provide a JSON object containing `sessionid`, `csrftoken`, and
`ds_user_id` from an Instagram web session; `mid` and `ig_did` may also be provided.
These cookies grant access to the account and are stored in the bridge database.
The Docker image builds the required `instagram-backend` executable. For local use,
build it with `cd instagram_backend && go build -o instagram-backend .` and place it
on `PATH`, or set the slidge `META_BACKEND_BINARY` configuration value.

This path currently supports initial inbox metadata, limited recent history, text,
outgoing edits, retractions, reactions, typing, and some incoming realtime events.
Incoming attachments are supported when Instagram provides a direct media URL.
The transport also attempts outgoing uploads up to 16 MiB and read receipts for messages
seen during the current session. Recent history is paginated up to the configured
limit; incoming read receipts also depend on the message being in the current session's
cache. Processed realtime batches now have persisted sequence checkpoints, but
automatic recovery from an expired checkpoint is not yet supported. Select the
experimental Android login method and run `instagram-login` for supported native
sign-in steps. Image challenges are included in the form as data URIs and require
client support; other interactive challenges may require browser cookies. None of
these new paths has been tested against a live Instagram account.

This bridge targets the same core user-facing features people normally expect from an Instagram DM bridge:

- 1:1 DMs
- Group DMs
- Text messages
- Message media
- Reactions
- Read receipts
- Redactions
- Typing notifications
- Best-effort message editing

Presence is intentionally minimal. Instagram presence is not treated as authoritative here.

## Quick Start

1. Build and start the local stack:

   ```bash
   docker compose up --build
   ```

2. In Gajim, add the local test account:

   - JID: `test@localhost`
   - Password: `password`
   - Server: `localhost`
   - Port: `5222`

3. If Gajim warns about the self-signed `localhost` certificate, either trust it in Gajim or export it first:

   ```bash
   docker compose cp prosody:/etc/prosody/certs/localhost.crt ./persistent/localhost.crt
   ```

4. In Gajim, browse services and open `slidge.localhost`.

5. Register the gateway with your Instagram credentials:

   - `username`
   - `password`
   - optional `two_factor_code`
   - optional `two_factor_method` (`totp` or `sms`)

If your account does not use 2FA or SMS verification, leave the 2FA fields empty. The bridge will
attempt a normal username/password login first and only ask for more input if Instagram demands it.

6. If Instagram asks for more verification after registration:

   - Run the `2fa` command to submit a TOTP or SMS code.
   - Run the `challenge-code` command for checkpoint/challenge flows.
   - If Instagram wants an in-app approval or suspicious-login confirmation instead of a code,
     approve it in Instagram first, then run `challenge-code` with the code left blank to retry.
   - Run `sync-instagram` if you want to force a fresh inbox sync.

After login, your Instagram 1:1 chats should appear as roster contacts and group DMs should appear as bookmarked MUCs.
When a DM contact is first added to your roster, the bridge replays a recent slice of chat history
and publishes the contact avatar so clients like Gajim can show their profile picture.

## Local Test Matrix

To verify the bridge against your Instagram account in Gajim, use an existing DM thread or a second Instagram account/contact.

1. Send a plain text message from Gajim to an Instagram contact.
2. Reply to a message from Gajim.
3. React to an incoming message from Gajim and from the Instagram app.
4. Edit a recent text message from Gajim.
5. Retract a recent message from Gajim.
6. Send an image, video, and voice/audio clip from Gajim.
7. Type in Gajim and confirm typing shows on Instagram.
8. Type in Instagram and confirm typing shows in Gajim.
9. Read a thread in Gajim and confirm read state propagates.
10. Read a thread in Instagram and confirm displayed markers reach Gajim.

## Services and Defaults

The bundled `docker-compose.yml` uses the standard slidge development Prosody image with these defaults:

- XMPP client login: `test@localhost` / `password`
- XMPP component JID: `slidge.localhost`
- XMPP component secret: `secret`
- Upload service: `upload.localhost`

The bridge state is stored in `persistent/`.

## Kubernetes / Helm

The repo includes a Helm chart at `helm/slidge-instagram`.

For normal XMPP clients, use `5222` with STARTTLS.
Port `443` is supported for BOSH/WebSocket clients only, via endpoints such as:

- `https://chat.example.com/http-bind`
- `wss://chat.example.com/xmpp-websocket`

Deployment notes are in `docs/kubernetes/README.md`.
An example values file lives at `helm/slidge-instagram/values.example.yaml`.
The chart can either use an existing `imagePullSecrets` entry or generate its own
`kubernetes.io/dockerconfigjson` secret from `image.registryAuth`.

## Useful Commands

```bash
docker compose up --build
docker compose logs -f bridge
docker compose logs -f prosody
docker compose exec bridge sh
.venv/bin/python -m compileall slidge_instagram
.venv/bin/pytest
helm lint ./helm/slidge-instagram
helm template slidge-instagram ./helm/slidge-instagram -n slidge
```

## GitLab CI

The repository includes a `.gitlab-ci.yml` pipeline that:

- runs `ruff` and `pytest`
- builds the runtime image on branch/tag pipelines
- pushes image tags to the configured GitLab container registry

Published tags:

- `sha-<short commit>`
- `<branch slug>` for branch pipelines
- `latest` on the default branch
- `<git tag>` on tag pipelines

## Notes and Limitations

- Instagram challenge and 2FA flows are supported, but some Instagram challenges are out-of-band:
  you may need to approve the login in the Instagram app or on instagram.com before the bridge can continue.
- The bridge upgrades older saved Instagram app profiles automatically to avoid the
  `web/unsupported_version` checkpoint branch from stale `mauigpapi` defaults.
- Editing is implemented as a best-effort feature against Instagram's history edit mechanism.
- Group management actions such as kicking users, changing metadata, or leaving groups are not implemented yet.
- Presence is intentionally not modeled as a real availability source.
