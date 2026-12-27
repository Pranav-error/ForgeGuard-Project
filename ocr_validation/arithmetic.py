"""Arithmetic consistency gate for financial documents -- FR-D4."""

TOLERANCE = 1.0  # round-off to a whole unit; a share of the total would let large amounts be changed


def check(fields: dict) -> bool | None:
    """None = not applicable (fields missing), True/False = gate result."""
    try:
        total = float(fields["total"])
        net = float(fields["net"])
        tax = float(fields["tax"])
    except (KeyError, ValueError):
        return None
    expected = net + tax
    return abs(total - expected) <= TOLERANCE
