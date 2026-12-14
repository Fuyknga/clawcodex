from meter_feed import page

rows = [(3, "b", 2), (2, "a", 5)]
assert page(rows, None, 4) == ([(2, "a", 5), (3, "b", 2)], None)
print("Smoke passed.")
