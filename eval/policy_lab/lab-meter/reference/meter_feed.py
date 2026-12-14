def page(rows, cursor, limit):
    latest = {row[:2]: row for row in rows}
    keys = [key for key in sorted(latest) if cursor is None or key > cursor]
    chunk = [latest[key] for key in keys[:limit]]
    return chunk, keys[limit - 1] if len(keys) > limit else None
