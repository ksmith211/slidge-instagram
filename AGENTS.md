# AGENTS

## What This Repository Contains

This repo packages a slidge legacy module that exposes Instagram DMs over XMPP.

Main files:

- `slidge_instagram/gateway.py`: gateway metadata and registration fields
- `slidge_instagram/session.py`: Instagram auth, inbox sync, send/receive mapping, MQTT loop
- `slidge_instagram/contact.py`: 1:1 contact mapping, roster avatar publication, first-contact history sync
- `slidge_instagram/group.py`: Instagram group DM to XMPP MUC mapping
- `slidge_instagram/command.py`: follow-up commands for 2FA, challenge codes, and manual resync
- `docker-compose.yml`: local test stack with Prosody and the bridge
- `Dockerfile`: bridge image build
- `helm/slidge-instagram`: Kubernetes deployment chart for Prosody, the bridge, ingress, TLS, and TCP `5222`
- `docs/kubernetes/README.md`: cluster-specific deployment/debug notes from this environment

## Local Runtime Model

The compose stack assumes the standard slidge Prosody dev image:

- XMPP user: `test@localhost`
- XMPP password: `password`
- component JID: `slidge.localhost`
- component secret: `secret`
- upload service: `upload.localhost`

`bridge` uses `network_mode: service:prosody`, so `localhost` inside the bridge container resolves to the Prosody container.

Bridge state lives under `./persistent`.

## Kubernetes Runtime Model

The Helm chart deploys Prosody and the bridge as separate pods, so Prosody must listen on the pod network for component traffic.

Important defaults in the chart:

- namespace: `slidge`
- XMPP domain / ingress host: `instagram.jenseits.link`
- direct client transport: `5222` with STARTTLS
- HTTPS transports:
  - `/http-bind`
  - `/xmpp-websocket`
- component JID: `slidge.instagram.jenseits.link`
- upload service JID: `upload.instagram.jenseits.link`

Current cluster facts observed during this session:

- `kubectl` context: `kubernetes-admin@cluster.local`
- ingress class: `nginx`
- public ingress IP: `10.50.40.88`
- available cluster issuer: `letsencrypt-prod`

Registry note:

- The bridge image is configured for `registry.jenseits.link/vsphere/slidge-instagram`.
- The chart supports `image.pullSecrets` and can also generate a registry secret from `image.registryAuth`.
- A valid GitLab `read_registry` credential is still required when the registry is private.

## Fast Debug Loop

Start everything:

```bash
docker compose up --build
```

Inspect logs:

```bash
docker compose logs -f bridge
docker compose logs -f prosody
```

Get a shell in the bridge container:

```bash
docker compose exec bridge sh
```

Run local smoke checks without Docker:

```bash
uv venv .venv
uv pip install --python .venv/bin/python -e '.[dev]'
.venv/bin/python -m compileall slidge_instagram
.venv/bin/pytest
helm lint ./helm/slidge-instagram
helm template slidge-instagram ./helm/slidge-instagram -n slidge
```

## Gajim Test Flow

1. Connect Gajim to `test@localhost` on `localhost:5222`.
2. Browse `slidge.localhost`.
3. Register with Instagram username and password.
   Leave the optional 2FA field empty for accounts that use plain username/password login.
4. If login pauses on verification, use:
   - `2fa`
   - `challenge-code`
   - If Instagram does not send a code, check the Instagram app or web login review prompt and
     then run `challenge-code` with an empty code field to force a retry.
5. Use `sync-instagram` after login if roster/MUC state needs a refresh.
6. New DM contacts should arrive with recent history and avatar metadata; if not, inspect `bridge`
   logs around `backfill` and `broadcast_avatar`.

## Important Implementation Notes

- Incoming realtime events come from `AndroidMQTT`.
- HTTP API calls come from `AndroidAPI`.
- Direct chats are mapped to roster contacts.
- Instagram group DMs are mapped to private MUCs.
- Presence is intentionally shallow and should stay that way unless there is a clear Instagram-side signal worth trusting.
- Editing support is best effort. Treat regressions here as high-risk because the API is not especially stable.
- The bridge normalizes saved `AndroidState.application` values on load so stale app profiles do not
  trigger Instagram's `web/unsupported_version` checkpoint page.
- `.gitlab-ci.yml` is expected to lint/test first, then publish runtime images with commit, branch,
  and default-branch tags to the GitLab container registry.

## Resetting State

To force a clean bridge login, stop the stack and remove the persistent bridge state:

```bash
docker compose down
rm -rf persistent/*
mkdir -p persistent
touch persistent/.gitkeep
```

That resets cached session state, thread cache, and the local slidge database.
