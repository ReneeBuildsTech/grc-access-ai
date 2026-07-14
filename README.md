# GRC P1 — Access Certification Platform

> **This project is part of a multi-stage security engineering portfolio.**
> GRC P2 (Compliance Monitor) lives at [ReneeBuildsTech/grc_compliance_monitor](https://github.com/ReneeBuildsTech/grc_compliance_monitor).
> P1 establishes the identity certification pipeline and shared AWS infrastructure that P2 extends.

---

## Portfolio Summary

GRC P1 is an AI-hardened access certification pipeline that pulls user and role data from Keycloak 26, evaluates MFA compliance via Amazon Bedrock (Claude Sonnet 4.6), writes immutable audit evidence to SQLite, and fires SNS REVOKE alerts for non-compliant identities. A Flask dashboard on port 5001 provides a reviewer UI and JSON API.

- **AI-powered certification decisions** — CERTIFY / REVOKE verdicts with PCI DSS Req 8.4.2 citations via Amazon Bedrock
- **Parallel inference pipeline** — `ThreadPoolExecutor(max_workers=5)` for concurrent Bedrock calls per user
- **Prompt injection protection** — `_sanitize_input()` + `_parse_recommendation()` with negation detection
- **Immutable audit evidence** — SQLite `cert_decisions` table with schema pre-flight validation
- **REVOKE alerting** — Amazon SNS email notification on every non-compliant identity
- **Flask reviewer dashboard** — campaign table, CERTIFY/REVOKE badges, JSON API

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
│            dashboard/app.py · http://<internal-host-ip>:5001                 │
│                                                                     │
│  Reviewer UI              REST API            GitHub                │
│  campaign table        POST /api/launch    ReneeBuildsTech          │
│  CERTIFY/REVOKE badges  GET /api/decisions  grc-access-ai · main    │
└─────────────────────────────────────────────────────────────────────┘

Compliance controls: PCI DSS v4.0 Req 8.4.2 · NIST SP 800-53 IA-5 · SI-10 · AC-6

          ▼ (P2 forward)
┌─────────────────────────────────────────────────────────────────────┐
│  GRC P2 — Compliance Monitor                                        │
│  ReneeBuildsTech/grc_compliance_monitor · Req 6.4.3 + Req 10.4.1.1  │
└─────────────────────────────────────────────────────────────────────┘
```

---

## v1 → v2 Architectural Hardening

| Vector | v1 Naive | v2 Hardened (implemented) |
|---|---|---|
| Generation trigger | Runtime GET on page load | `launch_campaign()` — upstream, once |
| Execution model | Sequential, blocking | `ThreadPoolExecutor` parallel pool |
| Timeout risk | High | Neutralized — runtime reads local DB |
| Advisory state | Volatile | Immutable — fixed at campaign launch |
| Error fallback | Unhandled | `REVOKE` default on Bedrock failure |

---

## Project Components

- **Cert engine** (`certifier/cert_engine.py`) — pulls users and MFA status from Keycloak; runs parallel Bedrock inference via `ThreadPoolExecutor`; writes decisions to SQLite; fires SNS REVOKE alerts.
- **Input hardening** (`_sanitize_input()`) — strips common prompt injection patterns before Bedrock invocation.
- **Output parser** (`_parse_recommendation()`) — extracts CERTIFY/REVOKE from Bedrock response; includes negation detection to prevent false CERTIFY on "do not certify" phrasing.
- **Evidence writer** — `_truncate_at_sentence()` bounds rationale text; schema pre-flight validates DB columns before every campaign write.
- **Flask dashboard** (`dashboard/app.py`) — reviewer UI with campaign table; `POST /api/launch` triggers a new campaign; `GET /api/decisions` returns JSON.
- **DB initializer** (`db/init_db.py`) — creates `campaigns` and `cert_decisions` tables; idempotent.

---

## Technology Stack

| Layer | Technology |
|---|---|
| Language | Python 3.12 |
| Web framework | Flask 3.x |
| Identity backend | Keycloak 26.2.4 (podman) |
| Identity store | Postgres 16 (podman) |
| AI / ML | Amazon Bedrock — Claude Sonnet 4.6 (`us.anthropic.claude-sonnet-4-6`) |
| Evidence store | SQLite (`db/cert_evidence.db`) |
| Alerting | Amazon SNS (`okta-siem-alerts`) |
| AWS SDK | boto3, botocore |
| IAM | `GRCPlatformPolicy` scoped to Bedrock + SNS + SSO read |
| Config | python-dotenv, `.env` |
| Runtime | RHEL 10 VM (Hyper-V / single host) |

---

## Compliance and Security Controls

| Control | Implementation | Framework |
|---|---|---|
| MFA enforcement | `CONFIGURE_TOTP` required action on all non-admin users | PCI DSS Req 8.4.2 |
| MFA certification decisions | Bedrock CERTIFY/REVOKE with Req 8.4.2 citations | PCI DSS Req 8.4.2 |
| Prompt injection protection | `_sanitize_input()` strips injection patterns pre-invocation | NIST SP 800-53 SI-10 |
| Output validation | `_parse_recommendation()` with negation detection | NIST SP 800-53 SI-10 |
| IAM least privilege | `GRCPlatformPolicy` scoped to specific actions and ARNs | NIST SP 800-53 AC-6 |
| MFA authenticator management | TOTP via Keycloak browser flow | NIST SP 800-53 IA-5 |
| Immutable audit evidence | Append-only SQLite with schema pre-flight | PCI DSS Req 10.5 |
| REVOKE alerting | SNS publish on non-compliant decisions | PCI DSS Req 10.8 |
| No secrets in source control | `.env` gitignored; `.env.example` placeholders only | General security hygiene |

---

## Regulatory Framework Alignment

| Framework | Control | P1 Mapping |
|---|---|---|
| **PCI DSS v4.0** | Req 8.4.2 | TOTP enforcement on all non-admin CDE users; Bedrock certification decisions cite this requirement explicitly |
| **NIST SP 800-53 r5** | IA-5 (Authenticator Management) | `CONFIGURE_TOTP` required action enforced on `fintech-lab` realm users |
| | SI-10 (Information Input Validation) | `_sanitize_input()` + `_parse_recommendation()` guard against prompt injection |
| | AC-6 (Least Privilege) | `GRCPlatformPolicy` scoped to Bedrock invoke, SNS publish, SSO/Identity Store read |

---

## Prerequisites

- AWS account with Bedrock, SNS, and IAM access
- Amazon Bedrock model access enabled for `us.anthropic.claude-sonnet-4-6`
- Python 3.12 with pip
- AWS CLI configured (`aws configure`)
- Keycloak 26 running with `fintech-lab` realm populated
- `GRCPlatformPolicy` attached to the operating IAM user

---

## Deployment

```bash
# 1. Clone the repo
git clone https://github.com/ReneeBuildsTech/grc-access-ai.git
cd grc-access-ai

# 2. Create and activate virtual environment
python3 -m venv venv
source venv/bin/activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment
cp .env.example .env
# Edit .env with your values

# 5. Initialize the SQLite database
python3 db/init_db.py

# 6. Start the Flask dashboard
python3 dashboard/app.py
# Visit http://localhost:5001
```

---

## First Run Verification

```bash
# Verify Keycloak is healthy
curl -sk https://localhost:9000/health | jq .

# Verify fintech-lab realm
curl -sk https://localhost:8443/realms/fintech-lab/.well-known/openid-configuration | jq '.issuer'

# Verify TOTP enforcement
cd ~/projects/keycloak-iam-lab/scripts
python3 -c "
from kc_config import get_admin_client
kc = get_admin_client(realm_name='fintech-lab')
for u in kc.get_users({}):
    print(u['username'], u.get('requiredActions', []))
"

# Run a smoke-test campaign
cd ~/grc-access-cert && source venv/bin/activate
python3 -c "
from certifier.cert_engine import launch_campaign
cid = launch_campaign('Smoke-Test')
print(f'Campaign ID: {cid}')
"

# Verify evidence written
sqlite3 db/cert_evidence.db \
  'SELECT username, mfa_status, ai_decision FROM cert_decisions ORDER BY id DESC LIMIT 3;'
```

---

## Repository Structure

```
grc-access-ai/
├── certifier/
│   ├── __init__.py
│   └── cert_engine.py          # Core certification pipeline
├── dashboard/
│   ├── __init__.py
│   └── app.py                  # Flask reviewer UI + REST API
├── db/
│   └── init_db.py              # SQLite schema initializer
├── certs/                      # CA cert (gitignored)
├── logs/                       # Run logs (gitignored)
├── scripts/
│   └── verify_health.sh        # First-run verification script
├── .env.example                # Safe config template
├── .gitignore
├── requirements.txt
├── ARCHITECTURE.md
├── CHANGELOG.md
├── CONTRIBUTING.md
├── INCIDENTS.md
├── LICENSE.md
└── SECURITY.md
```

---

## Related

- **GRC P2 — Compliance Monitor:** [ReneeBuildsTech/grc_compliance_monitor](https://github.com/ReneeBuildsTech/grc_compliance_monitor)
- **Author:** [ReneeBuilds.com](https://reneebuilds.com)
- **License:** [MIT](LICENSE.md)
