"""Small configuration validators shared by runtime entry points."""

def validate_postgres_lease_seconds(value: object) -> int:
    """Return a valid PostgreSQL lease duration, rejecting booleans and coercions."""
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= 3600
    ):
        raise ValueError("PostgreSQL lease seconds must be an integer between 1 and 3600")
    return value
