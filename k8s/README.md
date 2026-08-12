# Wave 1: K8s + Prometheus + Grafana + Jenkins foundation

Built against the **existing Podman-based Keycloak** (realm `fintech-lab`,
`https://localhost:8443` — the same instance `cert_engine.py` has always
used) on the same single-node k3s cluster (`rhel10-iam.local`) that hosts
keycloak-iam-lab's Wave 1. This is a separate namespace (`grc-p1`) from
that project's `keycloak` namespace — nothing in keycloak-iam-lab's repo
was modified to build this.

## Layout

```
k8s/
├── 00-namespace.yaml         # `grc-p1` namespace — hosts everything below
├── secrets.env.example       # template — copy to secrets.env (gitignored)
├── dashboard/deployment.yaml # Flask dashboard - Deployment + Service
├── certifier/job.yaml        # cert engine - Job (not CronJob, not a Deployment)
├── db/statefulset.yaml       # SQLite - StatefulSet owning a shared PVC (no server process)
├── prometheus/               # standalone Prometheus, scrapes grc-dashboard's /metrics
├── grafana/                  # dashboard + dual datasource (Prometheus + SQLite)
└── ingress/                  # Traefik IngressRoute + oauth2-proxy OIDC gate
```

Dockerfile lives at the repo root — one image, two roles (`dashboard/app.py`
by default; the certifier Job overrides `command`).

## Reproducing this from scratch

```bash
# 1. Namespace + secrets
cp k8s/secrets.env.example k8s/secrets.env   # fill in real values
set -a; source k8s/secrets.env; set +a
kubectl apply -f k8s/00-namespace.yaml

kubectl create secret generic grc-aws-credentials -n grc-p1 \
  --from-literal=AWS_ACCESS_KEY_ID="$AWS_ACCESS_KEY_ID" \
  --from-literal=AWS_SECRET_ACCESS_KEY="$AWS_SECRET_ACCESS_KEY" \
  --from-literal=AWS_REGION="$AWS_REGION"

kubectl create secret generic grc-app-config -n grc-p1 \
  --from-literal=BEDROCK_MODEL_ID="$BEDROCK_MODEL_ID" \
  --from-literal=SNS_TOPIC_ARN="$SNS_TOPIC_ARN" \
  --from-literal=KC_URL="$KC_URL" \
  --from-literal=KC_REALM="$KC_REALM" \
  --from-literal=KC_ADMIN_USER="$KC_ADMIN_USER" \
  --from-literal=KC_ADMIN_PASSWORD="$KC_ADMIN_PASSWORD" \
  --from-literal=KC_CLIENT_ID="$KC_CLIENT_ID" \
  --from-literal=FLASK_PORT="$FLASK_PORT" \
  --from-literal=GRAFANA_ADMIN_PASSWORD="$GRAFANA_ADMIN_PASSWORD" \
  --from-literal=OAUTH2_PROXY_CLIENT_SECRET="$OAUTH2_PROXY_CLIENT_SECRET" \
  --from-literal=OAUTH2_PROXY_COOKIE_SECRET="$OAUTH2_PROXY_COOKIE_SECRET"

kubectl create secret generic grc-kc-ca-cert -n grc-p1 \
  --from-file=kc_ca.crt=certs/kc_ca.crt

# 2. Build the image and get it into k3s's containerd (no registry in this lab)
docker build -t grc-access-ai:latest .
docker save grc-access-ai:latest | sudo k3s ctr images import -

# 3. SQLite PVC-holder, dashboard, Prometheus, Grafana
kubectl apply -f k8s/db/statefulset.yaml
kubectl apply -f k8s/dashboard/deployment.yaml
kubectl apply -f k8s/prometheus/configmap.yaml -f k8s/prometheus/deployment.yaml
envsubst < k8s/grafana/datasources.yaml.example > /tmp/grafana-datasources.yaml
kubectl apply -f /tmp/grafana-datasources.yaml   # as Secret grafana-datasources, see below
kubectl apply -f k8s/grafana/dashboards-configmap.yaml
kubectl create configmap grafana-dashboards --from-file=dashboard.json=k8s/grafana/dashboard.json -n grc-p1
kubectl apply -f k8s/grafana/deployment.yaml

# 4. Ingress + OIDC gate (see "Ingress + OIDC gate" below for the manual
#    Keycloak client step this still needs)
kubectl apply -f k8s/ingress/oauth2-proxy.yaml -f k8s/ingress/traefik-route.yaml
```

The `grafana-datasources` Secret isn't a plain `kubectl apply` of the
`.example` file as-is — wrap it the same way keycloak-iam-lab's Wave 1
did (template → real Secret, never committed). `datasources.yaml.example`
here has no `REPLACE_WITH_*` placeholders to substitute (the SQLite
datasource just needs the mounted path, not credentials), so `envsubst`
is a no-op today — kept for consistency with the other project's pattern
and in case a future datasource needs one.

Running a campaign as a standalone Job (separate from the dashboard's
"Launch New Campaign" button):
```bash
kubectl create -f k8s/certifier/job.yaml
kubectl -n grc-p1 logs -f job/grc-campaign-run
```

## Cross-project access model

This was the trickiest decision in this build, so documenting it in
detail rather than leaving it implicit in the manifests.

**The realm.** grc-access-ai's `.env` (and this repo's whole validated
history — 5 campaigns, 15 decisions as of this build) points at
`fintech-lab` on the **Podman-based** Keycloak, not
`fintech-lab-rehearsal` on keycloak-iam-lab's k3s-hosted instance. Those
are two separate Keycloak processes with independent databases — a user
enrolled in one's TOTP has no credential in the other. `k8s/secrets.env`
is deliberately pointed at the Podman instance for this reason.

**The cert problem.** The Podman Keycloak's TLS cert SAN is
`{localhost, keycloak, 127.0.0.1}` — confirmed via `openssl s_client`.
It does **not** cover the VM's LAN IP (`DENYLIST_ENTRY_24`). Reaching it from
a normal (non-hostNetwork) pod means connecting via that LAN IP, which
fails TLS hostname verification against this cert. Three options existed:
1. Reissue the cert with the LAN IP as an additional SAN — the correct
   long-term fix, but that cert lives in keycloak-iam-lab's Secret, not
   this repo, and reissuing it affects every consumer of that Keycloak
   instance across the portfolio. Not done here.
2. Skip TLS verification (`verify=False`) for in-cluster callers — quietly
   weakens security to work around a naming mismatch. Rejected.
3. **`hostNetwork: true`** on every workload that talks to Keycloak
   (dashboard, certifier Job, oauth2-proxy) so `https://localhost:8443`
   means the same thing inside the pod as it does on the VM's shell,
   matching the cert's SAN exactly with no cert changes and no weakened
   verification.

Went with (3). Tradeoff, stated plainly: `hostNetwork` pods lose network
namespace isolation and this whole approach doesn't survive a move to a
multi-node cluster (same caveat as the SQLite RWO-sharing decision below —
this build leans on "single-node lab" more than once). Revisit with (1)
if this cluster ever grows past one node.

## Design decisions and why

- **SQLite as a StatefulSet with no server process** — see the comment
  block in `db/statefulset.yaml`. The StatefulSet exists only to own a
  stable, deterministically-named PVC (`cert-db-data-cert-db-0`) that
  `dashboard/deployment.yaml` and `certifier/job.yaml` both mount
  directly. `replicas: 1` is explicitly load-bearing — SQLite has no
  multi-writer support (the repo's own README "Known Limitations" table
  already flags eventual RDS Postgres migration; this doesn't do that
  migration, it works within the current constraint). This only works
  because the cluster is single-node — ReadWriteOnce means "one node,"
  and there's only one node, so three pods sharing the volume is fine
  here but would not be portable to a multi-node cluster.

- **Job, not CronJob, for the cert engine** — `launch_campaign()` is
  triggered on-demand (dashboard button → in-process call), not on a
  schedule; the repo's own README frames the whole point as "continuously
  launchable... not quarterly." A CronJob would fit a periodic
  certification cadence, which isn't this repo's model. See the comment
  block in `certifier/job.yaml` for the bigger flag: the dashboard's
  `/api/launch` still calls `launch_campaign()` in-process, unchanged —
  this Job is an *additional* CLI/Jenkins-triggered path, not a
  replacement for the existing trigger. Refactoring `/api/launch` to
  dispatch this Job via the Kubernetes API (proper decoupling, needs
  RBAC + the `kubernetes` Python client) is flagged as future work, not
  done this pass.

- **Standalone Prometheus + Grafana in `grc-p1`, not extending Wave 1's**
  — keycloak-iam-lab's k8s/README.md already flagged the VM as
  memory-constrained, and this adds a second (smaller) Prometheus+Grafana
  pair rather than reusing the existing one, to keep this repo
  self-contained and avoid modifying another project's ConfigMaps from
  here. Sized down from Wave 1's (25m/64Mi vs 50m/128Mi requests) since
  there's only one scrape target. Revisit by extending the shared
  instance instead if memory pressure becomes a real problem on the VM.

- **oauth2-proxy + Traefik ForwardAuth, not oauth2-proxy as a full
  reverse proxy** — Traefik's `ForwardAuth` Middleware calls
  oauth2-proxy's `/oauth2/auth` as an auth check and then routes real
  traffic straight to `grc-dashboard`, avoiding a second proxy hop for
  every request. `/oauth2/*` paths route directly to oauth2-proxy for the
  actual login/callback/logout handshake.

## Ingress + OIDC gate — real OIDC, with one manual step outstanding

Used the **existing** `oidc-web-app` client (realm `fintech-lab`) as the
OIDC provider — this was "straightforward" in that no new IdP or client
needed to be created, and reachability was solved by the `hostNetwork`
decision above. It was **not** fully turnkey:

> **Needs a decision / manual step before the walkthrough:** the
> `oidc-web-app` client's Valid Redirect URIs in Keycloak need
> `https://grc-dashboard.localhost/oauth2/callback` added, or login will
> fail at the redirect step. This wasn't done as part of this build pass
> because it's a change to a client shared across the portfolio (per the
> repo's own README, other projects reference the same realm), not
> something scoped to grc-access-ai alone — flagging for your sign-off
> rather than silently editing a shared client.

Host chosen: `grc-dashboard.localhost` — resolves to `127.0.0.1` in any
modern browser without `/etc/hosts` edits (RFC 6761), the same reasoning
keycloak-iam-lab used for Keycloak's `hostname: localhost`.

## Grafana dashboard — a note on data source per panel

Same judgment call as Wave 1's Keycloak dashboard, applied here too, not
copied blindly:

- **CERTIFY vs REVOKE rate over time** reads **SQLite directly**
  (`cert_decisions` table), not Prometheus. Reasoning: this needs to be a
  durable audit trend across every campaign this repo has ever run —
  including the 4 campaigns that predate this build's Prometheus
  instrumentation entirely. A Prometheus counter only reflects data since
  whatever pod is currently running started; it can't backfill history
  and resets on every pod restart/redeploy. The SQLite table is the
  actual QSA evidence store and already has the full history.
- **Bedrock call latency, campaign duration, and error rate** all read
  **Prometheus** — genuine live operational metrics with no equivalent
  in the DB at all (the schema doesn't store per-call timing).

**Caveat, not yet resolved:** campaigns run via `k8s/certifier/job.yaml`
execute in an ephemeral pod that's gone before Prometheus's next scrape.
Only campaigns triggered through the dashboard's `/api/launch` (a stable,
long-running scrape target) show up in the Prometheus-backed panels
today. A Pushgateway would close this gap for Job-triggered runs — not
implemented this pass.

**Not yet verified against live data** — unlike Wave 1's Keycloak
dashboard (whose panels were confirmed against a real triggered login),
these panels were built and reasoned through but not deployed/exercised
against a running Grafana in this pass. This was a code-and-manifest
build pass only; verification is walkthrough-stage work.

## Known gaps / decisions needed before the walkthrough

1. **`oidc-web-app` redirect URI** (above) — needs adding in Keycloak
   before the OIDC gate will actually complete a login.
2. **`/api/launch` still runs in-process**, not via the new Job — decide
   whether to refactor this wave or leave it (RBAC + `kubernetes` client
   needed either way).
3. **No Pushgateway** — Job-triggered campaign runs won't show up in the
   Bedrock latency/duration/error panels, only dashboard-triggered ones.
4. **Grafana dashboard panels are unverified against live data** — needs
   a real deploy + a real campaign run to confirm the SQL and PromQL
   queries actually render correctly.
5. **Jenkinsfile's Deploy stage assumes the three Secrets already exist**
   in `grc-p1` (created manually per "Reproducing this from scratch"
   above) — the pipeline doesn't create them, matching this repo's
   existing "no secrets in source control, `.env` never in CI" posture.
6. **`hostNetwork: true` is a single-node-only simplification** — see
   "Cross-project access model" above. Fine for this lab, not portable.
