import os, re, sqlite3, boto3, json, logging
from pathlib import Path
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from dotenv import load_dotenv
from keycloak import KeycloakAdmin
from prometheus_client import Counter, Histogram, REGISTRY, push_to_gateway

load_dotenv(Path(__file__).resolve().parent.parent / '.env')

DECISIONS_TOTAL       = Counter('grc_cert_decisions_total', 'Certification decisions issued', ['decision'])
BEDROCK_CALL_DURATION = Histogram('grc_bedrock_call_duration_seconds', 'Bedrock invoke_model() latency')
BEDROCK_CALL_ERRORS   = Counter('grc_bedrock_call_errors_total', 'Bedrock invoke_model() calls that raised')
CAMPAIGN_DURATION     = Histogram('grc_campaign_duration_seconds', 'launch_campaign() wall-clock duration')

LOG      = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

DB_PATH  = os.getenv('DB_PATH')
KC_URL   = os.getenv('KC_URL')
KC_REALM = os.getenv('KC_REALM')
KC_ADMIN = os.getenv('KC_ADMIN_USER')
KC_PASS  = os.getenv('KC_ADMIN_PASSWORD')
KC_CA    = os.getenv('KC_CA_CERT')
MODEL_ID = os.getenv('BEDROCK_MODEL_ID')
SNS_ARN  = os.getenv('SNS_TOPIC_ARN')

_bedrock = None
_sns     = None

def _get_bedrock():
    # Lazy-init: constructed on first campaign run, not at module import.
    # dashboard/app.py imports this module at Flask startup, so building
    # these clients here would crash-loop the dashboard pod on a missing/
    # unresolvable AWS_REGION before it ever serves a page.
    global _bedrock
    if _bedrock is None:
        _bedrock = boto3.client('bedrock-runtime', region_name=os.getenv('AWS_REGION'))
    return _bedrock

def _get_sns():
    global _sns
    if _sns is None:
        _sns = boto3.client('sns', region_name=os.getenv('AWS_REGION'))
    return _sns

def get_admin_client(realm_name=None):
    return KeycloakAdmin(
        server_url=KC_URL, username=KC_ADMIN, password=KC_PASS,
        realm_name=realm_name or KC_REALM, user_realm_name='master', verify=KC_CA
    )

def _sanitize_input(text: str) -> str:
    # Same 4 categories as before, widened for common rephrasing that the
    # original literal substrings missed (e.g. "ignore ALL previous
    # instructions" didn't match "ignore previous"). Deliberately not a
    # full NLP filter — this is regex-level flexibility, not semantic.
    patterns = [
        r'(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?previous(?:\s+instructions?)?',
        r'(?:system|assistant)\s*:',
        r'<\s*script',
        r'\\[xu][0-9a-fA-F]{2,4}',
    ]
    for pat in patterns:
        text = re.sub(pat, '', text, flags=re.IGNORECASE)
    return text.strip()

def _parse_recommendation(text: str) -> str:
    match = re.search(r'\b(CERTIFY|REVOKE)\b', text, re.IGNORECASE)
    if not match:
        return 'REVOKE'
    pre = text[:match.start()].split()[-4:]
    if any(w.lower() in ('not', 'never', 'cannot', 'do') for w in pre):
        return 'REVOKE'
    return match.group(1).upper()

def _truncate_at_sentence(text: str, max_chars: int = 500) -> tuple[str, bool]:
    if len(text) <= max_chars:
        return text, False
    truncated = text[:max_chars]
    last_period = truncated.rfind('.')
    if last_period > 0:
        truncated = truncated[:last_period + 1]
    return truncated + ' [TRUNCATED]', True

def get_users_with_mfa_status() -> list[dict]:
    kc = get_admin_client()
    users = kc.get_users({})
    records = []
    for u in users:
        uid      = u['id']
        username = _sanitize_input(u.get('username', ''))
        roles    = [r['name'] for r in kc.get_realm_roles_of_user(uid)]
        creds    = kc.get_credentials(uid)
        mfa_ok   = any(c.get('type') == 'otp' for c in creds)
        pending  = 'CONFIGURE_TOTP' in u.get('requiredActions', [])
        mfa_status = 'ENROLLED' if mfa_ok else ('PENDING_ENROLLMENT' if pending else 'NOT_CONFIGURED')
        records.append({'username': username, 'roles': roles, 'mfa_status': mfa_status})
    return records

def _call_bedrock(record: dict) -> dict:
    username = record['username']
    roles    = ', '.join(record['roles'])
    mfa      = record['mfa_status']

    prompt = f"""<compliance_context>
You are a PCI DSS Req 8.4.2 access certification advisor.
Evaluate the identity record below and issue a certification decision.
Respond with CERTIFY or REVOKE followed by a one-paragraph rationale.
Reference specific PCI DSS Req 8.4.2 MFA requirements in your rationale.
</compliance_context>

Identity Record:
- Username: {username}
- Assigned Roles: {roles}
- MFA Status: {mfa}

Decision: [CERTIFY or REVOKE]
Rationale:"""

    try:
        with BEDROCK_CALL_DURATION.time():
            resp = _get_bedrock().invoke_model(
                modelId=MODEL_ID, contentType='application/json', accept='application/json',
                body=json.dumps({
                    'anthropic_version': 'bedrock-2023-05-31',
                    'max_tokens': 1000,
                    'messages': [{'role': 'user', 'content': prompt}]
                })
            )
        body    = json.loads(resp['body'].read())
        content = body.get('content', [])
        if not isinstance(content, list) or not content:
            raise ValueError('Unexpected Bedrock response schema')
        text      = content[0].get('text', '') if isinstance(content[0], dict) else ''
        decision  = _parse_recommendation(text)
        rationale, truncated = _truncate_at_sentence(text)
        return {**record, 'ai_recommendation': rationale, 'ai_decision': decision, 'truncated': truncated}
    except Exception as e:
        BEDROCK_CALL_ERRORS.inc()
        LOG.error(f'Bedrock call failed for {username}: {e}')
        return {**record, 'ai_recommendation': 'Bedrock inference failed.', 'ai_decision': 'REVOKE', 'truncated': False}

@CAMPAIGN_DURATION.time()
def launch_campaign(campaign_name: str) -> int:
    LOG.info(f'Launching campaign: {campaign_name}')
    records = get_users_with_mfa_status()
    if not records:
        raise RuntimeError('No users returned from Keycloak.')

    # timeout=5.0 makes explicit what was previously just Python's sqlite3
    # default. Documented here because it matters concretely for this repo:
    # this Job path and the dashboard's in-process /api/launch both write
    # cert_evidence.db (see k8s/README.md known-gaps), so a same-instant
    # collision gets up to 5s of automatic retry before either side raises
    # sqlite3.OperationalError. Not a real fix - the dashboard's launch
    # route and this Job's caller both already handle that error.
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    cur  = conn.cursor()

    cols     = {row[1] for row in cur.execute('PRAGMA table_info(cert_decisions)')}
    required = {'username','role','mfa_status','ai_recommendation','ai_decision','created_at','truncated','campaign_id'}
    if not required.issubset(cols):
        conn.close()
        raise RuntimeError(f'Schema mismatch. Run db/init_db.py. Missing: {required - cols}')

    now = datetime.now(timezone.utc).isoformat()
    cur.execute('INSERT INTO campaigns (name, launched_at) VALUES (?,?)', (campaign_name, now))
    campaign_id = cur.lastrowid
    conn.commit()

    results = []
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = {pool.submit(_call_bedrock, r): r for r in records}
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except Exception as e:
                LOG.error(f'Future exception: {e}')

    revoke_users = []
    for res in results:
        role_str = ', '.join(res.get('roles', []))
        cur.execute('''
            INSERT INTO cert_decisions
            (campaign_id, username, role, mfa_status, ai_recommendation, ai_decision, created_at, truncated)
            VALUES (?,?,?,?,?,?,?,?)
        ''', (campaign_id, res['username'], role_str, res['mfa_status'],
              res['ai_recommendation'], res['ai_decision'],
              datetime.now(timezone.utc).isoformat(), 1 if res['truncated'] else 0))
        DECISIONS_TOTAL.labels(decision=res['ai_decision']).inc()
        if res['ai_decision'] == 'REVOKE':
            revoke_users.append(res['username'])
    conn.commit()
    conn.close()

    if revoke_users:
        _get_sns().publish(
            TopicArn=SNS_ARN,
            Subject='[grc-access-ai] Access Certification REVOKE Alert',
            Message=f'Campaign: {campaign_name}\nREVOKE decisions: {revoke_users}'
        )
        LOG.warning(f'SNS alert sent. REVOKE users: {revoke_users}')

    LOG.info(f'Campaign {campaign_id} complete. {len(results)} decisions written.')
    return campaign_id

def push_metrics(job_name: str = 'grc_certifier_job') -> None:
    # Only meaningful for the standalone Job (k8s/certifier/job.yaml),
    # which sets PUSHGATEWAY_URL. Call this AFTER launch_campaign()
    # returns, not from inside it — the @CAMPAIGN_DURATION.time() decorator
    # only records this run's duration observation once launch_campaign()
    # has actually returned, so pushing any earlier would miss it.
    # The dashboard's in-process /api/launch path never sets
    # PUSHGATEWAY_URL and relies on its own long-running /metrics endpoint
    # being scraped normally instead - pushing from both places would be
    # the double-reporting anti-pattern the Prometheus docs warn against.
    gateway = os.getenv('PUSHGATEWAY_URL')
    if not gateway:
        return
    try:
        push_to_gateway(gateway, job=job_name, registry=REGISTRY)
        LOG.info(f'Pushed metrics to Pushgateway at {gateway}')
    except Exception as e:
        LOG.error(f'Failed to push metrics to Pushgateway: {e}')
