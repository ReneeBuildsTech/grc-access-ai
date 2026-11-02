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

## Alertmanager routing via SNS (2026-08-20)

Companion work to keycloak-iam-lab's Wave 2 §13 — this repo's half of
the infra-level alerting build. Full investigation (this repo's own SNS
pattern, confirmed as the template to replicate) and architecture
decisions live in that repo's build log; this section covers what
changed here specifically.

### What this repo's SNS pattern taught the shared build

This repo's own `certifier/cert_engine.py` was the reference
implementation checked before building anything: plain AWS access-key
Secret (`grc-aws-credentials`) via `envFrom`, `boto3.client('sns',
region_name=...)` relying on the default credential chain (no explicit
keys in code), `sns.publish(TopicArn=..., Subject='[GRC P1] ...',
Message=...)`. Alertmanager's new `sns_configs` receiver
(keycloak-iam-lab) mirrors this exactly — `sigv4.region` set but
`access_key`/`secret_key` deliberately omitted so it picks up env vars
the same way this repo's own boto3 client does.

The existing `okta-siem-alerts` SNS topic this repo already publishes
REVOKE alerts to turned out to be a **pre-existing, shared,
cross-project topic** — not created fresh for GRC P1 (confirmed via
`aws sns get-topic-attributes`/`list-subscriptions-by-topic`). Per the
confirmed decision, the new Wave 2 infra alerts go to a **separate**,
newly-created topic (`wave2-infra-alerts`) instead — this repo's
existing REVOKE-alert path via `cert_engine.py` is untouched, still
publishes to `okta-siem-alerts` exactly as before.

### Built here

- **`k8s/prometheus/rules-configmap.yaml`** (new): `PodCrashLooping`
  (shared pattern with keycloak-iam-lab, scoped to `namespace="grc-p1"`
  via the rule's own label matcher), `JobFailed`
  (`kube_job_status_failed{namespace="grc-p1"} > 0`, covers
  `k8s/certifier/job.yaml`'s `grc-campaign-run` Job), and
  `BedrockErrorSpike` (`increase(grc_bedrock_call_errors_total[15m]) >=
  3` — this repo's own pre-existing metric, instrumented before Wave 2,
  now actually alerted on for the first time).
- **`k8s/prometheus/configmap.yaml`**: added `rule_files`,
  `alerting.alertmanagers` pointed at keycloak-iam-lab's shared
  Alertmanager (`alertmanager.keycloak.svc.cluster.local:9093`,
  cross-namespace), and a `kube-state-metrics` scrape job
  (`kube-state-metrics.keycloak.svc.cluster.local:8080`, also
  cross-namespace — that exporter doesn't exist in this repo, it's
  shared infra living in keycloak-iam-lab) with
  `metric_relabel_configs` keeping only `namespace="grc-p1"` series.
  Verified live via PromQL after deploy: `kube_job_status_failed`
  returned `namespace=["grc-p1"]` only, not the `kube-system`
  helm-install jobs also present in the raw kube-state-metrics feed —
  the relabel scoping genuinely works, not just configured.
- **`k8s/README.md`**: reproduction steps updated to apply
  `rules-configmap.yaml` alongside the existing Prometheus apply step,
  with an explicit note that the alerting/rule_files config depends on
  keycloak-iam-lab's Alertmanager + kube-state-metrics being deployed
  first (cross-repo dependency, not obvious from this repo alone).

No NetworkPolicy changes needed on this side: this repo's Prometheus
was never scoped by any NetworkPolicy (deliberately left untouched —
see the earlier NetworkPolicy section above), so cross-namespace
egress to the shared Alertmanager/kube-state-metrics just works. The
new ingress allow-rule lives entirely on keycloak-iam-lab's side
(`alertmanager-network-policy`, scoped to accept from this namespace's
Prometheus specifically).

### RollingUpdate deadlock bug — found and fixed here too

Same structural bug as keycloak-iam-lab's Prometheus (full root-cause
writeup in that repo's build log §13.6): default `RollingUpdate`
strategy deadlocks a single-replica Deployment backed by an
exclusive-lock PVC, since `maxUnavailable` rounds down to 0 at
`replicas: 1`. Added `strategy: {type: Recreate}` to
`k8s/prometheus/deployment.yaml` here proactively, before applying the
Wave 2 config change (not discovered independently here — applied as a
preventive fix once found on the other side, since this repo's
Prometheus has the identical Deployment+RWO-PVC shape). Confirmed it
worked: this repo's Prometheus rolled out cleanly on the first attempt
with no manual intervention, unlike keycloak-iam-lab's initial hit.

### Live test: this repo's namespace was the actual test target

The real crash-loop test (full timeline in keycloak-iam-lab's build log
§13.7) used a throwaway pod in **this repo's `grc-p1` namespace**
specifically — deliberately, to prove the full cross-repo path
end-to-end (this namespace's Prometheus → the shared Alertmanager in
keycloak-iam-lab → SNS), not just alerting within a single namespace.

Result: `PodCrashLooping` fired at `19:25:07Z`, routed to Alertmanager,
published to `wave2-infra-alerts`, delivered — confirmed independently
via AWS CloudWatch SNS metrics (`NumberOfMessagesPublished: 1`,
`NumberOfNotificationsDelivered: 1`, `NumberOfNotificationsFailed: 0`
in the matching one-minute window), not just inferred from "no errors
logged." `JobFailed` and `BedrockErrorSpike` were defined with real
thresholds but not live-fired this session — the task's own suggested
test vehicle was the crash-loop scenario, and forcing a real Bedrock
failure or Job failure would be more invasive (real AWS API failures,
or corrupting a real campaign run) for a first pass. Flagging as
untested-live rather than silently assuming they'd work the same way.

## JobFailed and BedrockErrorSpike — the two remaining untested alert rules (2026-08-22)

### PromQL confirmed from the actual rule file, not assumed from the names

`k8s/prometheus/rules-configmap.yaml`:

```yaml
- alert: JobFailed
  expr: kube_job_status_failed{namespace="grc-p1"} > 0
  for: 1m
  labels: {severity: critical}

- alert: BedrockErrorSpike
  expr: increase(grc_bedrock_call_errors_total[15m]) >= 3
  labels: {severity: warning}
```

### JobFailed — live-fired, full path confirmed

Created a real, deliberately-failing Job in `grc-p1`
(`backoffLimit: 0`, `busybox:1.36`, `sh -c "exit 1"`):

```
2026-08-22T12:26:07Z  kubectl apply -f jobfailed-livefire-test.yaml
2026-08-22T12:26:12Z  Job status.failed=1, condition Failed/BackoffLimitExceeded
```

`kube_job_status_failed{namespace="grc-p1", job_name="jobfailed-livefire-test", reason="BackoffLimitExceeded"}`
confirmed `= 1` via Prometheus's own `/api/v1/query`. Rule transitioned
`inactive` → `pending` at `activeAt: 12:26:59.230Z`, → `firing` at
`12:27:59.230Z` (exactly the `for: 1m` window). Alertmanager's
`/api/v2/alerts` confirmed the alert arrived with `startsAt:
2026-08-22T12:27:59.230Z`, routed to receiver `sns-infra-alerts` — same
receiver the crash-loop test used. Independently confirmed via AWS
CloudWatch, same method as the crash-loop test:

```
NumberOfMessagesPublished:      Sum 1.0 @ 2026-08-22T12:28:00Z
NumberOfNotificationsDelivered: Sum 1.0 @ 2026-08-22T12:28:00Z
NumberOfNotificationsFailed:    Sum 0.0 @ 2026-08-22T12:28:00Z
```

Matches the firing window exactly. Test Job deleted afterward; rule
confirmed back to `inactive` (took ~90s for kube-state-metrics to stop
reporting the deleted Job and the series to disappear from Prometheus —
not instant, but clean). `JobFailed` is now genuinely live-fire verified,
not just defined-and-assumed.

### BedrockErrorSpike — investigation before triggering anything

Per explicit instruction to investigate the safe trigger method and
report back before running it. Findings:

- `_call_bedrock()` (`certifier/cert_engine.py`) wraps the entire
  `invoke_model()` call + response parsing in one `try/except Exception`;
  `BEDROCK_CALL_ERRORS.inc()` fires on **any** exception in that block —
  including a real `ClientError` from Bedrock's own request-validation
  layer, not just a successful-call-then-bad-response case.
- An invalid `modelId` (e.g., a string that matches no real Bedrock
  model) is rejected by Bedrock's API with a synchronous
  `ValidationException` before the model is ever invoked — this is
  standard AWS Bedrock behavior: model ID validation happens at the
  request layer, ahead of dispatch to the underlying model, so it's a
  real AWS API call with zero inference cost (no tokens billed, nothing
  actually generated).
- `BEDROCK_MODEL_ID` is sourced from the `grc-aws-credentials` Secret via
  `envFrom` in `k8s/certifier/job.yaml`. K8s pod spec semantics: an
  explicit `env:` entry with the same name overrides an `envFrom:`-
  sourced one — so a one-off test Job can override just `BEDROCK_MODEL_ID`
  with an obviously-invalid value, without touching the real Secret the
  live dashboard and production campaigns use.
- Live-checked `get_users_with_mfa_status()`'s real output: exactly 3
  identity records in the `fintech-lab` realm right now
  (`alice.finance`, `bob.admin`, `carol.audit`). `launch_campaign()`
  calls `_call_bedrock()` once per record — meaning one real campaign run
  with a deliberately-invalid model ID would produce exactly 3 genuine
  Bedrock errors in a single run, meeting the rule's `>= 3` threshold
  with one test invocation rather than 3 repeated ones.

**Proposed safe trigger**: a one-off Job cloned from
`k8s/certifier/job.yaml`'s exact pod spec, with `BEDROCK_MODEL_ID`
overridden to an obviously-invalid value via an explicit `env:` entry,
running the real `launch_campaign()` + `push_metrics()` path unmodified.
Real AWS API round-trip, real `ValidationException`, real counter
increment via the actual production code path — zero inference cost,
doesn't touch the real Secret or the real `grc-campaign-run` Job's fixed
name/lock. **Approved and run — results below.**

### BedrockErrorSpike — live-fired, full path confirmed

Applied `bedrock-errorspike-livefire-test` (the proposed clone, `env:
BEDROCK_MODEL_ID: "not-a-real-bedrock-model-id-livefire-test"`) at
`2026-08-22T12:36:14Z`. Real result, exactly as predicted — not a
different/unexpected error type:

```
2026-08-22 12:36:19 ERROR Bedrock call failed for alice.finance: An error occurred (ValidationException) when calling the InvokeModel operation: The provided model identifier is invalid.
2026-08-22 12:36:19 ERROR Bedrock call failed for carol.audit: An error occurred (ValidationException) when calling the InvokeModel operation: The provided model identifier is invalid.
2026-08-22 12:36:19 ERROR Bedrock call failed for bob.admin: An error occurred (ValidationException) when calling the InvokeModel operation: The provided model identifier is invalid.
```

All 3 identity records hit, all 3 the exact predicted `ValidationException`
— confirms the trigger exercises the same code path a real Bedrock
failure would, not a different exception class that would've behaved
differently in production. Campaign completed successfully overall (each
`_call_bedrock()` failure is caught internally, not fatal — decisions
written as `REVOKE` with `'Bedrock inference failed.'`), consistent with
how the code is designed to degrade.

Noted side effect, not a problem: the campaign's own REVOKE-decision SNS
notification fired too (`cert_engine.py`'s own `SNS_TOPIC_ARN`, a
completely separate topic from Alertmanager's `wave2-infra-alerts` —
expected behavior any time a real campaign produces REVOKE decisions,
unrelated to the alert pipeline under test).

`grc_bedrock_call_errors_total` confirmed via Prometheus's own query:
baseline `0` before the run, `3` after — exactly the predicted increment,
via Pushgateway (`job="grc_certifier_job"`, matching `push_metrics()`'s
real push target).

Rule went `inactive` → `firing` at `startsAt: 2026-08-22T12:36:59.230Z`
(no `for:` clause on this rule, so it fires on the first eval cycle that
sees `increase(...) >= 3`; annotation showed `3.0477...` due to
`increase()`'s normal extrapolation over the range window, not a real
fractional count — the underlying event was exactly 3). Alertmanager's
`/api/v2/alerts` confirmed arrival, routed to `sns-infra-alerts` — same
receiver as `JobFailed` and the original crash-loop test. CloudWatch
confirmation (one retry needed — the first check landed inside SNS's
normal reporting lag and returned empty `Delivered`/`Failed` datapoints;
a wider window a minute later showed all three populated):

```
NumberOfMessagesPublished:      Sum 1.0 @ 2026-08-22T12:37:00Z
NumberOfNotificationsDelivered: Sum 1.0 @ 2026-08-22T12:37:00Z
NumberOfNotificationsFailed:    Sum 0.0 @ 2026-08-22T12:37:00Z
```

**Cleanup and a real finding about how this rule resolves.** The test
Job's own `ttlSecondsAfterFinished: 60` had already garbage-collected it
before manual cleanup was attempted (`kubectl delete job` returned
`NotFound` — expected, not an error). The alert, however, stayed
`firing` for several more minutes after that — confirmed this is
structurally different from `JobFailed`, not a bug in the test:
`JobFailed`'s `kube_job_status_failed` is a gauge tied to a live K8s
object and resolves within ~90s of the object's removal (kube-state-
metrics catching up). `BedrockErrorSpike`'s `increase(...[15m])` reads
already-ingested Prometheus TSDB samples over a rolling 15-minute window
— deleting the source (`DELETE /metrics/job/grc_certifier_job` on
Pushgateway, done to stop the stale "3" from misleadingly persisting
until the next real campaign's push) stops new samples but doesn't
retroactively purge what Prometheus already stored. Confirmed the metric
disappeared from Prometheus's live query immediately after the
Pushgateway delete, then polled the rule until it naturally cleared at
`12:53:04Z` — almost exactly 15 minutes after the first `3`-valued
sample was ingested, matching `increase()`'s real semantics exactly.
Deliberately did not force this via Prometheus's admin TSDB-delete API —
a bigger, more invasive action than this test needed, and arguably not
even desirable: a real Bedrock error spike stays visibly "firing" for a
while after the last error under this same mechanism, which is
reasonable alerting behavior to leave as-is, not a defect to route
around.

Confirmed no leftover test resources afterward (`kubectl get jobs,pods
-n grc-p1` clean). **Both `JobFailed` and `BedrockErrorSpike` are now
genuinely live-fire verified end-to-end — Prometheus rule → Alertmanager
→ SNS delivery — closing out the last deferred item from the original
Wave 2 Alertmanager/SNS work.**

## Jenkins cluster access scoped, containerd.sock resolved (2026-08-21)

Full investigation, design rationale, and all test results live in
keycloak-iam-lab's `docs/WAVE2_BUILD_LOG.md` §14–15 — this repo's half
is just the `Jenkinsfile` and the new RBAC manifest.

**The real finding**: the kubeconfig previously mounted into the
`jenkins` container was byte-identical to `/etc/rancher/k3s/k3s.yaml`
— full cluster-admin, not a scoped credential as assumed. That, not
the `containerd.sock` permission, was the actual security boundary.
Fixed with `k8s/rbac/jenkins-deployer.yaml` — a `ServiceAccount` +
namespaced `Role`/`RoleBinding` scoped to exactly what this repo's
`Jenkinsfile` `Deploy` stage does (7 resource kinds in `grc-p1`, no
delete), plus one required cluster-scoped exception for `Namespace`
(`resourceNames`-pinned). Verified with both positive (Deploy stage's
real commands succeed under the scoped identity) and negative
(secrets, `kube-system`, other namespaces, `ClusterRoleBinding`
creation, delete — all genuinely `Forbidden`) tests.

**Separately**, the pre-existing `containerd.sock` root-dependency
(Build stage's `ctr images import`, failing under the non-root Jenkins
container since Wave 2's earlier buildx work) is now resolved too — a
scoped-sudo attempt was tried first and found structurally impossible
under rootless Podman (container root never maps to real host root),
so the fix is a host-level `containerd` group + `--group-add
keep-groups`, entirely on keycloak-iam-lab's side. `Jenkinsfile` here
needed no change for this part — the `ctr` invocation was always
direct, no `sudo`.

**Result**: build #16 completed `Lint → Test → Build → Deploy` with
`SUCCESS` — the first full green run of this pipeline since Wave 1.
`grc-dashboard` is running `localhost/grc-access-ai:16`, confirmed live
against the cluster, not just from the Jenkins console output.

## /api/launch dispatches a K8s Job, duplicate-campaign bug fixed (2026-08-21)

Refactor of the "Launch New Campaign" button's backend, paired with a
frontend debounce — the actual UX gap this closes was already visible
in the platform's own history before any test was run today, not just
theorized.

### Step 1 — the bug was already sitting in the data

Before writing anything, queried `cert_evidence.db` for the real
campaign history: 13 campaigns, 3 decisions each. Two of them —
`Campaign-20260813-154019` (ids 4 and 5) — have the **identical name**,
launched 271ms apart, each with its own independent set of 3 Bedrock
calls. `campaigns.name` has no unique constraint
(`db/init_db.py`) and the old `/api/launch` derived it from
`datetime.utcnow().strftime('%Y%m%d-%H%M%S')` — one-second resolution.
Confirmed live, not just from history: firing two near-simultaneous
`POST /api/launch` requests against the pre-refactor code reproduced it
immediately (campaign ids 14 and 15, same name, 271ms apart in the new
attempt too, 3 decisions each — 6 real Bedrock calls spent on the
repro, matching this environment's own "seeded mock identities...
continuously launchable" cost posture per the README). The old Flask
serving (`app.run()`, no `threaded=True`, no gunicorn) is
single-threaded — the bug doesn't need real request concurrency, just
two sequential requests landing inside the same UTC second, which a
double-click does easily.

### Step 2 — RBAC: the assumption in the task itself didn't hold

Checked `jenkins-deployer` (the ServiceAccount from the kubeconfig-
scoping work) before assuming it was reusable, as asked. Two real
findings, not one:
- Its Role grants nothing on `batch`/`jobs` at all — would have needed
  extending regardless.
- More importantly, it's the wrong *identity* architecturally.
  `jenkins-deployer`'s token is exported via `kubectl create token`
  into a static kubeconfig mounted into the Jenkins Podman container —
  a host-level CI identity authenticating from outside the cluster.
  `grc-dashboard` is a real in-cluster Pod; the idiomatic mechanism is
  its own ServiceAccount's auto-mounted, cluster-managed token via
  `load_incluster_config()`, not a second workload reusing a CI tool's
  long-lived exported credential. `grc-dashboard`'s Deployment also had
  no `serviceAccountName` at all before this — it ran as the
  namespace's `default` SA, which has zero RBAC bindings, so this pod
  had no K8s API access whatsoever until now.

Built a dedicated `grc-dashboard` ServiceAccount + Role + RoleBinding
(`k8s/rbac/grc-dashboard.yaml`): `create, get, list, watch` on
`batch`/`jobs` only, nothing else. No `delete` — the Job template's
`ttlSecondsAfterFinished` handles cleanup so the Role never needs it
(see below for why that value is 60s, not the more typical 300s). No
`update`/`patch` — the dashboard never modifies a Job once created.

### Step 3 — dispatch design, reusing the existing Job template

`k8s/certifier/job.yaml` already existed (Wave 1) as a standalone,
manually-triggered way to run a campaign, and its own header comment
already flagged this exact refactor as a deferred decision. Rather than
hand-coding a second pod spec in Python that could drift from it,
`_build_campaign_job_manifest()` in `dashboard/app.py` loads and
lightly patches that same file at runtime (label added, campaign name
passed as `args`) — one source of truth for the Job's image, env,
volumes, and resources either way.

`requirements.txt` gained `kubernetes==36.0.3` (in-cluster API client)
and `PyYAML==6.0.3` (parses the template) — both resolved via a real
isolated-venv install + freeze diff against the existing lock, not
hand-guessed, so the exact correct transitive dependency set landed
(`aiohttp`, `oauthlib`, `websocket-client`, etc.).

### Step 4 — two real bugs found running this for real, not assumed working

**NetworkPolicy blocked the K8s API server.** First live test failed:
`MaxRetryError` / connection refused dialing `10.43.0.1:443`
(`kubernetes.default.svc`'s ClusterIP). `grc-dashboard-network-policy`
(Wave 2, NetworkPolicy hardening) explicitly excludes `10.43.0.0/16`
from its broad AWS egress rule, on purpose, to prevent that rule from
doubling as an accidental in-cluster bypass — this pod genuinely had no
path to the K8s API before today, for a reason unrelated to this task.
Added an ipBlock rule for the literal ClusterIP — still refused. Traced
it to the actual cause via live iptables/ipset inspection (not
guessed): this cluster's NetworkPolicy controller (k3s's bundled
kube-router-based implementation) evaluates egress **after**
kube-proxy's Service DNAT, so by the time the policy chain sees the
packet, the destination is no longer the ClusterIP — confirmed via
`kubectl get endpoints kubernetes -n default`: the real backend is
`DENYLIST_ENTRY_24:6443`, this VM's own LAN IP. Rule changed to allow that
instead; confirmed working via a direct socket test before retrying
the actual endpoint. Documented at length in
`k8s/ingress/network-policy.yaml` itself — a real, non-obvious
implementation detail of this specific controller that isn't apparent
from the K8s NetworkPolicy API docs.

**The RBAC scope was one grant too narrow, in a subtle way.** The
`/api/campaign-status/<job_name>` endpoint used
`read_namespaced_job_status`, which hits the `jobs/status`
*subresource* — RBAC treats that as a distinct resource from `jobs`,
so it got a real `Forbidden`, not a guess. Fixed by switching to plain
`read_namespaced_job` (same response body, status included, already
covered by the existing `get` grant) rather than widening the Role —
kept the grant at exactly what step 2 designed, not what the first
implementation attempt happened to call.

With both fixed, a real launch went Lint-equivalent (dispatch) through
to a completed campaign: `grc-campaign-run` Job, 14–16s runtime, 3 real
Bedrock-generated CERTIFY/REVOKE decisions with genuine rationale text
written to `cert_evidence.db`, `/api/campaign-status` correctly
reporting `active` while running and `succeeded` on completion.

### Step 5 — the double-click test caught a second real bug: the first fix was itself racy

Re-ran the exact same tight-timing repro from Step 1 against the *new*
Job-dispatch code, expecting it to be fixed. It wasn't: two Jobs
(`grc-campaign-run-v6p9x`, `grc-campaign-run-czcsn`) both got created 4ms
apart, both ran to completion — the original bug, faithfully
reproduced one layer up. Root cause: the server-side guard was
`list_namespaced_job` (any Job with the shared label, `status.active >
0`?) followed by `create_namespaced_job` — a classic TOCTOU race. A
freshly created Job's `status.active` isn't populated synchronously by
the Job controller, so two requests close enough together both pass
the "is one already running?" check before either Job's status catches
up. Proving this live (not just reasoning about it) is what caught it
— the first design looked correct on paper and passed a
comfortably-spaced test.

**Real fix**: switched the dispatched Job from `generateName` back to
the template's original fixed name (`grc-campaign-run`). Kubernetes
enforces object-name uniqueness atomically at the API server (backed
by etcd), so of two concurrent `create` calls for the same name exactly
one can ever succeed — no window, no separate lock object, no extra
RBAC grant. `/api/launch` keeps the list-based pre-check purely for a
fast, friendly error message in the common case, but the actual
guarantee is `create_namespaced_job`'s own `409 AlreadyExists`,
explicitly caught and turned into the same clean error response. This
also means a CLI/Jenkins-triggered run (`kubectl create -f
k8s/certifier/job.yaml`, same fixed name) now atomically blocks a
concurrent dashboard launch too, not just dashboard-vs-dashboard —
broader than what was asked, essentially free from the same mechanism.

Tradeoff, documented rather than silently accepted: a fixed name means
the "slot" stays taken for as long as the *finished* Job lingers before
`ttlSecondsAfterFinished` garbage-collects it — a launch attempt in
that window gets a false 409 even though nothing is running.
`ttlSecondsAfterFinished` set to 60s (not the more typical 300s)
specifically to bound this, rather than granting `grc-dashboard` a
`delete` verb to close the window entirely — not worth the extra grant
for a single-operator tool where back-to-back launches within a minute
aren't a real workflow.

**Re-tested after the fix, same exact tight-timing method**: one
request got `202` (`job=grc-campaign-run`), the other got `409` with
"lost the race with another launch" — the actual backstop path firing,
confirmed via the response body, not inferred. Only one Job object
existed afterward, ran to completion, and exactly one campaign row
landed in the database under that dispatch's name. Real fix, verified
with the same rigor that caught the first attempt's race.

### Frontend debounce

Client-side: the button disables itself synchronously on click (before
the network round-trip), re-labels through `Dispatching...` →
`Running...`, and polls `/api/campaign-status/<job_name>` every 2s
until `succeeded`/`failed`, then reloads. This alone doesn't stop a
second real request from a different tab or client — that's what
Step 5's server-side fix is for; the two are deliberately layered, not
either/or.

### Summary of what changed

- `dashboard/app.py` — `/api/launch` dispatches a Job instead of
  calling `launch_campaign()` in-process; new
  `/api/campaign-status/<job_name>`; debounced button + polling JS.
- `k8s/certifier/job.yaml` — shared `app=grc-campaign-run` label,
  `ttlSecondsAfterFinished: 60`, header comment updated with the
  fixed-name-as-lock rationale.
- `k8s/rbac/grc-dashboard.yaml` (new) — ServiceAccount + Role
  (`batch`/`jobs`: create/get/list/watch only) + RoleBinding.
- `k8s/dashboard/deployment.yaml` — `serviceAccountName: grc-dashboard`.
- `k8s/ingress/network-policy.yaml` — egress rule for the K8s API
  server's real (post-DNAT) backend, `DENYLIST_ENTRY_24:6443`.
- `requirements.txt` — `kubernetes==36.0.3`, `PyYAML==6.0.3`, and their
  real transitive dependencies.

## Per-workload ServiceAccount audit — last remaining Wave 2 item (2026-08-21)

Companion audit to keycloak-iam-lab's own (full detail and the one real
RBAC finding — Keycloak's own StatefulSet — live in that repo's
`docs/WAVE2_BUILD_LOG.md` §17). This namespace's result was simpler:
every `default`-running workload here genuinely doesn't call the K8s
API, confirmed against each one's actual config/code rather than
assumed.

### Audit table

| Workload | Kind | Before | Calls K8s API? | After |
|---|---|---|---|---|
| `grc-dashboard` | Deploy | `grc-dashboard` | Yes — Job dispatch | Unchanged, already correct (this Wave, earlier) |
| `grafana` | Deploy | `default` | No (Prometheus + sqlite datasources only) | `automountServiceAccountToken: false` |
| `oauth2-proxy` | Deploy | `default` | No (pure OIDC, cookie sessions — checked its actual args, no Kubernetes-backed session store) | `automountServiceAccountToken: false` |
| `prometheus` | Deploy | `default` | No (`static_configs` only) | `automountServiceAccountToken: false` |
| `pushgateway` | Deploy | `default` | No (passive HTTP receiver) | `automountServiceAccountToken: false` |
| `cert-db` | StatefulSet | `default` | No (busybox mount holder) | `automountServiceAccountToken: false` |
| `grc-campaign-run` | Job template | `default` (unset) | No — confirmed against `cert_engine.py`: Keycloak Admin API + Bedrock + SNS + SQLite only, zero K8s calls | `automountServiceAccountToken: false`, applies to both trigger paths since `dashboard/app.py`'s `_build_campaign_job_manifest()` loads this file as-is |

### Applied and verified

All five Deployments + the StatefulSet rolled out cleanly
(`kubectl rollout status`, all succeeded). Full functional pass after:

- Grafana: `/api/health` OK, dashboard listing OK.
- Prometheus: all 3 scrape targets (`grc-dashboard`,
  `kube-state-metrics`, `pushgateway`) reporting `up`.
- A real end-to-end campaign launch through the dashboard's `/api/launch`
  (the same Job-dispatch path from the earlier refactor this Wave):
  `202` → `active` → `succeeded`, campaign id 22 written to
  `cert_evidence.db` — confirms the certifier Job's own
  `automountServiceAccountToken: false` didn't break anything, since it
  never needed K8s API access in the first place.

## Open items

- **`JobFailed` and `BedrockErrorSpike` alert rules defined but not
  live-fired.** Both loaded successfully and show `state: ok` in
  Prometheus's `/api/v1/rules` (syntactically and semantically valid,
  same rule-group mechanics as `PodCrashLooping` which *was* live
  ​-tested), but forcing a real Job failure or a real Bedrock error
  spike wasn't attempted this session — more invasive than the
  crash-loop test the task itself suggested as the demo vehicle. Worth
  a deliberate live test before relying on either for a recording.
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

Correction (2026-11-01): `JobFailed` and `BedrockErrorSpike` were later live-fired; see the entries at lines 264 to 414 of this file.
