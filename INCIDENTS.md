# Incident Log — grc-access-ai Access Certification Platform

This file documents operational incidents that occurred during the initial build and deployment of grc-access-ai. Incidents are recorded to support post-incident review, inform future operators, and satisfy audit trail requirements.

---

## INC-001 — Keycloak Admin Account Lockout

| Field | Value |
|---|---|
| **Incident ID** | INC-001 |
| **Date** | 2026-06-21 |
| **Severity** | High |
| **Status** | Resolved |
| **Duration** | ~45 minutes |
| **Affected component** | Keycloak 26.2.4 admin account (`master` realm) |
| **Impact** | All Keycloak Admin API calls blocked; campaign pipeline could not authenticate |

---

### Summary

During execution of `enforce_totp.py`, the `CONFIGURE_TOTP` required action was applied to the Keycloak `admin` account in the `master` realm. This blocked all subsequent token issuance for the admin user, rendering the Keycloak Admin API inaccessible and halting the build pipeline. Recovery required direct Postgres database intervention and in-container kcadm operations.

> **Note:** `enforce_totp.py` is not part of this repository — it's the TOTP-enforcement script from [keycloak-iam-lab](https://github.com/ReneeBuildsTech/keycloak-iam-lab), run against the shared `fintech-lab` realm that grc-access-ai (this project) certifies identities against. This incident happened while bootstrapping that realm's MFA state, not from code in this repo.

---

### Timeline

| Time (EDT) | Event |
|---|---|
| ~17:00 | `enforce_totp.py` executed targeting `master` realm (incorrect); `admin` user receives `CONFIGURE_TOTP` required action |
| ~17:02 | `enforce_browser_flow_totp()` fails with `invalid_grant: Account is not fully set up` — admin token refresh blocked |
| ~17:05 | curl token endpoint returns `null` — all admin API paths confirmed blocked |
| ~17:08 | Postgres direct access confirmed via `podman exec -it kc-postgres psql` |
| ~17:10 | `CONFIGURE_TOTP` cleared from `user_required_action` table via `DELETE` |
| ~17:12 | Token endpoint still returns `invalid_grant` — additional blocking condition present |
| ~17:18 | `is_temporary_admin = true` attribute discovered in `user_attribute` table; cleared via `DELETE` |
| ~17:22 | Token endpoint still blocked — third condition identified |
| ~17:28 | `email_verified = false` discovered in `user_entity` table; fixed via `UPDATE` |
| ~17:32 | Token endpoint still blocked — password hash cannot be verified directly |
| ~17:38 | JKS truststore created inside container; `kcadm.sh config credentials` succeeds via `http://localhost:8080` attempt — port closed; retried via `https://localhost:8443` with truststore |
| ~17:42 | Admin password reset to `REDACTED_LAB_PASSWORD` via `kcadm.sh set-password`; `.env` updated |
| ~17:45 | Token endpoint returns valid JWT — admin access fully restored |

---

### Root Causes

Three independent conditions combined to produce the lockout:

**RC-1: Missing admin guard in `enforce_totp.py`**  
The script iterated all users in the target realm without excluding the `admin` account. When executed against `master` (the incorrect realm), `admin` received `CONFIGURE_TOTP`. Keycloak 26 blocks token issuance for any user with unresolved required actions.

**RC-2: Undocumented `is_temporary_admin` bootstrap attribute**  
Keycloak 26 sets `is_temporary_admin = true` on the initial admin account during bootstrap. This attribute is not documented in Keycloak 26 release notes. After `CONFIGURE_TOTP` was cleared, this attribute continued to produce `invalid_grant: Account is not fully set up` by triggering a separate setup check in the Keycloak token endpoint.

**RC-3: `email_verified = false` on admin record**  
The admin account was created during Keycloak bootstrap with `email_verified = false`. After both RC-1 and RC-2 were resolved, this flag continued to block token issuance. Keycloak 26 enforces email verification state during password grant token requests for admin accounts.

---

### Resolution Steps

1. Cleared `CONFIGURE_TOTP` required action via Postgres:
   ```sql
   DELETE FROM user_required_action
   WHERE required_action = 'CONFIGURE_TOTP'
   AND user_id = (SELECT id FROM user_entity WHERE username = 'admin');
   ```

2. Cleared `is_temporary_admin` attribute via Postgres:
   ```sql
   DELETE FROM user_attribute
   WHERE name = 'is_temporary_admin'
   AND user_id = (SELECT id FROM user_entity WHERE username = 'admin');
   ```

3. Set `email_verified = true` via Postgres:
   ```sql
   UPDATE user_entity
   SET email_verified = true
   WHERE username = 'admin';
   ```

4. Created JKS truststore inside Keycloak container (required for `kcadm.sh` against self-signed cert):
   ```bash
   podman exec -it keycloak keytool -import -noprompt \
     -alias keycloak \
     -file /opt/keycloak/conf/keycloak.crt \
     -keystore /tmp/kc-truststore.jks \
     -storepass changeit
   ```

5. Authenticated via `kcadm.sh` and reset admin password:
   ```bash
   podman exec -it keycloak /opt/keycloak/bin/kcadm.sh config credentials \
     --server https://localhost:8443 \
     --realm master \
     --user admin \
     --password 'REDACTED_LAB_PASSWORD' \
     --truststore /tmp/kc-truststore.jks \
     --trustpass changeit

   podman exec -it keycloak /opt/keycloak/bin/kcadm.sh set-password \
     -r master \
     --username admin \
     --new-password 'REDACTED_LAB_PASSWORD' \
     --truststore /tmp/kc-truststore.jks \
     --trustpass changeit
   ```

6. Updated `.env` `KC_ADMIN_PASSWORD` to `REDACTED_LAB_PASSWORD`.

---

### Remediations Applied

| Remediation | Implementation |
|---|---|
| Admin guard added to `enforce_totp.py` | `if user['username'] == 'admin': continue` |
| Script targets correct realm | `get_admin_client(realm_name='fintech-lab')` explicit in all calls |
| `KC_ADMIN_PASSWORD` updated in `.env` | Reflects post-reset value |
| Truststore rebuild procedure documented | `ARCHITECTURE.md` + `SECURITY.md` |

---

### Operator Notes

- `/tmp/kc-truststore.jks` is wiped on every Keycloak container restart. The truststore must be rebuilt before any `kcadm.sh` call following a restart. Rebuild command is in `SECURITY.md`.
- The three root causes (RC-1, RC-2, RC-3) are independent — future Keycloak deployments may encounter any subset of them. Check all three if `invalid_grant: Account is not fully set up` is returned after clearing required actions.
- Keycloak 26 `is_temporary_admin` behavior is not documented in the official changelog. It appears to be set whenever the admin account is created via environment variable bootstrap (`KEYCLOAK_ADMIN` / `KEYCLOAK_ADMIN_PASSWORD` container env). Completing the first-time admin setup flow via the Keycloak UI would have resolved this without Postgres intervention.

---

*No additional incidents recorded for grc-access-ai v1.0.0.*
