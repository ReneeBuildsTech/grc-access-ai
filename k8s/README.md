# Wave 1: K8s + Prometheus + Grafana + Jenkins foundation

Built against the **existing Podman-based Keycloak** (realm `fintech-lab`,
`https://DENYLIST_ENTRY_24:8443` — the same instance `cert_engine.py` has
always used) on the same single-node k3s cluster (`rhel10-iam.local`) that
hosts keycloak-iam-lab's Wave 1. This is a separate namespace (`grc-p1`)
from that project's `keycloak` namespace. The only thing touched outside
this repo was the Podman Keycloak container's own TLS cert (reissued to
add the VM's LAN IP as a SAN — see "Cross-project access model" below);
keycloak-iam-lab's k3s-hosted Keycloak instance and its own repo files
were not modified.

## Layout

```
k8s/
├── 00-namespace.yaml         # `grc-p1` namespace — hosts everything below
├── secrets.env.example       # template — copy to secrets.env (gitignored)
├── dashboard/deployment.yaml # Flask dashboard - Deployment + Service
├── certifier/job.yaml        # cert engine - Job (not CronJob, not a Deployment)
├── db/statefulset.yaml       # SQLite - StatefulSet owning a shared PVC (no server process)
├── prometheus/               # standalone Prometheus + Pushgateway (scrapes grc-dashboard's /metrics and the Pushgateway)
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

# 3. SQLite PVC-holder, dashboard, Prometheus, Pushgateway, Grafana
kubectl apply -f k8s/db/statefulset.yaml
kubectl apply -f k8s/dashboard/deployment.yaml
# Wave 2: prometheus/configmap.yaml's alerting/rule_files config points
# at keycloak-iam-lab's shared Alertmanager + kube-state-metrics
# (both in that repo's `keycloak` namespace) — deploy those there first,
# or this Prometheus comes up fine but alerts have nowhere to route and
# the PodCrashLooping/JobFailed rules have no data to evaluate against.
# See that repo's k8s/alertmanager/, k8s/kube-state-metrics/, and Wave 2
# build log for why this is cross-repo shared infra, not duplicated here.
kubectl apply -f k8s/prometheus/configmap.yaml -f k8s/prometheus/rules-configmap.yaml -f k8s/prometheus/deployment.yaml
kubectl apply -f k8s/prometheus/pushgateway.yaml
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

**The cert problem, and how it was actually fixed.** The Podman
Keycloak's TLS cert SAN was originally `{localhost, keycloak, 127.0.0.1}`
— confirmed via `openssl s_client` — and did not cover the VM's LAN IP
(`DENYLIST_ENTRY_24`). Reaching it from a normal pod meant connecting via
that LAN IP, which failed TLS hostname verification. The first pass at
this build worked around it with `hostNetwork: true` on every workload
that talks to Keycloak — a real regression against the network isolation
this cluster otherwise has, correctly called out and fixed as a follow-up
rather than left in place. The actual fix:

1. **Reissued the leaf cert**, signed by the same existing
   `FintechLab-CA` (`keycloak-iam-lab/certs/ca.crt` / `ca.key` — the CA
   key was still on disk, so this didn't require re-distributing a new CA
   trust anchor to anything that already trusts `ca.crt`, including
   `grc-access-ai/certs/kc_ca.crt`). New SAN:
   `DNS:localhost, DNS:keycloak, DNS:rhel10-iam.local, IP:127.0.0.1, IP:DENYLIST_ENTRY_24`.
   Same subject, same key size (2048-bit RSA), same 1-year validity
   pattern as the cert it replaced. Old cert/key backed up outside the
   git repo tree (`~/keycloak-cert-backups/`, not `certs/backup-*/` —
   `.gitignore`'s `certs/*.key` pattern doesn't match a nested
   `certs/backup-*/keycloak.key`, so keeping it inside the repo tree
   risked a private key landing in git).
2. **Installed at the same mount paths** the Podman container already
   uses (`certs/keycloak.crt`, `certs/keycloak.key`), then
   `podman restart keycloak`. One real hiccup during this: the new key
   was initially written `chmod 600` (matching normal private-key
   hygiene), which broke rootless Podman's UID-mapped bind mount —
   Keycloak's container process couldn't read it
   (`AccessDeniedException /opt/keycloak/conf/keycloak.key`), and the
   container crash-looped under `systemctl --user`'s `Restart=on-failure`
   until the permission was corrected to `644`, matching what the
   original file actually had.
3. **Verified from inside the k3s pod network**, not just the host —
   `kubectl run` a throwaway pod, `openssl s_client -CAfile ca.crt`
   against `DENYLIST_ENTRY_24:8443`: `Verify return code: 0 (ok)`. Confirmed
   again with a plain `curl --cacert ca.crt` (no `-k`): `HTTP 200`. Both
   from a pod inside the `keycloak` namespace's network, not the VM shell.

With that in place, `hostNetwork: true` and
`dnsPolicy: ClusterFirstWithHostNet` were removed from
`dashboard/deployment.yaml`, `certifier/job.yaml`, and
`ingress/oauth2-proxy.yaml`, and `KC_URL` (and oauth2-proxy's
`--oidc-issuer-url`) now point at `https://DENYLIST_ENTRY_24:8443` instead of
`https://localhost:8443`. All three workloads go through normal Service
networking again — no host network namespace sharing.

**Residual caveat, stated plainly:** this still hardcodes the VM's
current LAN IP rather than a stable DNS name. If the VM's IP changes
(DHCP renewal, different network), `KC_URL` and the oauth2-proxy issuer
URL need updating, and the cert would need reissuing again to add the new
IP as a SAN (or switching to the `DNS:rhel10-iam.local` SAN already
present, if that ever resolves from the pod network — untested, since
CoreDNS's upstream resolution of `.local` mDNS names isn't guaranteed).
Not a portability problem the multi-node caveat below has, just a
static-IP-in-config smell worth knowing about.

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

## Ingress + OIDC gate — real OIDC

Used the **existing** `oidc-web-app` client (realm `fintech-lab`) as the
OIDC provider — no new IdP or client needed, and reachability is now
solved properly (reissued cert + normal Service networking, above) rather
than worked around.

**Redirect URI added, additive only.** `oidc-web-app`'s Valid Redirect
URIs previously had one entry (`https://localhost:3000/*`, presumably
used by another portfolio project). Added
`https://grc-dashboard.lab/oauth2/callback` alongside it via the
Admin REST API — confirmed both URIs present after the update, nothing
removed:
```
before: ['https://localhost:3000/*']
after:  ['https://grc-dashboard.lab/oauth2/callback', 'https://localhost:3000/*']
```

Host chosen: `grc-dashboard.lab` — not `grc-dashboard.localhost` as
originally planned. Windows' DNS client hardcodes `*.localhost` to
`127.0.0.1` regardless of hosts-file content (RFC 6761 behavior baked
into the OS resolver), which broke reaching the dashboard from a
Windows browser even though the underlying Traefik/oauth2-proxy routing
was confirmed correct via a direct-IP + Host-header test (got the
expected 401). `grc-dashboard.lab` needs an explicit hosts-file entry
pointing at the k3s node's LAN IP, but resolves correctly cross-platform.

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

**Resolved:** campaigns run via `k8s/certifier/job.yaml` execute in an
ephemeral pod that's gone before Prometheus's next scrape, so a
`pushgateway/` Deployment was added (`k8s/prometheus/pushgateway.yaml`)
and the Job now calls `cert_engine.push_metrics()` right after
`launch_campaign()` returns (order matters — see the comment on
`push_metrics()`). Prometheus scrapes the Pushgateway as a second target
with `honor_labels: true` so the pushed `job="grc_certifier_job"` label
survives. The dashboard's own `/api/launch` path deliberately does **not**
push — it's a long-running, normally-scrapable target, and pushing from
both places would double-report the same metrics (the exact anti-pattern
the Prometheus docs warn against Pushgateway being used for). Verified
locally end-to-end before wiring into the manifests: a throwaway
Pushgateway container, real metric values pushed, confirmed present at
its `/metrics` endpoint with the correct `job` label — not just that the
push call didn't raise.

**Not yet verified against live data** — unlike Wave 1's Keycloak
dashboard (whose panels were confirmed against a real triggered login),
these panels were built and reasoned through but not deployed/exercised
against a running Grafana in this pass. This was a code-and-manifest
build pass only; verification is walkthrough-stage work.

## Known gaps / decisions needed before the walkthrough

1. ~~`oidc-web-app` redirect URI~~ — **done.** Added additively, existing
   `https://localhost:3000/*` entry untouched.
2. **`/api/launch` still runs in-process**, not via the new Job — decide
   whether to refactor this wave or leave it (RBAC + `kubernetes` client
   needed either way).
3. ~~No Pushgateway~~ — **done.** Job-triggered campaign runs now push to
   `k8s/prometheus/pushgateway.yaml` on completion; verified end-to-end
   locally before wiring in.
4. **Grafana dashboard panels are unverified against live data** — needs
   a real deploy + a real campaign run to confirm the SQL and PromQL
   queries actually render correctly. Also needs confirming that
   `GF_PLUGINS_ALLOW_LOADING_UNSIGNED_PLUGINS=frser-sqlite-datasource`
   (added alongside `GF_INSTALL_PLUGINS`) actually gets Panel 1's SQLite
   datasource to resolve — `frser-sqlite-datasource` is unsigned, and
   `GF_INSTALL_PLUGINS` alone downloads it but doesn't get Grafana to load
   it without this allow-list.
5. **Jenkinsfile's Deploy stage assumes the Secrets already exist** in
   `grc-p1` (created manually per "Reproducing this from scratch" above)
   — the pipeline doesn't create them, matching this repo's existing "no
   secrets in source control, `.env` never in CI" posture.
6. ~~`hostNetwork: true` workaround~~ — **fixed.** Podman Keycloak's cert
   reissued with the LAN IP as a SAN (see "Cross-project access model"),
   normal pod networking restored. Residual smell: `KC_URL` hardcodes the
   VM's current LAN IP (`DENYLIST_ENTRY_24`), which would need updating (and
   the cert reissuing again) if that IP ever changes.
7. **SQLite concurrency between the Job path and the dashboard's
   in-process path is a real but low-severity gap, mitigated not solved.**
   `k8s/certifier/job.yaml` and the dashboard's `/api/launch` both write
   `cert_evidence.db` on the same PVC. Investigated before deciding on a
   fix: SQLite's own transaction/locking protocol makes corruption from
   this **not possible** — each campaign's writes are atomic commits, and
   a same-instant collision can only ever produce a clean
   `sqlite3.OperationalError`, never an interleaved/partial write. Worst
   case is a failed campaign run, not bad data. What's actually in place
   now: `timeout=5.0` is explicit at all 4 `sqlite3.connect()` call sites
   (was previously an unexamined Python default, same value, now
   documented) giving ~5s of automatic retry before either side raises;
   the Job's inline command catches `sqlite3.OperationalError` specifically
   (distinguishing "lock timeout, likely concurrent campaign" from other
   failures) and exits non-zero so `backoffLimit: 1` still applies as a
   backstop; the dashboard's existing `except Exception` on `/api/launch`
   already covered its side. Deliberately **not** implemented: WAL mode, a
   retry loop, or a K8s-level lock (Lease object or similar) — the actual
   risk here (an occasional failed run under a same-instant collision,
   recoverable by re-triggering) doesn't justify that engineering weight
   for Wave 1. Real fix is item 2 above — Wave 2's planned Job-dispatch
   refactor (route `/api/launch` through the Kubernetes API instead of
   calling `launch_campaign()` in-process) removes the second write path
   entirely, which removes this constraint rather than just mitigating it.
8. **Panels 2, 3, and 4's PromQL blends dashboard-scraped and
   Pushgateway-sourced data with no way to distinguish them, and the
   Pushgateway side doesn't behave like a real Prometheus counter.**
   `grc_bedrock_call_duration_seconds`, `grc_campaign_duration_seconds`,
   and `grc_bedrock_call_errors_total` are all registered in the same
   default `prometheus_client` registry, so they show up from both the
   `grc-dashboard` scrape target (dashboard-triggered runs, a genuinely
   live incrementing series) and the `pushgateway` scrape target
   (Job-triggered runs, pushed once per Job completion). None of the
   three queries have a `job=` filter, so `sum(...) by (le)` /
   `sum(rate(...))` blends both into one number with no way to tell which
   contributed. Separately, Pushgateway serves the same last-pushed value
   on every scrape until the next push overwrites it — `rate()` needs a
   genuinely changing series to mean anything, so the Job-triggered
   contribution shows up as a brief spike right after each Job run and
   ~0 the rest of the time, not a smooth trend like the dashboard-scraped
   series. Documented on each panel's `description` field rather than
   fixed — the real fix is the same Wave 2 Job-dispatch refactor as item
   2/7: once `/api/launch` dispatches a real K8s Job instead of running
   in-process, Job-triggered runs could report through that Job's own
   scrapeable `/metrics` (if it stayed alive long enough) or a properly
   time-scoped push, rather than through Pushgateway's
   push-once-and-go-stale pattern. Splitting the queries with an explicit
   `job=` filter per panel was considered and rejected for Wave 1 — it
   would only partially fix this (the rate() staleness issue is separate
   and unaffected by label filtering) for more manifest complexity than
   this wave's actual usage (infrequent Job-triggered runs) justifies.
