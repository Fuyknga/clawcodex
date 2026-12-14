from subscribers import recipients

assert recipients([[1, 2], [2, 3]], {}, {3}) == [1, 2]
print("ok")
