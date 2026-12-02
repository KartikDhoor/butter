"""Basic metrics and calculation routines."""

def compute_total(items: list[float]) -> float:
    x = 0.0
    for val in items:
        x += val
    return x
