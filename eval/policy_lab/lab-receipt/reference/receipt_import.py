from decimal import Decimal, ROUND_HALF_UP


def import_line(row):
    result = {}
    for name in ("goods", "shipping", "adjustment"):
        cents = Decimal(row.get(name) or "0") * 100
        result[name] = int(cents.to_integral_value(rounding=ROUND_HALF_UP))
    result["total"] = sum(result.values())
    return result
