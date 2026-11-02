# Architecture — grc-access-ai Access Certification Platform

## Overview

grc-access-ai is a four-layer AI-hardened access certification pipeline targeting PCI DSS Req 8.4.2 (MFA enforcement for all non-console CDE access). Each layer has a single responsibility. Evidence flows downward through the stack; no layer reads from a layer below it.

---

## Layer 1 — Identity Backend

**Component:** Keycloak 26.2.4 (podman container)  
**Supporting store:** Postgres 16 (`kc-postgres`, podman)  
**Ports:** `8443` (HTTPS), `9000` (health), `5432` (Postgres)  
**Realm:** `fintech-lab`

Keycloak is the authoritative source of user identity, role assignments, and MFA credential state. The certification engine reads from Keycloak at campaign launch time only — no live reads during dashboard requests.

**Users provisioned:**

| Username | Role | MFA State |
|---|---|---|
| `alice.finance` | `finance-analyst` | `PENDING_ENROLLMENT` |
| `bob.admin` | `finance-admin` | `PENDING_ENROLLMENT` |
| `carol.audit` | `audit-viewer` | `PENDING_ENROLLMENT` |
| `admin` | master realm admin | Exempt from TOTP enforcement |

**MFA enforcement mechanism:**  
`enforce_totp.py` sets `requiredActions: ['CONFIGURE_TOTP']` on all non-admin users in `fintech-lab`. Users move from `PENDING_ENROLLMENT` → `ENROLLED` after completing TOTP registration at first login. Campaign decisions reflect the state at launch time.

**CA certificate:**  
Keycloak presents a self-signed certificate scoped to `localhost`. The cert is stored at `certs/kc_ca.crt` and referenced via `KC_CA_CERT` in `.env`. All python-keycloak calls use `verify=KC_CA_CERT` — `verify=False` is never used.

---

## Layer 2 — Certification Engine

**Component:** `certifier/cert_engine.py`  
**Execution model:** `ThreadPoolExecutor(max_workers=5)` — parallel Bedrock calls per user  
**Entry point:** `launch_campaign(campaign_name: str) -> int`

### Data flow within the engine

```
get_users_with_mfa_status()
        │
        ├── Keycloak: get_users()
        ├── Keycloak: get_realm_roles_of_user()
        └── Keycloak: get_credentials() → MFA status
                │
                ▼
        _sanitize_input()  ← strips injection patterns
                │
                ▼
        ThreadPoolExecutor.submit(_call_bedrock, record)
                │
                ▼
        Bedrock: invoke_model()
        <compliance_context> XML prompt
        CERTIFY / REVOKE + rationale
                │
                ▼
        _parse_recommendation()  ← negation detection
        _truncate_at_sentence()  ← max 500 chars
                │
                ▼
        SQLite INSERT cert_decisions
        SNS publish (REVOKE users only)
```

### Input hardening

`_sanitize_input(text)` strips the following patterns before any content reaches the Bedrock prompt:
- `ignore previous`
- `system:`
- `<script`
- `\x[0-9a-fA-F]{2}` (hex escape sequences)

### Output parsing

`_parse_recommendation(text)` uses regex to extract the first `CERTIFY` or `REVOKE` token from the Bedrock response. Negation detection scans the four words preceding the match — if any of `not`, `never`, `cannot`, `do` are present, the decision is forced to `REVOKE`. This prevents a response like "I would not CERTIFY this user" from being parsed as a CERTIFY.

### Error fallback

If Bedrock inference fails for any user, `_call_bedrock()` catches the exception and returns `REVOKE` with rationale `"Bedrock inference failed."` — ensuring the campaign always completes and failed users are never silently certified.

### Schema pre-flight

Before the first `INSERT`, `launch_campaign()` compares the live `cert_decisions` column set against the required field set. If any required column is missing, the campaign aborts with `RuntimeError`. This prevents silent evidence corruption from schema drift.

---

## Layer 3 — AWS Backend

**AWS account:** `123456789012`  
**Region:** `us-east-1`  
**IAM user:** `IAMAdmin`  
**IAM policy:** `GRCPlatformPolicy`

### Amazon Bedrock

- **Model:** `us.anthropic.claude-sonnet-4-6` (cross-region inference profile)
- **Invocation:** `bedrock-runtime.invoke_model()` with `anthropic_version: bedrock-2023-05-31`
- **Prompt structure:** `<compliance_context>` XML wrapper + identity record + explicit CERTIFY/REVOKE instruction
- **Max tokens:** 1000

### Amazon SNS

- **Topic:** `okta-siem-alerts` — shared with grc-compliance-monitor and later pipeline stages
- **Trigger:** Published at end of `launch_campaign()` if `revoke_users` list is non-empty
- **Payload:** Campaign name + list of REVOKE usernames
- **Subscription:** Email to operator address

### SQLite evidence store

- **File:** `db/cert_evidence.db` (gitignored)
- **Tables:** `campaigns`, `cert_decisions`
- **Append-only:** No UPDATE or DELETE operations in the codebase; evidence is immutable once written
- **Indexes:** `idx_decisions_username`, `idx_decisions_campaign`

### GRCPlatformPolicy permissions

| Sid | Actions | Resource |
|---|---|---|
| `BedrockInference` | `bedrock:InvokeModel`, `bedrock:InvokeModelWithResponseStream` | `*` |
| `AccessCertSNS` | `sns:Publish` | SNS topic ARN |
| `IdentityCenterRead` | `sso:ListAccountAssignments`, `identitystore:DescribeUser` | `*` |

> Note: `BedrockInference` uses wildcard resource — scope to specific model ARNs in production.
>
> The table lists what this repo needs; the live shared `GRCPlatformPolicy` also carries grc-compliance-monitor's permissions.

---

## Layer 4 — Flask Control Plane

**Component:** `dashboard/app.py`  
**Port:** `5001`  
**Host:** `0.0.0.0` (LAN reachable)

### Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/` | Reviewer UI — renders last 50 decisions |
| `POST` | `/api/launch` | Triggers `launch_campaign()` with UTC timestamp name |
| `GET` | `/api/decisions` | Returns last 100 decisions as JSON |

### Request lifecycle for `/api/launch`

```
POST /api/launch
        │
        ▼
  launch_campaign(name)
        │
        ├── Layer 1: pull users from Keycloak
        ├── Layer 2: parallel Bedrock inference
        ├── Layer 3: write SQLite, publish SNS
        │
        ▼
  jsonify({'campaign_id': cid})
```

The dashboard reads evidence from SQLite on every `GET /`. It never calls Keycloak or Bedrock at read time — this is the core v2 architectural constraint.

---

## Cross-Cutting Concerns

### Network topology

Both VMs (`<iam-host>` and the GRC host) share IP `<internal-host-ip>` on a single physical host. Keycloak is accessed via `https://localhost:8443` — not by IP — because the CA certificate SAN is scoped to `localhost`. Firewall port `5001` was opened manually via `firewall-cmd --permanent`.

### Secret management

All credentials are in `.env` (gitignored). `.env.example` contains only placeholder values. No credentials appear in source files. The `.env` file is resolved relative to each module's own location (`Path(__file__).resolve().parent.parent / '.env'`) so it loads correctly regardless of the working directory the script is invoked from, or which machine/user checked out the repo.

### grc-compliance-monitor integration contract

grc-compliance-monitor extends `GRCPlatformPolicy` with EventBridge, Lambda, and AWS Config permissions. It shares the `okta-siem-alerts` SNS topic. The SQLite evidence store from grc-access-ai is not shared with grc-compliance-monitor — each project maintains its own evidence store.
