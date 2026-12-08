# Kubernetes Deployment

This repository now includes a Helm chart at `helm/slidge-instagram` for deploying the bridge on Kubernetes.

## Connection Model

- Use `5222` with STARTTLS for normal XMPP clients. This is the primary client path.
- Use `443` only for clients that support XMPP over BOSH or WebSocket.
- The chart exposes both:
  - `instagram.jenseits.link:5222` through `ingress-nginx` TCP services
  - `https://instagram.jenseits.link/http-bind`
  - `wss://instagram.jenseits.link/xmpp-websocket`

## Chart Install

Example install into the `slidge` namespace with explicit XMPP credentials:

```bash
helm upgrade --install slidge-instagram ./helm/slidge-instagram \
  -n slidge \
  --create-namespace \
  --set-string xmpp.domain=instagram.jenseits.link \
  --set-string ingress.host=instagram.jenseits.link \
  --set-string auth.username='choose-a-long-random-username' \
  --set-string auth.password='choose-a-long-random-password' \
  --set-string auth.componentSecret='choose-a-long-random-component-secret' \
  --set-string image.repository='registry.jenseits.link/vsphere/slidge-instagram' \
  --set-string image.tag='latest' \
  --set-string image.pullSecrets[0].name='slidge-instagram-registry'
```

If you omit `auth.username`, `auth.password`, or `auth.componentSecret`, the chart generates them and keeps them in the `slidge-instagram-auth` secret.

Retrieve generated XMPP credentials:

```bash
kubectl -n slidge get secret slidge-instagram-auth -o jsonpath='{.data.xmpp-username}' | base64 -d && echo
kubectl -n slidge get secret slidge-instagram-auth -o jsonpath='{.data.xmpp-password}' | base64 -d && echo
```

## Private Registry Pull Secret

The bridge image is expected to come from the GitLab registry and that registry is private.
You need a credential with at least `read_registry`.

Create a pull secret:

```bash
kubectl create secret docker-registry slidge-instagram-registry \
  -n slidge \
  --docker-server=registry.jenseits.link \
  --docker-username='<gitlab username or deploy token username>' \
  --docker-password='<PAT or deploy token with read_registry>'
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
  --set-string image.registryAuth.server='registry.jenseits.link' \
  --set-string image.registryAuth.username='<deploy token username>' \
  --set-string image.registryAuth.password='<deploy token or PAT with read_registry>'
```

If a pod reports `401 Unauthorized`, check the secret name, registry address,
credential validity, and `read_registry` permission.

The CI pipeline publishes `latest` for the default branch and immutable
`sha-<short commit>` tags. Set `image.tag` to a specific SHA tag for repeatable
deployments. The image includes the Instagram protocol backend at the path set by
`bridge.metaBackendBinary`; `bridge.nodeSelector` can pin the pod to suitable nodes.

## Client Test Targets

Once the bridge image pulls successfully:

- Direct XMPP:
  - JID: `<username>@instagram.jenseits.link`
  - Host: `instagram.jenseits.link`
  - Port: `5222`
  - Security: STARTTLS
- HTTPS transport:
  - BOSH: `https://instagram.jenseits.link/http-bind`
  - WebSocket: `wss://instagram.jenseits.link/xmpp-websocket`
- Bridge service to browse/register in the client:
  - `slidge.instagram.jenseits.link`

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
