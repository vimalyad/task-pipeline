def assess(got, expected):
    return isinstance(got, dict) and type(got.get("sum")) is int and got["sum"] == expected["sum"]
