from delivery import dispatch

sent = set()
queue = [("email", "p", 5)]
assert dispatch(queue, 6, sent, lambda *args: None) == [("email", "p")]
assert dispatch(queue, 7, sent, lambda *args: None) == []
print("Smoke passed.")
