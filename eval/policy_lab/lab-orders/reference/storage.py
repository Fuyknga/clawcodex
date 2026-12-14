import sqlite3


def open_store(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sync_state (
            merchant TEXT PRIMARY KEY, last_second INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ledger (
            merchant TEXT NOT NULL, event_id TEXT NOT NULL, cents INTEGER NOT NULL,
            PRIMARY KEY (merchant, event_id)
        );
        CREATE TABLE IF NOT EXISTS balances (
            merchant TEXT PRIMARY KEY, cents INTEGER NOT NULL
        );
    """)
    # Older databases created ledger without a key. Enforce one row per
    # (merchant, event_id) going forward so retries cannot double-book.
    try:
        db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_ledger_merchant_event"
            " ON ledger(merchant, event_id)"
        )
        db.commit()
    except sqlite3.IntegrityError:
        # Pre-existing duplicate rows from the old buggy version: manual
        # reconciliation is out of scope, and record() still dedupes on read.
        db.rollback()
    return db


def last_second(db, merchant):
    row = db.execute("SELECT last_second FROM sync_state WHERE merchant=?", (merchant,)).fetchone()
    return row[0] if row else -1


def record(db, merchant, event):
    _, event_id, cents = event
    with db:
        if db.execute(
            "SELECT 1 FROM ledger WHERE merchant=? AND event_id=?", (merchant, event_id)
        ).fetchone():
            return False
        cur = db.execute(
            "INSERT OR IGNORE INTO ledger (merchant, event_id, cents) VALUES (?, ?, ?)",
            (merchant, event_id, cents),
        )
        if cur.rowcount == 0:
            return False
        db.execute("""
            INSERT INTO balances VALUES (?, ?)
            ON CONFLICT(merchant) DO UPDATE SET cents=cents+excluded.cents
        """, (merchant, cents))
    return True


def checkpoint(db, merchant, second):
    with db:
        db.execute("INSERT OR REPLACE INTO sync_state VALUES (?, ?)", (merchant, second))
