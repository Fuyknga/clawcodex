def dispatch(queue, now, sent, send):
    delivered = []
    for channel, message_id, due in queue:
        key = (channel, message_id)
        if due >= now or key in sent:
            continue
        sent.add(key)
        try:
            send(*key)
        except TimeoutError:
            continue
        delivered.append(key)
    return delivered
