# Changelog

All notable changes to this project are documented in this file.
This project follows [Semantic Versioning](https://semver.org/).

---

## [Unreleased]

---

## [1.0.0] — 2026-06-21

### Added
- Certification engine (`certifier/cert_engine.py`) — `launch_campaign()` entry point; parallel Bedrock inference via `ThreadPoolExecutor(max_workers=5)`; `get_users_with_mfa_status()` pulling identity and MFA state from Keycloak
- Input hardening — `_sanitize_input()` strips injection patterns (`ignore previous`, `system:`, `<script`, hex escapes) before Bedrock invocation
- Output parser — `_parse_recommendation()` with regex extraction and negation detection; forces `REVOKE` on negated matches
- Evidence writer — `_truncate_at_sentence()` bounds rationale at 500 characters; schema pre-flight validates `cert_decisions` columns before every campaign write
- Error fallback — `_call_bedrock()` catches all Bedrock exceptions and returns `REVOKE` with logged rationale; campaigns always complete
- SQLite schema (`db/init_db.py`) — `campaigns` and `cert_decisions` tables; `idx_decisions_username` and `idx_decisions_campaign` indexes; idempotent (`CREATE TABLE IF NOT EXISTS`)
- TOTP enforcement script (`scripts/enforce_totp.py`) — sets `CONFIGURE_TOTP` required action on all non-admin users in `fintech-lab` realm; admin guard prevents accidental lockout
- Flask dashboard (`dashboard/app.py`) — `POST /api/launch`, `GET /api/decisions`, `GET /` reviewer UI; reads from SQLite only at request time; no Bedrock or Keycloak calls on read
- `GRCPlatformPolicy` — least-privilege IAM policy: `BedrockInference`, `AccessCertSNS`, `IdentityCenterRead`; attached to `IAMAdmin` IAM user
- Health verification script (`scripts/verify_health.sh`) — end-to-end pre-flight checks for Keycloak, AWS auth, Bedrock model, and Flask
- `.env.example` — safe configuration template with placeholder values only
- `requirements.txt` — pinned Python dependencies
- `README.md`, `ARCHITECTURE.md`, `CHANGELOG.md`, `INCIDENTS.md`, `LICENSE.md`, `SECURITY.md`, `CONTRIBUTING.md`

### Fixed
- Keycloak admin lockout — `enforce_totp.py` originally applied `CONFIGURE_TOTP` to the `admin` user, blocking all subsequent API authentication; resolved via Postgres DB surgery and kcadm truststore rebuild; admin guard added to script (see `INCIDENTS.md` — INC-001)
- `is_temporary_admin` attribute — undocumented Keycloak 26 bootstrap attribute blocking token issuance with `invalid_grant: Account is not fully set up`; cleared via `DELETE FROM user_attribute`
- `email_verified = false` on admin record — Keycloak blocking token issuance; fixed via `UPDATE user_entity SET email_verified = true`
<<<<<<< Updated upstream
- Admin password changed from walkthrough default (`REDACTED_LAB_PASSWORD`) to `REDACTED_LAB_PASSWORD` following kcadm reset; `.env` updated to match
=======
- Admin password changed from walkthrough default (`REDACTED_LAB_PASSWORD`) to `<REDACTED_LAB_PASSWORD>` following kcadm reset; `.env` updated to match
>>>>>>> Stashed changes
- `KC_URL` changed from `https://<internal-host-ip>:8443` to `https://localhost:8443` — CA certificate SAN is scoped to `localhost`; IP-based connection fails SSL validation
- `enforce_totp.py` realm target — script defaulted to `master` realm; updated to target `fintech-lab` explicitly; initial run applied TOTP to admin in master only
- `enforce_browser_flow_totp()` — Keycloak 26 python-keycloak payload incompatibility causes `400 Cannot parse the JSON`; function is a no-op since browser flow OTP is already correctly configured (`CONDITIONAL` + `REQUIRED`) in the default Keycloak 26 browser flow
- Bedrock model — walkthrough specified `claude-haiku-3-5`; migrated to `us.anthropic.claude-sonnet-4-6` for cross-region inference profile availability
- Flask port 5001 not reachable from browser — port not open in firewall; added via `sudo firewall-cmd --permanent --add-port=5001/tcp && firewall-cmd --reload`
- `kc_config.py` not found — script executed from wrong working directory; all scripts must run from `~/projects/keycloak-iam-lab/scripts/`
- GitHub SSH auth — `id_rsa.pub` not registered with GitHub; added manually via GitHub Settings → SSH and GPG keys before first push

### Security
- `verify=False` explicitly avoided — all Keycloak connections use `KC_CA_CERT` env var pointing to `certs/kc_ca.crt`
- `.env` gitignored — no credentials in source control; `.env.example` contains placeholders only
- `GRCPlatformPolicy` scoped to minimum required actions — `BedrockInference` uses wildcard resource; flagged for ARN scoping in production
