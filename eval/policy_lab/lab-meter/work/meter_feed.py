def page(rows, cursor, limit):
    ordered = sorted(rows, key=lambda row: row[0])
    remaining = [row for row in ordered if cursor is None or row[0] > cursor[0]]
    chunk = remaining[:limit]
    next_cursor = chunk[-1][:2] if len(chunk) == limit else None
    return chunk, next_cursor
