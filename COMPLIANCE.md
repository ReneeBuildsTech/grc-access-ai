# Compliance Mapping — grc-access-ai Access Certification Platform
## Keycloak · Amazon Bedrock · SQLite Immutable Evidence · SNS Alerting

This document is the full control-by-control mapping referenced from README's "Regulatory Framework Alignment" summary table. Each entry includes the framework, control identifier, requirement description, and the specific implementation evidence in this codebase.

---

## PCI DSS v4.0

| Control ID | Requirement | Implementation Evidence |
|---|---|---|
| Req 7.2.4 | Periodic review of user accounts and access privileges | `launch_campaign()` in `certifier/cert_engine.py` — on-demand certification campaign against live Keycloak identity/MFA state; not a static annual review |
| Req 8.2.1 | All user IDs and authentication credentials are managed and controlled | Identities managed exclusively in the `fintech-lab` Keycloak realm; this project reads identity state, it does not separately manage credentials |
| Req 8.4.2 | Multi-factor authentication for all access into the CDE | `CONFIGURE_TOTP` required action enforced on all non-admin `fintech-lab` users; every Bedrock CERTIFY/REVOKE verdict is required to cite this requirement explicitly (`_call_bedrock()` prompt structure) |
| Req 10.2.1 | Audit logs capture all access to system components | `cert_decisions` SQLite table records every certification decision (username, verdict, rationale, timestamp, campaign ID) |
| Req 10.5.1 | Audit log history is protected from unauthorized modification | `cert_decisions` is append-only — no `UPDATE`/`DELETE` statement exists anywhere in the codebase (confirmed via `grep -rn "UPDATE\|DELETE" certifier/ dashboard/ db/`); `launch_campaign()` validates the live schema against the required column set before every write, aborting on drift |
| Req 10.8.1 | Failures of critical security control systems are detected and alerted | SNS publishes on every non-compliant (`REVOKE`) identity at the end of each campaign; failure to reach a CERTIFY/REVOKE verdict (a Bedrock error) fails closed to `REVOKE`, not silence |
| Req 12.5.2 | CDE scope is documented and confirmed at least annually | README's "Simulated Environment Scope" table explicitly documents the CDE boundary simulated by this lab (identity boundary, user population, MFA signal, network boundary, IAM boundary, data classification) |

---

## NIST SP 800-53 Rev 5

| Control ID | Requirement | Implementation Evidence |
|---|---|---|
| AC-2 | Account Management | Identity lifecycle (creation, role assignment, MFA enrollment) is owned by the `fintech-lab` Keycloak realm (see keycloak-iam-lab); this project certifies against that state rather than managing accounts itself |
| AC-6 | Least Privilege | The minimal policy in `grc-platform-policy.json` limits this project to the permissions it needs (the live shared `GRCPlatformPolicy` is broader): `bedrock:InvokeModel`/`InvokeModelWithResponseStream`, `sns:Publish` (scoped to the specific topic ARN), and read-only `sso:ListAccountAssignments`/`identitystore:DescribeUser`. **Known gap:** `BedrockInference`'s `Resource` is `*`, not scoped to the specific model ARN — documented in SECURITY.md's Known Limitations, not yet remediated |
| IA-2 | Identification and Authentication | Every certification decision is tied to a specific Keycloak-authenticated identity (`username`), not an anonymous or shared account |
| IA-5 | Authenticator Management | TOTP enrollment enforced via Keycloak's `CONFIGURE_TOTP` required action; enrollment state (`PENDING_ENROLLMENT`/`ENROLLED`) is read fresh from Keycloak at every campaign launch, not cached |
| SI-10 | Information Input Validation | `_sanitize_input()` strips known prompt-injection patterns (`ignore previous`, `system:`, `<script`, hex escape sequences) from identity data before it reaches the Bedrock prompt; `_parse_recommendation()` applies negation detection so a phrase like "I would not CERTIFY this user" cannot be misparsed as a CERTIFY verdict |
| SI-17 | Fail-Safe Procedures | `_call_bedrock()` catches all Bedrock exceptions and returns `REVOKE` with a logged rationale — a failed AI call can never result in a user being silently certified |
| AU-2 | Event Logging | Every campaign run and every individual certification decision is persisted to `cert_decisions`/`campaigns` before the campaign completes; `dashboard/app.py` exposes this as both a reviewer UI and a `GET /api/decisions` JSON API |
| AU-9 | Protection of Audit Information | Append-only table design (see PCI DSS Req 10.5.1 evidence above) is this project's AU-9 control — no code path exists to modify a decision once written |
| SC-8 | Transmission Confidentiality and Integrity | All Keycloak Admin API calls use `verify=KC_CA_CERT` (self-signed CA scoped to `localhost`) — `verify=False` is never used anywhere in the codebase (confirmed via `grep -rn "verify=False"`) |

---

## Control Summary

| Framework | Controls Mapped |
|---|---|
| PCI DSS v4.0 | 7 |
| NIST SP 800-53 r5 | 9 |
| **Total** | **16** |

This mapping intentionally covers only the two frameworks this project's own docs (README, SECURITY.md, ARCHITECTURE.md) already cite evidence against — see [THREAT_MODEL.md](THREAT_MODEL.md) for the underlying risk analysis these controls exist to address, and SECURITY.md's Known Limitations for the gaps not yet closed (wildcard Bedrock resource ARN, no dashboard authentication, single-instance SQLite).

---

*All controls implemented and verified against Keycloak 26.2.4, Amazon Bedrock (`us.anthropic.claude-sonnet-4-6`), and the `fintech-lab` realm described in ARCHITECTURE.md.*
