# Threat Model — grc-access-ai Access Certification Platform

This document is the expanded threat model referenced from README's "Threat Model" summary section and repository-structure tree. It exists to satisfy PCI DSS v4.0 **Req 12.3.1** (targeted risk analysis) with a documented, repeatable analysis — the README section is the summary; this is the underlying analysis.

---

## 1. Scope and assets

**In scope:**

| Asset | Description | Sensitivity |
|---|---|---|
| Keycloak admin credentials (`.env`) | `KC_ADMIN_USER`/`KC_ADMIN_PASSWORD` — read access to `fintech-lab` identity/MFA state | High — this project only reads Keycloak, but leaked admin creds grant full realm control |
| AWS credentials (default boto3 chain) | Whatever identity Bedrock/SNS calls run as | High — scoped by `GRCPlatformPolicy`, but the policy itself has a wildcard gap (see §6) |
| `cert_decisions` / `campaigns` SQLite tables | The immutable certification evidence itself — CERTIFY/REVOKE verdict, rationale, timestamp per identity | High — this **is** the audit evidence; its integrity is the entire point of the project |
| Bedrock prompt content | Identity records (username, role, MFA status) sent to `bedrock-runtime.invoke_model()` | Medium — real usernames and role data, not credentials |
| SNS REVOKE alerts | Campaign name + list of non-compliant usernames | Medium — reveals which identities are currently non-compliant |
| `KC_CA_CERT` (`certs/kc_ca.crt`) | Self-signed CA public cert, scoped to `localhost` | Low — public cert only, no private key committed |
| Flask dashboard (`:5001`) | Reviewer UI + REST API, unauthenticated when run locally | High — see §4, this has no access control when run locally; in the cluster the dashboard is gated by OIDC through oauth2-proxy |

**Out of scope** (see README's Threat Model summary and SECURITY.md's Known Limitations for the production remediation path):
- Real-time session termination in Keycloak — REVOKE verdicts are surfaced to a human reviewer, not auto-enforced
- Privilege escalation detection — covered by a separate project (iam-auditor-ai)
- Rotation enforcement — covered by a separate project (grc-compliance-monitor)

---

## 2. Actors

| Actor | Capability |
|---|---|
| **External attacker (network)** | No initial access; the Flask dashboard is LAN-only (`0.0.0.0:5001` on a private network, not internet-exposed) — must already be on the local network or the host |
| **Anyone on the local network** | Can reach the Flask dashboard directly — **it has no authentication** (see §4). This is this project's single largest gap |
| **Insider with Keycloak admin access** | Could alter a user's MFA state before a campaign runs, changing what verdict that identity receives — this is a data-integrity risk to the certification process itself, not a system compromise |
| **Compromised/malicious identity data** | An attacker who can influence what a Keycloak user record contains (username, attributes) could attempt a prompt-injection attack against the Bedrock certification prompt |
| **Local unprivileged process** | Runs as an unprivileged user on the host; cannot read `.env` (standard file permissions) or `cert_evidence.db` without already having the access that user has |

---

## 3. Trust boundaries

```
┌─────────────────────────────── Local network / host ───────────────────────────────┐
│                                                                                       │
│   ┌──────────────┐  Admin API (TLS, KC_CA_CERT)   ┌────────────────────┐            │
│   │  cert_engine  │───────────────────────────────▶│  Keycloak           │            │
│   │  .py          │◀───────────────────────────────│  fintech-lab realm  │            │
│   └──────┬───────┘   identity + MFA state           └────────────────────┘            │
│          │                                                                            │
│          │ bedrock-runtime.invoke_model()  (boto3 default credential chain)          │
│          ▼                                                                            │
│   ┌──────────────┐                                                                    │
│   │  AWS Bedrock  │  us.anthropic.claude-sonnet-4-6                                  │
│   └──────┬───────┘                                                                    │
│          │ CERTIFY / REVOKE + rationale                                              │
│          ▼                                                                            │
│   ┌──────────────┐   append-only INSERT   ┌────────────────────┐                     │
│   │  cert_engine  │────────────────────────▶│  SQLite            │                    │
│   │  .py          │                         │  cert_evidence.db  │                    │
│   └──────┬───────┘                         └─────────┬──────────┘                     │
│          │ sns.publish() (REVOKE only)                │ read at request time only     │
│          ▼                                             ▼                              │
│   ┌──────────────┐                          ┌────────────────────┐                   │
│   │  Amazon SNS   │                          │  Flask :5001        │◀── ANY LAN client │
│   │  (email)      │                          │  NO AUTHENTICATION  │    (see §4)       │
│   └──────────────┘                          └────────────────────┘                   │
└───────────────────────────────────────────────────────────────────────────────────────┘
```

The **outermost trust boundary is the local network** — nothing in this stack is exposed to the public internet. The **inner boundary that matters most is the Flask dashboard**: unlike Keycloak (TLS + credentials) and AWS (IAM-scoped), Flask has no boundary at all — anyone who can reach port 5001 has full read access to certification evidence and can trigger `POST /api/launch`, which invokes Bedrock and Keycloak on their behalf. A **separate boundary** exists between the certification engine's read-only relationship with Keycloak (it never writes to the realm) and the SQLite evidence store's write path (append-only, one direction).

---

## 4. STRIDE analysis

| Component | Spoofing | Tampering | Repudiation | Info Disclosure | DoS | Elevation of Privilege |
|---|---|---|---|---|---|---|
| **Flask dashboard (`:5001`)** | No authentication when run locally — anyone reaching the port **is** implicitly trusted; there's no identity to spoof because there's no identity check in the first place; in the cluster it is gated by OIDC through oauth2-proxy (`k8s/ingress/oauth2-proxy.yaml`) | Read-only against SQLite for `GET` routes — cannot tamper with evidence directly. `POST /api/launch` can be called repeatedly by anyone who can reach the port when the dashboard is run locally; in the cluster it is gated by OIDC through oauth2-proxy | No request-level logging exists in `dashboard/app.py` beyond what Flask's default dev server prints — whoever triggers a campaign (a LAN-local actor when run locally, an OIDC-authenticated user in the cluster) leaves no attributable record in the application | `GET /api/decisions` and `GET /` expose all certification evidence (real usernames, verdicts, rationale) to anyone who can reach the port when the dashboard is run locally (no access control); in the cluster they are gated by OIDC through oauth2-proxy | `POST /api/launch` triggers a real Bedrock campaign — repeated unauthenticated calls could exhaust Bedrock rate limits or run up cost, with zero rate limiting on this endpoint | N/A — Flask itself has no privilege tiers; every reachable endpoint is equally available to any caller |
| **Keycloak Admin API calls (`cert_engine.py`)** | `KC_CA_CERT`-pinned TLS prevents a network attacker from spoofing the Keycloak endpoint via a MITM | This project only reads (`get_users`, `get_credentials`, `get_realm_roles_of_user`) — it has no code path that writes to Keycloak, so it cannot itself be a tampering vector against the realm | N/A | `.env` holds `KC_ADMIN_PASSWORD` in plaintext; correctly gitignored and never committed (verified) | N/A | This project's Keycloak credentials are full realm-admin — broader than strictly needed for a read-only certification engine (a read-only Keycloak client role would be tighter, but isn't what's configured today) |
| **Bedrock prompt / `_sanitize_input()`** | N/A | An attacker who can set a Keycloak user's `username` or attribute fields to include injection patterns (`ignore previous`, `system:`, etc.) has those patterns stripped before the prompt is built — mitigated | N/A | Identity data (username, role) is sent to Bedrock — same AWS account, not a third party, so this isn't cross-boundary disclosure, but it's real PII regardless | N/A | A successful prompt injection that survived `_sanitize_input()` could theoretically manipulate `_parse_recommendation()`'s output — negation detection (§ARCHITECTURE.md) is the second layer of defense here, not the only one |
| **SQLite evidence (`cert_evidence.db`)** | N/A | No `UPDATE`/`DELETE` exists in the codebase (verified via grep) — an attacker would need direct filesystem access to the `.db` file to tamper, at which point they already have local-user-level access to the host | Schema pre-flight (`launch_campaign()` validates required columns before every write) catches accidental schema drift, but does **not** detect direct SQLite file tampering by someone with filesystem access — **no checksum/tamper-evidence mechanism exists today** (see §6) | `cert_evidence.db` is gitignored, never committed; correctly excluded from version control | N/A | N/A |
| **SNS REVOKE alerts** | Publishing requires valid AWS credentials scoped by `GRCPlatformPolicy` — an attacker without those credentials cannot spoof an alert | N/A | SNS delivery itself is AWS's problem, not this project's — outside this project's control boundary | Alert payload (campaign name + REVOKE usernames) goes to whatever email is subscribed to `okta-siem-alerts` — shared topic with other portfolio projects, so subscription management is a shared responsibility outside this repo | N/A | N/A |

---

## 5. Attack scenario walkthroughs

**Scenario A — Anyone on the LAN opens `http://<host>:5001` and reads all certification evidence.**
No mitigation exists today. This is the most realistic, lowest-effort attack against this project as currently built — no exploit needed, just network reachability. **Not mitigated; tracked as the top item in §6.**

**Scenario B — Attacker attempts prompt injection via a Keycloak username field.**
`_sanitize_input()` strips known injection patterns before the identity record reaches the Bedrock prompt. `_parse_recommendation()`'s negation detection provides a second layer specifically against responses that get talked into a false CERTIFY. Neither is foolproof against a sufficiently novel injection phrasing, but the fail-safe default (`_call_bedrock()` exceptions → `REVOKE`) means the failure mode of a *broken* parse is "flag for human review," not "silently certify a compromised account." **Reasonably mitigated for this lab's threat level.**

**Scenario C — Attacker with local filesystem access edits `cert_evidence.db` directly to change a REVOKE verdict to CERTIFY.**
**Not currently detectable.** Schema pre-flight only checks column structure, not row-level content integrity. This is a real gap for a project whose entire value proposition is tamper-evident audit evidence — flagged in §6 as the second-highest-priority follow-up after dashboard authentication.

**Scenario D — Attacker floods `POST /api/launch`.**
No rate limiting exists. Each call is a real Bedrock campaign against all Keycloak users — repeated calls could run up AWS cost and/or hit Bedrock throttling limits, denying legitimate use. **Not mitigated.**

---

## 6. Residual risks / known gaps

Ranked by priority, cross-referenced to SECURITY.md's Known Limitations where a remediation path is already documented:

1. **Flask dashboard has no authentication at all** (Scenario A). SECURITY.md documents this as a known limitation with a production path (AWS Cognito or API Gateway + IAM) but it remains unaddressed as of this writing. This is this project's single highest-priority gap.
2. **No tamper-evidence mechanism on `cert_evidence.db`** (Scenario C) — a genuine gap surfaced by writing this document, not previously tracked anywhere in this repo's docs. Recommended follow-up: the same SHA-256-checksum-on-write pattern used elsewhere in this portfolio (e.g., pam-sim's `rotation.hash`), or SQLite-level `INSERT`-only file permissions enforced outside the application layer.
3. **No rate limiting on `POST /api/launch`** (Scenario D) — not previously tracked.
4. **`BedrockInference` IAM permission uses a wildcard resource ARN** — already documented in SECURITY.md and README's Compliance table as a known gap; production remediation is scoping to the specific model ARN.
5. **Keycloak credentials used by this project are full realm-admin**, broader than the read-only access this project's actual code path needs — not previously tracked; a dedicated read-only Keycloak client role would tighten this.

---

## 7. Review cadence

This threat model should be re-reviewed whenever: the Flask dashboard gains a new endpoint, authentication is added (which should trigger updating §4's Flask row), the Bedrock prompt structure changes, or this project's relationship with the shared `fintech-lab` realm or `okta-siem-alerts` SNS topic changes. No fixed calendar cadence is enforced in this lab; production deployments should tie this to the standard annual PCI DSS risk-analysis cycle referenced in Req 12.3.1.
