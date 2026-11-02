# ADR-0001: Verification methodology — live proof and negative testing over config review

**Status:** Accepted

## Context

This is the first ADR in this repo (`docs/adr/` didn't exist before
it), but the practice it documents isn't new — it's the consistent
pattern across this repo's `docs/WAVE2_BUILD_LOG.md`, worth naming
explicitly now rather than leaving implicit. The companion
`keycloak-iam-lab` repo has the same ADR
(`docs/adr/0004-verification-methodology.md`), grounded in its own
real examples; this one is grounded in this repo's.

The problem this addresses: infrastructure and application changes
here are easy to under-verify. A `NetworkPolicy` rule, an RBAC grant,
a race-condition fix, or a scoped ServiceAccount can all look correct
in the diff while being subtly wrong in ways that only surface under a
real request, a real denial attempt, or the exact timing that broke a
prior version. More than once this Wave, that gap — between "the code
looks right" and "it's been shown to actually work" — is where the
real bug turned out to live.

## Decision

Five verification habits, adopted as standing practice, each grounded
in a real instance from this repo's own build log:

### 1. Negative-test every grant or policy, not just the positive case

A policy is only proven once you've shown what it refuses, under a
real connection attempt, not inferred from the rule text.

- **NetworkPolicy** (`## Applied and tested`, keycloak-iam-lab's
  Wave 2 NetworkPolicy pattern applied here): after scoping
  `grc-dashboard` and `oauth2-proxy` to their real ingress/egress
  paths, a throwaway `curlimages/curl` pod with no matching labels
  was actually run against `grc-dashboard.grc-p1.svc.cluster.local:5001`
  and `oauth2-proxy.grc-p1.svc.cluster.local:4180` directly —
  `HTTP 000` (connection refused/timeout) on both — confirming the
  default-deny was real and enforced, not just applied and assumed.

### 2. Live verification over config review

- **oauth2-proxy's egress rule** (`## Applied and tested`): oauth2-proxy's
  image has no shell to exec into, and its running pod's existing
  connection to Keycloak predated the new NetworkPolicy — an
  already-open connection wouldn't have proven the new egress rule
  worked, only that an old one had. Forced a real test instead:
  `kubectl rollout restart deployment oauth2-proxy`, then confirmed
  the fresh pod's readiness probe passed (which itself requires a
  successful OIDC discovery call) and its logs showed `Performing OIDC
  Discovery...` succeeding with no errors — proof from a pod that had
  never had the old connection to fall back on.
- **The NetworkPolicy egress-after-DNAT discovery** (`/api/launch`
  dispatches a K8s Job, Step 4): when an `ipBlock` rule for the K8s
  API server's ClusterIP didn't work, the cause wasn't guessed from
  the NetworkPolicy docs — it was found by inspecting the live
  iptables/ipset state directly on the node (`sudo ipset list`, `sudo
  iptables-save`), confirming the populated ipset actually contained
  the intended CIDR and still didn't match, which is what led to
  checking `kubectl get endpoints kubernetes -n default` and finding
  the real post-DNAT backend. The corrected rule was then confirmed
  with a direct raw-socket connectivity test *before* retrying the
  actual `/api/launch` endpoint — proving the network path first,
  separately from the application logic on top of it.

### 3. Re-test under the exact conditions that broke a prior attempt

- **`/api/launch`'s duplicate-campaign fix was itself racy on the
  first attempt** (`/api/launch dispatches a K8s Job`, Step 5): the
  original bug (two campaigns from one double-click) was reproduced
  live before any fix — real data even showed it had already happened
  organically (campaign ids 4 and 5, identical name, 271ms apart).
  The first fix (Job dispatch + a `list_namespaced_job`-then-`create`
  in-flight check) was re-tested against the *exact same tight
  near-simultaneous timing* that reproduced the original bug —
  and failed the same way: two Jobs created 4ms apart, both ran to
  completion. The check looked correct on paper (and passed a
  comfortably-spaced test) but was a TOCTOU race — a freshly created
  Job's `status.active` isn't populated synchronously. The real fix
  (a fixed Job name, using Kubernetes' own atomic object-creation
  uniqueness as the guard) was verified by re-running that identical
  tight-timing test again: one `202`, one `409` ("lost the race"),
  exactly one Job and one campaign row. Not "it works now" — "it
  survives the specific thing that broke the last version."

### 4. Correct your own claims when evidence contradicts them, in the open

- **The NetworkPolicy ipBlock rule that didn't work** (`k8s/ingress/network-policy.yaml`,
  Wave 2 addendum): the first fix for `/api/launch`'s K8s API egress
  failure — an `ipBlock` rule for `10.43.0.1/32:443`, the
  `kubernetes.default.svc` ClusterIP — was applied and directly
  disproven (still refused). Rather than quietly replace it with the
  working rule, the manifest's own comment documents the wrong attempt,
  why it looked reasonable, and why it failed (this cluster's
  NetworkPolicy controller enforces egress *after* Service DNAT, so
  the ClusterIP a rule is written against never appears in the actual
  packet) — left in place so the next person adding a similar rule
  here doesn't repeat the same dead end.

### 5. Follow the investigation to the real root cause, even when it changes the plan

- **The kubeconfig reframing** (`Jenkins cluster access scoped,
  containerd.sock resolved`): the task was "fix the `containerd.sock`
  permission." Investigating it surfaced that the kubeconfig mounted
  into the Jenkins container was byte-identical to the cluster's own
  `k3s.yaml` — full cluster-admin, not a scoped credential. That,
  not the socket, was the actual security boundary, and it's this
  repo's own `k8s/rbac/jenkins-deployer.yaml` that resulted: a
  ServiceAccount + Role scoped to exactly the 7 resource kinds and
  one `Namespace` exception the `Jenkinsfile`'s `Deploy` stage
  genuinely uses — designed only after the audit of what the pipeline
  actually calls, not what it might plausibly need.
- **The RBAC identity question for `/api/launch`** (Step 2): the plan
  was to reuse `jenkins-deployer` for the dashboard's new Job-dispatch
  need. Checking it first (rather than assuming reuse was fine) found
  two real problems, not one: that Role grants nothing on `batch`/`jobs`
  at all, and more fundamentally `jenkins-deployer` is the wrong
  *identity* — a token exported into a static kubeconfig for a
  host-level CI container, not something an in-cluster pod should
  share. `grc-dashboard` also had no ServiceAccount at all before
  this (`default`, zero RBAC bindings) — a fact that only surfaced
  because the assumption was checked instead of taken on faith.

## Consequences

- **Slower, and the build log entries are long.** Every citation above
  is time a "the diff looks right" pass wouldn't have spent. Accepted
  deliberately: in this repo's own history, that time is what caught a
  wrong-identity RBAC reuse, a racy duplicate-launch fix, and a dead
  NetworkPolicy rule before any of them shipped as the final answer.
- **Verification artifacts belong in the build log alongside the
  change**, not just the final passing state — negative-test output,
  the exact repro timing, the wrong attempt and why it failed. This is
  why `docs/WAVE2_BUILD_LOG.md` documents dead ends, not just
  successes.
- **Not a correctness guarantee.** This catches a specific, recurring
  failure mode — infrastructure that looks correct but was never
  exercised against a real denial, a real restart, or the real timing
  that broke a prior version — not a substitute for design review, and
  it doesn't cover failure modes that only appear under production
  load or scale this lab doesn't reproduce.
- New work in this repo is expected to hold itself to the same five
  habits and to cite the specific verification performed (command,
  output, section) rather than assert that something was verified.
