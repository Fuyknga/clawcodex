def peak(bookings, start, end):
    events = []
    for arrive, leave, count in bookings:
        if start <= arrive <= end:
            events.extend([(arrive, count), (leave, -count)])
    current = best = 0
    for _, delta in sorted(events, key=lambda e: (e[0], -e[1])):
        current += delta
        best = max(best, current)
    return best
