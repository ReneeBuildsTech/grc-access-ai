# grc-access-ai — AI-Hardened Access Certification Platform

> **Portfolio context:** This project is part of the [ReneeBuilds Identity & Compliance Platform](https://reneebuilds.com).
> Previous: [iam-auditor-ai](https://github.com/ReneeBuildsTech/iam-auditor-ai) · Next: [grc-compliance-monitor](https://github.com/ReneeBuildsTech/grc-compliance-monitor)
> grc-access-ai establishes the identity certification pipeline and shared AWS infrastructure that grc-compliance-monitor extends with drift detection and rotation enforcement.

---

## Portfolio Summary

Access certification is a mandatory PCI DSS control — but most implementations are manual, periodic, and audit-theater. grc-access-ai replaces that pattern with a continuously launchable, AI-driven certification pipeline that pulls live identity and MFA state from Keycloak 26, invokes Amazon Bedrock to render CERTIFY / REVOKE verdicts with explicit PCI DSS citations, writes tamper-evident audit evidence to SQLite, and fires SNS alerts on every non-compliant identity.

The result is a certification campaign that produces QSA-ready audit artifacts on demand — not quarterly.

**Key capabilities:**
- **AI-powered certification decisions** — Bedrock (Claude Sonnet 4.6) renders CERTIFY / REVOKE verdicts with mandatory PCI DSS Req 8.4.2 citations per decision
- **Parallel inference pipeline** — `ThreadPoolExecutor(max_workers=5)` processes all identities concurrently; eliminates sequential blocking on Bedrock latency
- **Prompt injection protection** — `_sanitize_input()` strips injection patterns before invocation; `_parse_recommendation()` includes negation detection to prevent false CERTIFY on adversarial phrasing
- **Audit evidence, append-only by convention (the code never issues UPDATE or DELETE)** — append-only SQLite `cert_decisions` table with schema pre-flight validation before every campaign write
- **REVOKE alerting** — SNS email notification fires on every non-compliant identity within the campaign run
- **Flask reviewer dashboard** — campaign table with CERTIFY / REVOKE badges; routes: `GET /` (campaign table), `POST /api/launch` (creates the campaign Job), `GET /api/campaign-status/<job_name>` (Job status), `GET /metrics` (Prometheus metrics), `GET /api/decisions` (latest 100 decisions as JSON)

---

## Verification Standard

Changes to the Kubernetes manifests, RBAC grants, NetworkPolicies and Job dispatch are held to the same rule: a config that "looks right" isn't verified until it's been proven against a real denial attempt, a real restart, or the exact conditions that broke a prior version of it. The `/api/launch` duplicate-campaign fix, for example, was itself racy on the first attempt — caught only by re-running the exact tight-timing double-click that broke the original bug, not by a comfortably-spaced retest. RBAC grants and NetworkPolicies get negative-tested, not just applied, and when a first fix attempt turns out wrong (a NetworkPolicy rule that didn't actually work, an RBAC identity that was reused on assumption rather than checked), that's documented as a correction in the build log, not quietly replaced. Full methodology and the real examples behind it: [ADR-0001](docs/adr/0001-verification-methodology.md).

---

## Threat Model

**Adversary:** An insider threat or compromised identity attempting to retain access to the simulated CDE after their role or MFA posture has changed — exploiting infrequent or manual review cycles.

**Attack vector addressed:** Stale, uncertified accounts with active CDE access that would pass a point-in-time audit but represent persistent unauthorized access between review cycles.

**Detection / prevention boundary:** grc-access-ai detects MFA non-compliance and flags identities for revocation at campaign launch. It does not enforce revocation in Keycloak directly — REVOKE decisions are surfaced to a human reviewer via the Flask dashboard and SNS alert.

**Out of scope:** Real-time session termination, privilege escalation detection (covered in iam-auditor-ai), and rotation enforcement (covered in grc-compliance-monitor).

---

## Simulated Environment Scope

> **CDE Boundary Definition** *(PCI DSS Req 12.5.2)*

| Scope Element | Simulated Value | Production Equivalent |
|---|---|---|
| Identity boundary | `fintech-lab` Keycloak 26 realm | Entra ID / Okta tenant scoped to payment systems |
| User population | `alice` · `bob` · `carol` (seeded identities) | CDE-scoped employee and service accounts |
| MFA signal | Keycloak `CONFIGURE_TOTP` required action state | Phishing-resistant MFA enforcement via IdP |
| Network boundary | localhost · RHEL 10 VM (Hyper-V) | Segmented CDE VPC with identity perimeter |
| IAM boundary | `GRCPlatformPolicy` — this repo needs Bedrock + SNS + SSO read (the live shared policy is broader) | Production least-privilege role scoped to CDE operations |
| Data classification | Seeded mock identities — no live PAN data | Live cardholder data environment |

**Mock data:** Keycloak `fintech-lab` realm is seeded with three identities at deployment. MFA state is deliberately varied to produce both CERTIFY and REVOKE outcomes for demonstration.

```bash
# Verify seeded identity and MFA state
python3 -c "
from certifier.cert_engine import get_admin_client
kc = get_admin_client(realm_name='fintech-lab')
for u in kc.get_users({}):
    print(u['username'], u.get('requiredActions', []))
"
```

---

## Operational Architecture

```
┌─────────────────────────────────────────────────────────────────────┐
│                     Identity Backend                                │
│           Keycloak 26.2.4 · <iam-host> · localhost:8443             │
│                                                                     │
│  fintech-lab realm ──► TOTP enforcement ──► Postgres 16 backend     │
│  (alice · bob · carol)   CONFIGURE_TOTP        kc-postgres:5432     │
└─────────────────────────────────┬───────────────────────────────────┘
                                  │ users + MFA status
                                  ▼
┌─────────────────────────────────────────────────────────────────────┐
│                     Certification Engine                            │
│         certifier/cert_engine.py · Python 3.12                      │
│         ThreadPoolExecutor(max_workers=5)                           │
│                                                                     │
│  _sanitize_input() ──► <compliance_context> prompt ──► Bedrock      │
│  _parse_recommendation()   CERTIFY / REVOKE verdict                 │
│  _truncate_at_sentence()   PCI DSS Req 8.4.2 citation required      │
└─────────────────────────────────┬───────────────────────────────────┘
                                  │ decisions + REVOKE list
                                  ▼
┌─────────────────────────────────────────────────────────────────────┐
│                        AWS Backend                                  │
│              us-east-1 · IAMAdmin / GRCPlatformPolicy               │
│                                                                     │
│  Amazon Bedrock              Amazon SNS             SQLite          │
│  claude-sonnet-4-6       okta-siem-alerts       cert_evidence.db    │
│  us. inference profile   REVOKE email alerts    campaigns/decisions │
└─────────────────────────────────┬───────────────────────────────────┘
                                  │ audit evidence
                                  ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    Flask Control Plane                              │
│            dashboard/app.py · http://<internal-host-ip>:5001        │
│                                                                     │
│  Reviewer UI              REST API            GitHub                │
│  campaign table        POST /api/launch    ReneeBuildsTech          │
│  CERTIFY/REVOKE badges  GET /api/decisions  grc-access-ai · main    │
└─────────────────────────────────────────────────────────────────────┘

Compliance controls: PCI DSS v4.0 Req 8.4.2 · NIST SP 800-53 IA-5 · SI-10 · AC-6

          ▼ (grc-compliance-monitor forward)
┌─────────────────────────────────────────────────────────────────────┐
│  grc-compliance-monitor                                             │
│  ReneeBuildsTech/grc-compliance-monitor · Req 6.4.3 + Req 10.4.1.1  │
└─────────────────────────────────────────────────────────────────────┘
```

---

## Component Breakdown

- **Cert engine** (`certifier/cert_engine.py`) — pulls users and MFA status from Keycloak via admin API; fans out parallel Bedrock inference via `ThreadPoolExecutor`; writes decisions to SQLite; fires SNS REVOKE alerts. Entry point: `launch_campaign(campaign_name: str) -> int`.
- **Input hardening** (`_sanitize_input()`) — strips common prompt injection patterns before Bedrock invocation; prevents adversarial user display names from manipulating verdict output.
- **Output parser** (`_parse_recommendation()`) — extracts CERTIFY / REVOKE from Bedrock response with negation detection; defaults to REVOKE on ambiguous or failed inference — fail-secure posture.
- **Evidence writer** — `_truncate_at_sentence()` bounds rationale text to prevent unbounded SQLite writes; schema pre-flight validates `cert_decisions` columns before every campaign.
- **Flask dashboard** (`dashboard/app.py`) — reviewer UI with campaign table; routes: `GET /` (campaign table), `POST /api/launch` (creates the campaign Job), `GET /api/campaign-status/<job_name>` (Job status), `GET /metrics` (Prometheus metrics), `GET /api/decisions` (latest 100 decisions as structured JSON for downstream consumption).
- **DB initializer** (`db/init_db.py`) — creates `campaigns` and `cert_decisions` tables idempotently; safe to re-run.

---

## Technology Stack

| Layer | Technology | Justification |
|---|---|---|
| Language | Python 3.12 | Type hint support; native `concurrent.futures` for parallel Bedrock calls |
| Web framework | Flask 3.x | Lightweight reviewer UI; no ORM overhead needed for SQLite-backed campaign state |
| Identity backend | Keycloak 26.2.4 (podman) | Open-source IdP replicating Okta / Entra ID behavior without vendor licensing |
| Identity store | Postgres 16 (podman) | Keycloak backend; avoids embedded H2 limitations |
| AI / ML | Amazon Bedrock — Claude Sonnet 4.6 | Structured compliance reasoning with citation enforcement via prompt engineering |
| Evidence store | SQLite (`db/cert_evidence.db`) | Append-only audit ledger; zero external dependency for portability |
| Alerting | Amazon SNS | Shared alerting channel reused across grc-compliance-monitor, iam-auditor-ai, and GRC platform |
| IAM | `GRCPlatformPolicy` | This repo needs Bedrock invoke, SNS publish and SSO read only (`grc-platform-policy.json`, no wildcard actions); the live shared policy is broader |
| Config | python-dotenv | Secrets isolated to `.env`; never in source control |
| Runtime | RHEL 10 VM (Hyper-V) | Consistent platform across all portfolio projects |

> This pipeline is built in open-source tooling with AI-assisted verdicts in place of rule-engine-only automation.

---

## v1 → v2 Architectural Hardening

| Vector | v1 Naive | v2 Hardened |
|---|---|---|
| Generation trigger | Runtime GET on every page load | `launch_campaign()` — upstream, once per campaign |
| Execution model | Sequential, blocking per user | `ThreadPoolExecutor` parallel pool |
| Timeout risk | High — Bedrock latency × user count | Neutralized — runtime reads local DB, not Bedrock |
| Advisory state | Volatile — regenerated on each request | Append-only by convention — fixed at campaign launch |
| Error fallback | Unhandled exception | REVOKE default on any Bedrock failure — fail-secure |
| Input validation | None | `_sanitize_input()` strips injection patterns pre-invocation |
| Output validation | String match only | Negation detection prevents false CERTIFY |

---

## Compliance & Security Controls

| Control | Implementation | File | Framework |
|---|---|---|---|
| MFA enforcement | `CONFIGURE_TOTP` required action on all non-admin users | Keycloak realm config | PCI DSS Req 8.4.2 |
| AI certification decisions | Bedrock CERTIFY / REVOKE with mandatory Req 8.4.2 citation | `certifier/cert_engine.py` | PCI DSS Req 8.4.2 |
| Prompt injection protection | `_sanitize_input()` strips injection patterns pre-invocation | `certifier/cert_engine.py` | NIST SP 800-53 SI-10 |
| Output validation | `_parse_recommendation()` with negation detection | `certifier/cert_engine.py` | NIST SP 800-53 SI-10 |
| IAM least privilege | Minimal policy for this repo in `grc-platform-policy.json` (specific actions, no wildcard actions); the live shared `GRCPlatformPolicy` is broader | AWS IAM | NIST SP 800-53 AC-6 |
| MFA authenticator management | TOTP via Keycloak browser flow | Keycloak realm config | NIST SP 800-53 IA-5 |
| Audit evidence, append-only by convention | Append-only SQLite with schema pre-flight validation | `db/init_db.py` · `cert_engine.py` | PCI DSS Req 10.5 |
| REVOKE alerting | SNS publish on every non-compliant decision | `certifier/cert_engine.py` | PCI DSS Req 10.8 |
| Fail-secure default | REVOKE returned on Bedrock error or ambiguous output | `certifier/cert_engine.py` | NIST SP 800-53 SI-17 |
| No secrets in source control | `.env` gitignored; `.env.example` placeholders only | `.gitignore` | General hygiene |

---

## Regulatory Framework Alignment

| Framework | Control ID | Control Name | Implementation |
|---|---|---|---|
| **PCI DSS v4.0** | Req 8.4.2 | MFA for CDE access | `CONFIGURE_TOTP` enforced on `fintech-lab` realm; Bedrock verdicts cite this requirement explicitly per decision |
| | Req 10.5 | Protect audit logs | Append-only SQLite `cert_decisions`; schema pre-flight prevents structural tampering |
| | Req 10.8 | Alert on control failures | SNS fires on every REVOKE — non-compliant identity flagged within campaign runtime |
| **NIST SP 800-53 r5** | IA-5 | Authenticator Management | `CONFIGURE_TOTP` required action enforced on all `fintech-lab` realm users |
| | SI-10 | Information Input Validation | `_sanitize_input()` + `_parse_recommendation()` guard Bedrock invocation and output parsing |
| | AC-6 | Least Privilege | Minimal policy in `grc-platform-policy.json` limited to Bedrock invoke, SNS publish, SSO / Identity Store read; the live shared `GRCPlatformPolicy` is broader |
| | SI-17 | Fail-Safe Procedures | REVOKE returned as default on any Bedrock failure — no silent pass-through on error |

> **QSA Evidence Pointer:** Primary audit artifacts for this project:
> - `db/cert_evidence.db` → `cert_decisions` table — decision record per identity with AI rationale and PCI citation
> - `db/cert_evidence.db` → `campaigns` table — campaign metadata with launch timestamp and operator identity
> - SNS delivery log — REVOKE alert delivery confirmation per non-compliant identity

---

## Known Limitations & Production Delta

> This section documents architectural gaps between the simulation and a production deployment — a required conversation in any QSA assessment.

| Limitation | Current State | Production Remediation |
|---|---|---|
| Revocation enforcement | REVOKE decisions are advisory — no automated Keycloak account disable | Integrate Graph API / Keycloak Admin API to suspend flagged accounts on REVOKE verdict |
| Identity population | Three seeded mock users in `fintech-lab` realm | Full directory sync from HR system of record via SCIM provisioning |
| MFA signal fidelity | Binary TOTP enrolled / not enrolled | Phishing-resistant MFA (FIDO2 / passkey) verification with authenticator assurance level |
| Bedrock availability | Single-region inference; no retry backoff | Cross-region inference profile with exponential backoff and dead-letter queue |
| SQLite at scale | Single-file DB suitable for simulation | Migrate to RDS PostgreSQL with row-level audit triggers for production volume |
| Reviewer authentication | Flask dashboard unauthenticated when run locally; gated by OIDC through oauth2-proxy in the cluster (`k8s/ingress/oauth2-proxy.yaml`) | OIDC-protected dashboard behind Entra ID Conditional Access policy |

---

## AI Security Forward-Link

grc-access-ai generates structured, per-identity certification decisions with AI-rendered rationale and compliance citations. In a future iteration, this output feeds an **AI-assisted identity risk scoring layer** that:
- Builds a **behavioral baseline per identity** — tracking certification outcome history, MFA drift frequency, and access scope changes over time
- Produces **labeled training data** for a supervised classifier distinguishing legitimate access from stale or anomalous credential retention
- Would feed a cross-project Athena layer once one exists for this repo's output (nothing here writes to S3 or Athena today), enabling SQL correlation of certification outcomes against Okta auth failures and IAM privilege escalation events

*Platform trajectory: GRC Engineering → Cloud Security Engineering → AI Security Engineering*

---

## Prerequisites

- AWS account with Bedrock, SNS, and IAM access
- Amazon Bedrock model access enabled for `us.anthropic.claude-sonnet-4-6`
- Python 3.12 with pip
- AWS CLI configured (`aws configure`)
- Keycloak 26 running with `fintech-lab` realm populated (see deployment steps)
- `GRCPlatformPolicy` attached to the operating IAM user

---

## Deployment

```bash
# 1. Clone
git clone https://github.com/ReneeBuildsTech/grc-access-ai.git
cd grc-access-ai

# 2. Virtual environment
python3 -m venv venv && source venv/bin/activate

# 3. Dependencies
pip install -r requirements.txt

# 4. Configure
cp .env.example .env
# Required vars: AWS_REGION, BEDROCK_MODEL_ID, KC_URL, KC_REALM,
#                KC_ADMIN_USER, KC_ADMIN_PASSWORD,
#                KC_CA_CERT, DB_PATH, SNS_TOPIC_ARN, FLASK_PORT
# The oauth2-proxy client secret is set as OAUTH2_PROXY_CLIENT_SECRET
# (k8s/secrets.env.example) and must match the Keycloak client's secret
# AWS credentials are read from the default boto3 credential chain
# (~/.aws/credentials, IAM role, etc.) — not from .env

# 5. Initialize SQLite schema
python3 db/init_db.py

# 6. Start Flask dashboard
python3 dashboard/app.py
# Visit http://localhost:5001
```

---

## Verification

```bash
# Confirm Keycloak is healthy
curl -sk https://localhost:9000/health | jq .

# Confirm fintech-lab realm is live
curl -sk https://localhost:8443/realms/fintech-lab/.well-known/openid-configuration | jq '.issuer'

# Confirm TOTP enforcement on seeded identities
python3 -c "
from certifier.cert_engine import get_admin_client
kc = get_admin_client(realm_name='fintech-lab')
for u in kc.get_users({}):
    print(u['username'], u.get('requiredActions', []))
"

# Run smoke-test campaign
python3 -c "
from certifier.cert_engine import launch_campaign
cid = launch_campaign('Smoke-Test')
print(f'Campaign ID: {cid}')
"

# Verify audit evidence written
sqlite3 db/cert_evidence.db \
  'SELECT username, mfa_status, ai_decision FROM cert_decisions ORDER BY id DESC LIMIT 3;'

# Verify SNS alert fired for REVOKE decisions
# Check SNS subscription email for REVOKE notification
```

---

## Repository Structure

```
grc-access-ai/
├── certifier/
│   ├── __init__.py
│   └── cert_engine.py          # Core certification pipeline — Keycloak · Bedrock · SQLite · SNS
├── dashboard/
│   ├── __init__.py
│   └── app.py                  # Flask reviewer UI + REST API
├── db/
│   └── init_db.py              # SQLite schema initializer — idempotent
├── certs/                      # CA cert (gitignored)
├── logs/                       # Run logs (gitignored)
├── docs/
│   ├── adr/
│   │   └── 0001-verification-methodology.md
│   └── WAVE2_BUILD_LOG.md
├── k8s/                        # Namespace, RBAC, ingress, Prometheus, Grafana, certifier Job
├── scripts/
│   └── record_demo.sh
├── .env.example                # Safe config template — no secrets
├── .gitignore
├── Dockerfile
├── Jenkinsfile
├── grc-platform-policy.json
├── requirements.txt
├── COMPLIANCE.md               # Full control-by-control mapping with evidence pointers
├── THREAT_MODEL.md             # Expanded threat model — maps to PCI DSS Req 12.2
├── ARCHITECTURE.md
├── CHANGELOG.md
├── CONTRIBUTING.md
├── INCIDENTS.md
├── LICENSE.md
└── SECURITY.md
```

---

## Related Projects

| Project | Repo | Relationship |
|---|---|---|
| grc-compliance-monitor | [ReneeBuildsTech/grc-compliance-monitor](https://github.com/ReneeBuildsTech/grc-compliance-monitor) | Consumes grc-access-ai identity baseline; extends with drift detection and MFA rotation enforcement |
| iam-auditor-ai | [ReneeBuildsTech/iam-auditor-ai](https://github.com/ReneeBuildsTech/iam-auditor-ai) | Shares the okta-siem-alerts SNS topic. A joint Athena correlation of IAM risk findings with certification decisions is planned; this repo writes nothing to S3 or Athena today |

- **Author:** [ReneeBuilds.com](https://reneebuilds.com)
- **License:** [MIT](LICENSE.md)
