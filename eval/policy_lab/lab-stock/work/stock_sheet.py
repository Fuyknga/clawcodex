def merge_sheet(stock, rows):
    result = stock.copy()
    for row in rows:
        item = result.setdefault(row["sku"], {"count": 0, "reorder": 5, "shelf": ""})
        for key in ("count", "reorder"):
            item[key] = int((row.get(key) or "").strip() or 0) or item[key]
        item["shelf"] = (row.get("shelf") or "").strip() or item["shelf"]
    return result
