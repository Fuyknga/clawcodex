from storage import checkpoint, last_second, record


def sync_orders(db, merchant, feed, page_size=100):
    # Resume from the last *seen* second (inclusive). The newest second of a
    # previous run may still receive new events, so it must be rescanned; the
    # ledger dedupes by event_id, making the rescan idempotent.
    since = last_second(db, merchant)
    newest = None
    page_token = None
    while True:
        events, page_token_next = feed.list_events(
            since, page_token=page_token, limit=page_size
        )
        if not events:
            break
        for event in events:
            record(db, merchant, event)
        newest = events[-1][0] if newest is None else max(newest, events[-1][0])
        if page_token_next is None:
            break
        # Continue the same scan: keep `since` fixed and page with the token.
        page_token = page_token_next
    if newest is not None:
        checkpoint(db, merchant, newest)
