from receipt_import import import_line

assert import_line({"goods": "2.15", "shipping": "1", "adjustment": "-0.10"})["total"] == 305
print("Smoke passed.")
