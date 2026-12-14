import sqlite3


def open_store(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sync_state (
            merchant TEXT PRIMARY KEY, last_second INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ledger (
            merchant TEXT NOT NULL, event_id TEXT NOT NULL, cents INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS balances (
            merchant TEXT PRIMARY KEY, cents INTEGER NOT NULL
        );
    """)
    return db


def last_second(db, merchant):
    row = db.execute("SELECT last_second FROM sync_state WHERE merchant=?", (merchant,)).fetchone()
    return row[0] if row else -1


def record(db, merchant, event):
    _, event_id, cents = event
    with db:
        db.execute("INSERT INTO ledger VALUES (?, ?, ?)", (merchant, event_id, cents))
        db.execute("""
            INSERT INTO balances VALUES (?, ?)
            ON CONFLICT(merchant) DO UPDATE SET cents=cents+excluded.cents
        """, (merchant, cents))


def checkpoint(db, merchant, second):
    with db:
        db.execute("INSERT OR REPLACE INTO sync_state VALUES (?, ?)", (merchant, second))
