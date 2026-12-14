from storage import checkpoint, last_second, record


def sync_orders(db, merchant, feed, page_size=100):
    since = last_second(db, merchant) + 1
    newest = None
    while True:
        events, more = feed.list_events(since, limit=page_size)
        if not events:
            break
        for event in events:
            record(db, merchant, event)
        newest = events[-1][0]
        if more is None:
            break
        since = newest + 1
    if newest is not None:
        checkpoint(db, merchant, newest)
