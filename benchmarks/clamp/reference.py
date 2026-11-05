def clamp(value, minimum, maximum):
    if minimum > maximum:
        raise ValueError("minimum exceeds maximum")
    return min(maximum, max(minimum, value))
