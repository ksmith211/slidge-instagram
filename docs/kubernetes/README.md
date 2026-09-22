# Kubernetes Deployment

This repository includes a Helm chart at `helm/slidge-instagram` for deploying the bridge on Kubernetes.

## Connection Model

- Use `5222` with STARTTLS for normal XMPP clients. This is the primary client path.
- Use `443` only for clients that support XMPP over BOSH or WebSocket.
- The chart exposes both:
  - `chat.example.com:5222` through an ingress-nginx TCP service mapping
  - `https://chat.example.com/http-bind`
  - `wss://chat.example.com/xmpp-websocket`

Replace `chat.example.com` with your XMPP domain or gateway host.

## Chart Install

Example install into the `slidge` namespace with explicit XMPP credentials:

```bash
helm upgrade --install slidge-instagram ./helm/slidge-instagram \
  -n slidge \
  --create-namespace \
  --set-string xmpp.domain=chat.example.com \
  --set-string ingress.host=chat.example.com \
  --set-string auth.username='choose-a-long-random-username' \
  --set-string auth.password='choose-a-long-random-password' \
  --set-string auth.componentSecret='choose-a-long-random-component-secret' \
  --set-string image.repository='ghcr.io/your-org/slidge-instagram' \
  --set-string image.tag='latest'
```

If you omit `auth.username`, `auth.password`, or `auth.componentSecret`, the chart generates them and keeps them in the `slidge-instagram-auth` secret.

Retrieve generated XMPP credentials:

```bash
kubectl -n slidge get secret slidge-instagram-auth -o jsonpath='{.data.xmpp-username}' | base64 -d && echo
kubectl -n slidge get secret slidge-instagram-auth -o jsonpath='{.data.xmpp-password}' | base64 -d && echo
```

## Private Registry Pull Secret

If your image repository is private, provide a pull secret with at least image pull access.

Create a pull secret:

```bash
kubectl create secret docker-registry slidge-instagram-registry \
  -n slidge \
  --docker-server=ghcr.io \
  --docker-username='<registry username>' \
  --docker-password='<registry token>'
```

Then set:

```bash
--set-string image.pullSecrets[0].name='slidge-instagram-registry'
```

Or let the chart create the `dockerconfigjson` secret for you:

```bash
helm upgrade --install slidge-instagram ./helm/slidge-instagram \
  -n slidge \
  --create-namespace \
  --set-string image.registryAuth.enabled=true \
  --set-string image.registryAuth.server='ghcr.io' \
  --set-string image.registryAuth.username='<registry username>' \
  --set-string image.registryAuth.password='<registry token>'
```

## Client Test Targets

Once the bridge image pulls successfully:

- Direct XMPP:
  - JID: `<username>@chat.example.com`
  - Host: `chat.example.com`
  - Port: `5222`
  - Security: STARTTLS
- HTTPS transport:
  - BOSH: `https://chat.example.com/http-bind`
  - WebSocket: `wss://chat.example.com/xmpp-websocket`
- Bridge service to browse/register in the client:
  - `slidge.chat.example.com`

## Upload Size Limits

The chart sets the ingress body size limit with `ingress.proxyBodySize`.
By default it is `100m`, which matches the default Prosody file upload cap.

If clients hit HTTP `413 Request Entity Too Large` while uploading media, increase:

```bash
helm upgrade --install slidge-instagram ./helm/slidge-instagram \
  -n slidge \
  --set-string ingress.proxyBodySize='200m'
```

## Debug Commands

```bash
helm lint ./helm/slidge-instagram
helm template slidge-instagram ./helm/slidge-instagram -n slidge
kubectl get all -n slidge
kubectl logs -n slidge deployment/slidge-instagram-prosody --all-containers=true -f
kubectl logs -n slidge deployment/slidge-instagram-bridge --all-containers=true -f
kubectl get configmap tcp-services -n ingress-nginx -o yaml
kubectl get svc ingress-nginx -n ingress-nginx -o yaml
```
