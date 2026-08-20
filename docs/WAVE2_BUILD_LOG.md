# Wave 2 — NetworkPolicy hardening

Date: 2026-08-20

Goal: scope the `grc-p1` namespace's Traefik-facing pods
(`grc-dashboard`, `oauth2-proxy`) to their actual ingress source instead
of leaving them open cluster-wide, now that ingress (the IngressRoute +
oauth2-proxy ForwardAuth setup) is stable — this was previously deferred
pending exactly that. Companion work to keycloak-iam-lab's own Wave 2
NetworkPolicy pass (same session, same Traefik instance).

## Scope decision, made with the user up front

**Scoped to `grc-dashboard` and `oauth2-proxy` only — not a
namespace-wide default-deny.** Prometheus, Grafana, `cert-db`,
`pushgateway`, and the `certifier` Job are deliberately untouched this
wave. A namespace-wide default-deny is real, valuable follow-up work,
but it needs every legitimate egress path in this namespace enumerated
first — DNS, the external Podman-Keycloak host, AWS Bedrock/SNS calls —
not folded into this pass under time pressure. Filed as an open item
below, same as the parallel decision made in keycloak-iam-lab's build
log.

## Selectors and ports — confirmed live and against this repo's own code, not assumed

- **Traefik**: `app.kubernetes.io/name=traefik,
  app.kubernetes.io/instance=traefik-kube-system`, namespace
  `kube-system` — read directly from `kubectl get deploy traefik -n
  kube-system -o jsonpath='{.spec.selector.matchLabels}'`. Same
  selector used in keycloak-iam-lab's Wave 2 pass — one shared Traefik
  instance serves both projects.
- **grc-dashboard**: `app=grc-dashboard`, port 5001. Confirmed this pod
  serves **two** distinct traffic types on that one port: the
  Traefik-routed UI (per the live `IngressRoute` in `grc-p1`, routing
  `Host(grc-dashboard.lab)` traffic here) **and** Prometheus's `/metrics`
  scrape (confirmed via `k8s/prometheus/configmap.yaml`'s scrape target
  `grc-dashboard.grc-p1.svc.cluster.local:5001`). A Traefik-only ingress
  rule would have silently broken scraping — caught this before writing
  the policy, not after testing it.
- **oauth2-proxy**: `app=oauth2-proxy`, port 4180. Only reached by
  Traefik (ForwardAuth checks `/oauth2/auth`, plus the `/oauth2/*`
  login/callback/logout paths route here directly per the IngressRoute)
  — no other in-cluster consumer.
- **grc-dashboard's egress is real, not just UI**: the dashboard's
  "Launch New Campaign" button (`/api/launch`) calls
  `certifier/cert_engine.py`'s `launch_campaign()` **in-process**
  (confirmed via `dashboard/app.py`'s import), which itself calls
  `boto3` `bedrock-runtime`/`sns` (needs internet egress on 443) and
  `KeycloakAdmin(server_url=KC_URL, ...)` against the same
  Podman-hosted Keycloak (`DENYLIST_ENTRY_24:8443`) that oauth2-proxy's OIDC
  issuer already points at. This pod is not a thin UI layer sitting
  behind oauth2-proxy — it makes real outbound calls itself, and the
  egress rules had to account for that. No egress needed to `cert-db`:
  `DB_PATH` is a local SQLite file on a mounted PVC, not a network
  service.
- **oauth2-proxy's egress**: `--oidc-issuer-url` in
  `k8s/ingress/oauth2-proxy.yaml` is
  `https://DENYLIST_ENTRY_24:8443/realms/fintech-lab` — same host as above,
  needed for OIDC discovery and token exchange.
- Both pods need cluster DNS egress (`coredns`/`kube-dns` in
  `kube-system`, `k8s-app=kube-dns`) — without it, the Service-DNS and
  internet hostnames above can't resolve even though the IP/CIDR-level
  rules would otherwise allow the traffic.
- `0.0.0.0/0:443` for AWS is intentionally broad on destination — Bedrock/SNS
  regional endpoints aren't practical to pin to a static IP block — but
  scoped to port 443 only, and explicitly excludes this cluster's own
  pod/service CIDRs (`10.42.0.0/16`, `10.43.0.0/16`) so it can't double
  as an accidental in-cluster bypass around the ingress-only scoping on
  the two pods above.

Manifest: `k8s/ingress/network-policy.yaml` — two `NetworkPolicy`
resources, `grc-dashboard-network-policy` and
`oauth2-proxy-network-policy`, each `policyTypes: [Ingress, Egress]`
(default-deny both directions for just that pod, explicit allows layered
on top — no operator involved here, both are hand-written since neither
pod is managed by anything like keycloak-iam-lab's Keycloak Operator).

## Applied and tested

```
kubectl apply -f k8s/ingress/network-policy.yaml
```

**Positive — Prometheus scrape, both targets in this namespace:**
`kubectl exec deploy/prometheus -- wget -qO- localhost:9090/api/v1/targets`
→ `grc-dashboard -> up`, `pushgateway -> up` (pushgateway untouched by
any policy, included as a baseline check).

**Positive — Traefik reach, real ingress path:**
- `curl -sk https://localhost/ -H "Host: grc-dashboard.lab"` → `HTTP 302`
  (OIDC redirect — expected, dashboard is gated).
- `curl -sk https://localhost/oauth2/start -H "Host: grc-dashboard.lab"`
  → `HTTP 302` (oauth2-proxy's ForwardAuth path responding correctly).

**Positive — egress, verified as real network reachability rather than
assumed from the rule text:**
- Exec'd into the live `grc-dashboard` pod and ran a Python snippet
  doing a real DNS resolution + HTTPS GET to `checkip.amazonaws.com`
  (200 OK) to prove the DNS-egress and `0.0.0.0/0:443` rules work,
  without spending real Bedrock/SNS API calls just to test networking.
  Then a raw TLS handshake to `DENYLIST_ENTRY_24:8443` succeeded
  (`TLS_AES_256_GCM_SHA384`), proving the Keycloak `ipBlock` egress rule.
- `oauth2-proxy`'s image has no shell to exec into, and its existing
  connection to Keycloak predated this policy (pod had been running
  since 2026-08-15, before today), so an already-open connection
  wouldn't have proven anything about the new rules. Forced a real test
  instead: `kubectl rollout restart deployment oauth2-proxy`, then
  confirmed the rollout completed (readiness probe passing, which
  requires successful OIDC discovery) and the fresh pod's logs show
  `Performing OIDC Discovery...` succeeding with no errors. Re-ran the
  `/oauth2/start` check against the new pod afterward — still `HTTP
  302`.

**Negative — unrelated pod blocked:** a throwaway `curlimages/curl` pod
in the `default` namespace (no matching labels) attempting
`grc-dashboard.grc-p1.svc.cluster.local:5001` and
`oauth2-proxy.grc-p1.svc.cluster.local:4180` directly got `HTTP 000`
(connection refused/timeout) on both — confirmed the default-deny is
real and enforced (k3s's bundled network-policy controller is active on
this host, confirmed via keycloak-iam-lab's parallel check of the
`k3s.service` unit — no `--disable-network-policy`), not just
applied-and-assumed.

## Postgres image tag pin (2026-08-20) — confirmed not applicable

Wave 2 also called for pinning the floating Postgres image tag (e.g.
`postgres:16` → `postgres:16.4`) to whatever version is actually
running, in both keycloak-iam-lab and this repo. Checked rather than
assumed: this repo has no Postgres anywhere.

`k8s/db/statefulset.yaml` — SQLite, not Postgres. The `cert-db`
StatefulSet exists purely to own a stable, named PVC
(`cert-db-data-cert-db-0`) that `dashboard/deployment.yaml` and
`certifier/job.yaml` both mount directly to read/write the same
`cert_evidence.db` file; its container is a plain `busybox:1.36` doing
`sleep infinity` to hold the mount open and initialize permissions —
there's no database server process, and no Postgres image reference in
this repo at all (confirmed via a repo-wide grep). See that manifest's
own header comment for the full reasoning on why SQLite here and the
known multi-writer constraint it carries.

**No action taken here** — the Postgres pin work happened entirely in
keycloak-iam-lab's `docs/WAVE2_BUILD_LOG.md` §11, including the
verification that the new pinned tag (`postgres:16.15`) resolves to the
exact same image content already running (not just the same version
string), before applying it there.

## Open items

- **Namespace-wide default-deny for `grc-p1`** — explicitly deferred
  this session, not an oversight (see scope decision above). Needs: DNS
  egress, the external Keycloak host, AWS Bedrock/SNS egress, and
  in-namespace scrape/push traffic for Prometheus, Grafana, `cert-db`,
  and `pushgateway` all enumerated first. Real Wave 3 candidate.
- The `certifier` Job (`k8s/certifier/job.yaml`) was left untouched —
  it makes the same AWS/Keycloak calls as `grc-dashboard`'s in-process
  `launch_campaign()`, but wasn't named in this task's scope and isn't
  currently network-policy-governed at all. Worth folding into the same
  namespace-wide pass above rather than a one-off addition now.
