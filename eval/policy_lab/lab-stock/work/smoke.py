from stock_sheet import merge_sheet

assert merge_sheet({}, [{"sku": "X", "count": " 8 "}]) == {"X": {"count": 8, "reorder": 5, "shelf": ""}}
print("Smoke passed.")
