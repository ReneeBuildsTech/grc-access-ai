import sqlite3, os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / '.env')
DB_PATH = os.getenv('DB_PATH')

# timeout=5.0: explicit, not accidental - see the comment on the
# connect() call in certifier/cert_engine.py's launch_campaign() for why.
conn = sqlite3.connect(DB_PATH, timeout=5.0)
cur  = conn.cursor()

cur.executescript('''
CREATE TABLE IF NOT EXISTS campaigns (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    launched_at TEXT NOT NULL,
    status      TEXT DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS cert_decisions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    campaign_id       INTEGER,
    username          TEXT NOT NULL,
    role              TEXT NOT NULL,
    mfa_status        TEXT NOT NULL,
    ai_recommendation TEXT NOT NULL,
    ai_decision       TEXT NOT NULL,
    pci_control       TEXT DEFAULT 'Req 8.4.2',
    created_at        TEXT NOT NULL,
    truncated         INTEGER DEFAULT 0,
    FOREIGN KEY (campaign_id) REFERENCES campaigns(id)
);

CREATE INDEX IF NOT EXISTS idx_decisions_username   ON cert_decisions(username);
CREATE INDEX IF NOT EXISTS idx_decisions_campaign   ON cert_decisions(campaign_id);
''')

conn.commit()
conn.close()
print(f'Database initialized: {DB_PATH}')
