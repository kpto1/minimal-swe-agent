def stable_unique(values):
    return [v for i,v in enumerate(values) if i == 0 or v != values[i-1]]
