DEFAULTS = {"brightness": 80, "autoplay": True, "footer": "Welcome"}


def resolve(site, screen):
    result = DEFAULTS.copy()
    for layer in (site, screen):
        for name in DEFAULTS:
            if layer.get(name) is not None:
                result[name] = layer[name]
    return result
