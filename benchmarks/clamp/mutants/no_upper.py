def clamp(value, minimum, maximum):
    if minimum > maximum: raise ValueError()
    return max(value, minimum)
