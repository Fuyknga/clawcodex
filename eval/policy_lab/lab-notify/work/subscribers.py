def recipients(groups, overrides, blocked, fallback=True):
    users = []
    for group in groups:
        for user in group:
            if user and (overrides.get(user) or fallback) and user not in blocked:
                users.append(user)
    return sorted(set(users))
