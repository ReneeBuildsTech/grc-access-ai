# Contributing — grc-access-ai Access Certification Platform

This is a portfolio project maintained by a single operator. External contributions are welcome but scope is intentionally narrow.

---

## What's in scope

- Bug fixes in `cert_engine.py`, `app.py`, or `db/init_db.py`
- Additional input sanitization patterns for `_sanitize_input()`
- Improvements to the Flask dashboard UI
- Documentation corrections

## What's out of scope

- Changes to AWS account identifiers, ARNs, or region configuration
- Dependency upgrades without accompanying test evidence
- New AWS service integrations not aligned with the existing pipeline
- Changes to the SQLite schema without a corresponding migration script

---

## Process

1. Open an issue describing the change before submitting a PR
2. Fork the repo and create a branch from `main`
3. Keep changes minimal and focused — one concern per PR
4. Do not commit `.env`, `db/cert_evidence.db`, or any file under `certs/` or `logs/`
5. Open a pull request against `main` with a clear description of what changed and why

---

## Local Setup

```bash
git clone https://github.com/ReneeBuildsTech/grc-access-ai.git
cd grc-access-ai
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python3 db/init_db.py
```

---

## Code Style

- Python: follow PEP 8; 4-space indentation; descriptive variable names
- No `print` statements in library modules — use `logging`; print only in smoke test scripts
- All Keycloak connections must use `verify=KC_CA_CERT` — never `verify=False`
- New sanitization patterns in `_sanitize_input()` must include a comment explaining the injection vector they target

---

## Author

[ReneeBuilds.com](https://reneebuilds.com) — [GitHub: ReneeBuildsTech](https://github.com/ReneeBuildsTech)
