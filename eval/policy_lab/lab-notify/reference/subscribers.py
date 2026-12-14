def recipients(groups, overrides, blocked, fallback=True):
    members = dict.fromkeys(user for group in groups for user in group)
    users = []
    for user in members:
        choice = overrides.get(user)
        enabled = fallback if choice is None else choice
        if enabled and user not in blocked:
            users.append(user)
    return users
