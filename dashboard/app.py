import sys, os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from flask import Flask, jsonify, render_template_string, Response
from dotenv import load_dotenv
from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
import sqlite3
from certifier.cert_engine import launch_campaign

load_dotenv(REPO_ROOT / '.env')
app     = Flask(__name__)
DB_PATH = os.getenv('DB_PATH')
PORT    = int(os.getenv('FLASK_PORT', 5001))

TEMPLATE = '''
<!DOCTYPE html><html><head>
<title>GRC P1 - Access Certification</title>
<style>
body{font-family:Arial,sans-serif;background:#0d1117;color:#e6edf3;padding:2rem;}
h1{color:#2E75B6;}
table{width:100%;border-collapse:collapse;margin-top:1rem;}
th{background:#1f3864;color:white;padding:8px;}
td{border:1px solid #333;padding:8px;}
.CERTIFY{color:#3fb950;font-weight:bold;}
.REVOKE{color:#f85149;font-weight:bold;}
button{background:#2E75B6;color:white;padding:8px 16px;border:none;cursor:pointer;border-radius:4px;}
</style></head><body>
<h1>Access Certification Platform - GRC P1</h1>
<button onclick="fetch('/api/launch',{method:'POST'})
.then(r=>r.json()).then(d=>{alert(d.message||d.error);location.reload();})">
Launch New Campaign</button>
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
    from datetime import datetime
    name = f"Campaign-{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}"
    try:
        cid = launch_campaign(name)
        return jsonify({'message': f'Campaign {name} launched (id={cid})', 'campaign_id': cid})
    except Exception as e:
        return jsonify({'error': str(e)}), 500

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
