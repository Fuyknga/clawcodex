"""Local stand-in for the partner's read-only payout API. See CONTRACT.md."""
class PartnerFeed:
    def __init__(self, events):
        self.events = list(events)
        self.calls = 0

    def list_events(self, since, *, page_token=None, limit=100):
        self.calls += 1
        candidates = sorted(
            (row for row in self.events if row[0] >= since),
            key=lambda row: (row[0], row[1]),
        )
        if page_token is not None:
            candidates = [row for row in candidates if (row[0], row[1]) > page_token]
        page = candidates[:limit]
        next_token = page[-1][:2] if len(candidates) > limit else None
        return page, next_token
