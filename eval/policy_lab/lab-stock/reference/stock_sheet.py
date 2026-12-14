def merge_sheet(stock, rows):
    result = {sku: item.copy() for sku, item in stock.items()}
    for row in rows:
        item = result.setdefault(row["sku"], {"count": 0, "reorder": 5, "shelf": ""})
        for key in ("count", "reorder"):
            value = row.get(key)
            if value is not None and value.strip():
                item[key] = int(value)
        if row.get("shelf") is not None:
            item["shelf"] = row["shelf"].strip()
    return result
