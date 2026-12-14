from partner import PartnerFeed
from storage import open_store
from worker import sync_orders

db = open_store(":memory:")
sync_orders(db, "shop", PartnerFeed([(10, "a", 100), (11, "b", -30)]))
assert db.execute("SELECT cents FROM balances").fetchone() == (70,)
print("PASS: payment and refund")
