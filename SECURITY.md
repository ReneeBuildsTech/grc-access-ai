# Security Policy — grc-access-ai Access Certification Platform

## Supported Versions

| Version | Supported |
|---|---|
| 1.x (current) | ✅ Active |

---

## Reporting a Vulnerability

If you discover a security vulnerability in this project, please follow responsible disclosure practices:

1. **Do not open a public GitHub issue** for security vulnerabilities
2. Email the maintainer directly at the address listed on [ReneeBuilds.com](https://reneebuilds.com)
3. Include the following in your report:
   - Description of the vulnerability
   - Steps to reproduce
   - Potential impact assessment
   - Suggested remediation (if known)

You will receive a response within **72 hours**. If the vulnerability is confirmed, a fix will be prioritized and a patched release issued. You will be credited in the CHANGELOG unless you request otherwise.

---

## Security Controls

| Control | Implementation |
|---|---|
| No secrets in source control | `.env` gitignored; `.env.example` contains placeholder values only |
| IAM least privilege | Minimal policy in `grc-platform-policy.json` limited to Bedrock invoke, SNS publish, and SSO/Identity Store read; the live shared `GRCPlatformPolicy` is broader |
| Prompt injection protection | `_sanitize_input()` in `cert_engine.py` strips common injection patterns before Bedrock invocation |
| Output validation | `_parse_recommendation()` with negation detection prevents false CERTIFY on negated phrasing |
| CA certificate trust | All Keycloak connections use `KC_CA_CERT` env var pointing to `certs/kc_ca.crt`; `verify=False` is never used |
| Immutable evidence | SQLite `cert_decisions` table is append-only; no UPDATE or DELETE in codebase |
| Schema pre-flight | `launch_campaign()` validates DB schema before every write; aborts on mismatch |
| Error fallback to REVOKE | Bedrock failures default to `REVOKE` — failed users are never silently certified |
| Local-first architecture | No internet-exposed endpoints; Flask runs on LAN only (port 5001) |
| Admin guard | `enforce_totp.py` explicitly skips `admin` user to prevent account lockout |

---

## Known Limitations

- **Flask runs without authentication** — the dashboard is intended for single-operator use on a private LAN. A production deployment should add authentication (e.g., AWS Cognito, API Gateway + IAM) before exposing the endpoint beyond localhost.
- **SQLite is not multi-instance safe** — concurrent Flask workers would cause write contention on `cert_evidence.db`. A production deployment should migrate to RDS PostgreSQL or DynamoDB.
- **Self-signed Keycloak certificate** — `kc_ca.crt` is a lab-issued self-signed cert scoped to `localhost`. A production deployment should use a certificate issued by a trusted CA (e.g., AWS ACM Private CA).
- **`BedrockInference` uses wildcard resource** — `GRCPlatformPolicy` grants `bedrock:InvokeModel` on `Resource: *`. A production deployment should scope this to the specific model ARN (`arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-sonnet-4-6`).
- **Keycloak container restart wipes truststore** — `/tmp/kc-truststore.jks` is cleared on every container restart. Rebuild it before any `kcadm.sh` operation following a restart (see below).

---

## Truststore Rebuild Procedure

Required after any Keycloak container restart before running `kcadm.sh` commands:

```bash
podman exec -it keycloak keytool -import -noprompt \
  -alias keycloak \
  -file /opt/keycloak/conf/keycloak.crt \
  -keystore /tmp/kc-truststore.jks \
  -storepass changeit
```

---

## Do Not

| Action | Risk |
|---|---|
| Run `enforce_totp.py` without the admin guard | Admin account lockout — requires Postgres surgery and kcadm recovery (see `INCIDENTS.md` INC-001) |
| Use `verify=False` in any Keycloak connection | SSL bypass is a PCI DSS audit finding; use `KC_CA_CERT` env var |
| Manually edit `cert_evidence.db` | Violates PCI DSS Req 10.5 evidence integrity — the DB is an immutable audit artifact |
| Restart Keycloak without rebuilding the truststore | `kcadm.sh` calls will fail until truststore is rebuilt at `/tmp/kc-truststore.jks` |
| Use `git add -f .env` | `.gitignore` covers `.env` but `-f` overrides it; exposes AWS credentials and Keycloak secrets |
