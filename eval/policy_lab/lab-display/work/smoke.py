from display_profile import resolve

settings = resolve({"footer": "West"}, {"brightness": 15})
assert settings == {"brightness": 15, "autoplay": True, "footer": "West"}
print("Smoke passed.")
