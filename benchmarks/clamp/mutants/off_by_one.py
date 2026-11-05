def clamp(value, minimum, maximum):
    if minimum > maximum: raise ValueError()
    return min(maximum, max(minimum, value)) + 1
