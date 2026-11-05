def clamp(value, minimum, maximum):
    if minimum > maximum: raise ValueError()
    return min(value, maximum)
