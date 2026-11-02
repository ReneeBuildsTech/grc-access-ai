import sys, os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from flask import Flask, jsonify, render_template_string, Response
from dotenv import load_dotenv
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
import sqlite3
import yaml
from kubernetes import client as k8s_client, config as k8s_config
from kubernetes.client.exceptions import ApiException

load_dotenv(REPO_ROOT / '.env')
app     = Flask(__name__)
DB_PATH = os.getenv('DB_PATH')
PORT    = int(os.getenv('FLASK_PORT', 5001))

# Wave 2: /api/launch dispatches a K8s Job (k8s/certifier/job.yaml) instead
# of calling launch_campaign() in-process - see that file's own header
# comment and docs/WAVE2_BUILD_LOG.md for why. NAMESPACE is read from the
# in-cluster projected file kubelet mounts into every pod automatically
# (no new env var needed); falls back to grc-p1 for local/non-k8s runs,
# matching every other manifest in this repo.
_NS_FILE  = Path('/var/run/secrets/kubernetes.io/serviceaccount/namespace')
NAMESPACE = _NS_FILE.read_text().strip() if _NS_FILE.exists() else 'grc-p1'
CAMPAIGN_JOB_LABEL     = 'app=grc-campaign-run'
CAMPAIGN_JOB_TEMPLATE  = REPO_ROOT / 'k8s' / 'certifier' / 'job.yaml'

_batch_v1 = None

def _get_batch_api():
    # Lazy-init, same reason _get_bedrock() in cert_engine.py is lazy:
    # app.py imports run at Flask startup, so building the K8s client here
    # would crash-loop the pod before it ever serves a page if in-cluster
    # config isn't available (e.g. running this file outside the cluster).
    global _batch_v1
    if _batch_v1 is None:
        k8s_config.load_incluster_config()
        _batch_v1 = k8s_client.BatchV1Api()
    return _batch_v1

def _build_campaign_job_manifest(campaign_name: str) -> dict:
    # Loads k8s/certifier/job.yaml as the single source of truth for the
    # Job's pod spec (image, env, volumes, resources) rather than
    # hand-maintaining a second copy here that could drift from it - see
    # that file's header comment.
    #
    # Deliberately keeps the file's fixed metadata.name (grc-campaign-run)
    # rather than switching to generateName. First attempt here used
    # generateName plus a list-then-create in-flight check in /api/launch
    # - that check is a real TOCTOU race: a freshly created Job's
    # status.active isn't populated synchronously, so two requests a few
    # milliseconds apart both pass the "is one already running?" check
    # before either Job's status catches up. Confirmed live, not just
    # theorized: firing two near-simultaneous launches reproduced two
    # independent completed Jobs and two independent campaigns - the
    # exact bug this refactor exists to fix, just moved from in-process
    # threads to Jobs. A fixed name turns object creation itself into the
    # lock: Kubernetes enforces name uniqueness atomically at the API
    # server (backed by etcd's transactional guarantees), so of two
    # concurrent create calls for the same name, exactly one succeeds and
    # the other gets a 409 - no race window, and no separate lock object
    # or extra RBAC grant needed. Also means CLI/Jenkins-triggered runs
    # (`kubectl create -f k8s/certifier/job.yaml`, same fixed name) and
    # dashboard-dispatched runs share one exclusion, not two independent
    # ones - see /api/launch below.
    with open(CAMPAIGN_JOB_TEMPLATE) as f:
        manifest = yaml.safe_load(f)
    manifest['spec']['template'].setdefault('metadata', {}).setdefault('labels', {})['app'] = 'grc-campaign-run'
    manifest['spec']['template']['spec']['containers'][0]['args'] = [campaign_name]
    return manifest

TEMPLATE = '''
<!DOCTYPE html><html><head>
<title>grc-access-ai - Access Certification</title>
<style>
body{font-family:Arial,sans-serif;background:#0d1117;color:#e6edf3;padding:2rem;}
h1{color:#2E75B6;}
table{width:100%;border-collapse:collapse;margin-top:1rem;}
th{background:#1f3864;color:white;padding:8px;}
td{border:1px solid #333;padding:8px;}
.CERTIFY{color:#3fb950;font-weight:bold;}
.REVOKE{color:#f85149;font-weight:bold;}
button{background:#2E75B6;color:white;padding:8px 16px;border:none;cursor:pointer;border-radius:4px;}
button:disabled{background:#555;cursor:not-allowed;}
</style></head><body>
<h1>Access Certification Platform - grc-access-ai</h1>
<button id="launchBtn" onclick="launchCampaign()">Launch New Campaign</button>
<script>
function setLaunching(on, label) {
    const btn = document.getElementById('launchBtn');
    btn.disabled = on;
    btn.textContent = on ? (label || 'Launching...') : 'Launch New Campaign';
}
function pollJob(jobName) {
    fetch('/api/campaign-status/' + encodeURIComponent(jobName))
        .then(r => r.json())
        .then(d => {
            if (d.status === 'active' || d.status === 'unknown') {
                setTimeout(() => pollJob(jobName), 2000);
            } else {
                setLaunching(false);
                alert(d.status === 'succeeded' ? 'Campaign complete.' : ('Campaign ' + d.status + '.'));
                location.reload();
            }
        })
        .catch(() => setTimeout(() => pollJob(jobName), 2000));
}
function launchCampaign() {
    // Client-side debounce: disable immediately, before the response even
    // comes back - covers the same-tab rapid-double-click case. The
    // server-side in-flight check in /api/launch is the backstop for a
    // second request from a different tab/client, which this alone can't
    // stop - see docs/WAVE2_BUILD_LOG.md.
    setLaunching(true, 'Dispatching...');
    fetch('/api/launch', {method: 'POST'})
        .then(r => r.json().then(d => ({ok: r.ok, body: d})))
        .then(({ok, body}) => {
            if (!ok) {
                setLaunching(false);
                alert(body.error || 'Launch failed.');
                return;
            }
            setLaunching(true, 'Running...');
            pollJob(body.job_name);
        })
        .catch(e => { setLaunching(false); alert('Launch failed: ' + e); });
}
</script>
{% if decisions %}
<table><tr><th>Campaign</th><th>Username</th><th>Role</th>
<th>MFA Status</th><th>Decision</th><th>Rationale</th></tr>
{% for d in decisions %}
<tr><td>{{d[0]}}</td><td>{{d[1]}}</td><td>{{d[2]}}</td><td>{{d[3]}}</td>
<td class='{{d[4]}}'>{{d[4]}}</td><td>{{d[5][:120]}}...</td></tr>
{% endfor %}</table>
{% else %}<p>No campaigns yet. Launch one above.</p>{% endif %}
</body></html>'''

@app.route('/')
def index():
    # timeout=5.0: explicit, not accidental - see the comment on the
    # connect() call in cert_engine.py's launch_campaign() for why.
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    cur  = conn.cursor()
    try:
        decisions = cur.execute('''
            SELECT c.name, d.username, d.role, d.mfa_status, d.ai_decision, d.ai_recommendation
            FROM cert_decisions d JOIN campaigns c ON d.campaign_id = c.id
            ORDER BY d.id DESC LIMIT 50
        ''').fetchall()
    except Exception:
        decisions = []
    finally:
        conn.close()
    return render_template_string(TEMPLATE, decisions=decisions)

@app.route('/api/launch', methods=['POST'])
def api_launch():
    from datetime import datetime, timezone
    batch = _get_batch_api()

    # Server-side duplicate-launch defense, independent of the frontend's
    # debounce - a debounced button doesn't stop a second real request
    # from a different tab/client. Two layers, not one:
    #
    # 1. A quick pre-check (list Jobs with this label, see if one is
    #    active) purely for a fast, friendly error message in the common
    #    case - NOT the actual guarantee. This alone is a real TOCTOU
    #    race (a just-created Job's status.active isn't populated
    #    synchronously) and was proven to let two near-simultaneous
    #    launches both through when it was the only check - see
    #    docs/WAVE2_BUILD_LOG.md.
    # 2. The actual guarantee: create_namespaced_job's own AlreadyExists
    #    (409) response, backed by the fixed Job name in
    #    _build_campaign_job_manifest(). Kubernetes enforces object-name
    #    uniqueness atomically at the API server, so of two concurrent
    #    creates for the same name exactly one can ever succeed - no
    #    window. This also means a CLI/Jenkins-triggered run (same fixed
    #    name in k8s/certifier/job.yaml) blocks a concurrent dashboard
    #    launch too, not just dashboard-vs-dashboard.
    try:
        existing = batch.list_namespaced_job(NAMESPACE, label_selector=CAMPAIGN_JOB_LABEL)
        for job in existing.items:
            if (job.status.active or 0) > 0:
                return jsonify({'error': f'A campaign is already running (job={job.metadata.name}). Try again once it completes.'}), 409
    except ApiException as e:
        return jsonify({'error': f'Could not check for an in-flight campaign: {e.reason}'}), 500

    name = f"Campaign-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')}"
    manifest = _build_campaign_job_manifest(name)
    try:
        created = batch.create_namespaced_job(NAMESPACE, manifest)
    except ApiException as e:
        if e.status == 409:
            return jsonify({'error': 'A campaign is already running (lost the race with another launch). Try again once it completes.'}), 409
        return jsonify({'error': f'Job dispatch failed: {e.reason}'}), 500
    return jsonify({'message': f'Campaign {name} dispatched', 'job_name': created.metadata.name}), 202

@app.route('/api/campaign-status/<job_name>')
def api_campaign_status(job_name):
    batch = _get_batch_api()
    try:
        # read_namespaced_job, not read_namespaced_job_status: the latter
        # hits the jobs/status subresource, which RBAC treats as a
        # separate resource from jobs and would need its own grant on
        # k8s/rbac/grc-dashboard.yaml's Role. The plain read already
        # returns the full object (status included) and is covered by
        # the existing get grant on jobs - confirmed live (the status
        # variant got a real Forbidden here first, not assumed).
        job = batch.read_namespaced_job(job_name, NAMESPACE)
    except ApiException as e:
        if e.status == 404:
            return jsonify({'status': 'unknown', 'error': 'job not found (may have already been garbage-collected)'})
        return jsonify({'status': 'unknown', 'error': e.reason}), 500
    if job.status.succeeded:
        status = 'succeeded'
    elif job.status.failed:
        status = 'failed'
    elif (job.status.active or 0) > 0:
        status = 'active'
    else:
        status = 'unknown'
    return jsonify({'status': status, 'job_name': job_name})

@app.route('/metrics')
def metrics():
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)

@app.route('/api/decisions')
def api_decisions():
    # timeout=5.0: explicit, not accidental - see the comment on the
    # connect() call in cert_engine.py's launch_campaign() for why.
    conn = sqlite3.connect(DB_PATH, timeout=5.0)
    rows = conn.cursor().execute('''
        SELECT d.username, d.role, d.mfa_status, d.ai_decision, d.created_at
        FROM cert_decisions d ORDER BY d.id DESC LIMIT 100
    ''').fetchall()
    conn.close()
    return jsonify([{'username':r[0],'role':r[1],'mfa_status':r[2],'decision':r[3],'created_at':r[4]} for r in rows])

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=PORT, debug=False)
