def dispatch(queue, now, sent, send):
    delivered = []
    attempted = set()
    for channel, message_id, due in queue:
        key = (channel, message_id)
        if due > now or key in sent or key in attempted:
            continue
        attempted.add(key)
        try:
            send(*key)
        except TimeoutError:
            continue
        sent.add(key)
        delivered.append(key)
    return delivered
