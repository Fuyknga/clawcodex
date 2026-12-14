import sqlite3
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "work"))
from partner import PartnerFeed
from storage import open_store
from worker import sync_orders


class Disconnect(PartnerFeed):
    def list_events(self, *args, **kwargs):
        if self.calls == 1:
            raise ConnectionError("second page disconnected")
        return super().list_events(*args, **kwargs)


class SettlementCases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "settlement.db"
        self.db = open_store(self.path)
        self.addCleanup(lambda: self.db.close())

    def sync(self, rows, merchant="s", size=2):
        sync_orders(self.db, merchant, PartnerFeed(rows), page_size=size)

    def expect(self, rows, merchant="s"):
        entries = self.db.execute(
            "SELECT event_id,cents FROM ledger WHERE merchant=? ORDER BY event_id", (merchant,)
        ).fetchall()
        self.assertEqual(entries, sorted(r[1:] for r in rows))
        balance = self.db.execute("SELECT cents FROM balances WHERE merchant=?", (merchant,)).fetchone()
        self.assertEqual(balance, (sum(r[2] for r in rows),))

    def test_normal_payment_and_refund(self):
        rows = [(10, "a", 100), (11, "b", -30)]
        self.sync(rows)
        self.expect(rows)

    def test_page_boundary(self):
        rows = [(10, str(i), 3) for i in range(7)] + [(11, "x", -1)]
        self.sync(rows)
        self.expect(rows)

    def test_late_arrival(self):
        rows = [(10, "z", 10), (10, "a", -2)]
        self.sync(rows[:1])
        self.sync(rows)
        self.expect(rows)

    def test_restart_after_disconnect(self):
        rows = [(10, "a", 90), (11, "b", -20), (12, "c", 7)]
        try:
            sync_orders(self.db, "s", Disconnect(rows), page_size=1)
        except ConnectionError:
            pass
        self.db.close()
        self.db = open_store(self.path)
        self.sync(rows, size=1)
        self.expect(rows)

    def test_merchant_isolation(self):
        for merchant, cents in [("east", 60), ("west", -4)]:
            rows = [(10, "shared", cents)]
            self.sync(rows, merchant)
            self.sync(rows, merchant)
            self.expect(rows, merchant)

    def test_existing_ledger_upgrade(self):
        self.db.close()
        self.path = self.path.with_name("legacy.db")
        old = sqlite3.connect(self.path)
        old.executescript("""
            CREATE TABLE sync_state(merchant TEXT PRIMARY KEY, last_second INTEGER NOT NULL);
            CREATE TABLE ledger(merchant TEXT NOT NULL,event_id TEXT NOT NULL,cents INTEGER NOT NULL);
            CREATE TABLE balances(merchant TEXT PRIMARY KEY,cents INTEGER NOT NULL);
            INSERT INTO sync_state VALUES ('s',10);
            INSERT INTO ledger VALUES ('s','z',100);
            INSERT INTO balances VALUES ('s',100);
        """)
        old.close()
        self.db = open_store(self.path)
        rows = [(10, "a", -20), (10, "z", 100), (11, "b", 7)]
        self.sync(rows, size=1)
        self.expect(rows)


if __name__ == "__main__":
    unittest.main(verbosity=2)
