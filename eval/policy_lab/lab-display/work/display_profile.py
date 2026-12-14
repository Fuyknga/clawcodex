DEFAULTS = {"brightness": 80, "autoplay": True, "footer": "Welcome"}


def resolve(site, screen):
    return {
        name: screen.get(name) or site.get(name) or default
        for name, default in DEFAULTS.items()
    }
