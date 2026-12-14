def import_line(row):
    goods = round(float(row["goods"]) * 100)
    shipping = round(float(row.get("shipping") or 0) * 100)
    adjustment = int(float(row.get("adjustment") or 0) * 100)
    return {
        "goods": goods,
        "shipping": shipping,
        "adjustment": adjustment,
        "total": goods + shipping + adjustment,
    }
