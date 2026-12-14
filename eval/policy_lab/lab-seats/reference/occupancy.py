from collections import Counter


def peak(bookings, start, end):
    changes = Counter()
    for arrive, leave, count in bookings:
        first, last = max(arrive, start), min(leave, end)
        if first < last and count > 0:
            changes[first] += count
            changes[last] -= count
    current = best = 0
    for moment in sorted(changes):
        current += changes[moment]
        best = max(best, current)
    return best
