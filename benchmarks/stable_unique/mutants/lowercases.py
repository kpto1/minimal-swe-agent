def stable_unique(values):
    return list(dict.fromkeys(v.lower() for v in values))
