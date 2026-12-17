from __future__ import annotations

import pytest

from d2d.validation import validate_postgres_lease_seconds


@pytest.mark.parametrize("value", [1, 30, 3600])
def test_validate_postgres_lease_seconds_accepts_supported_range(value: int) -> None:
    assert validate_postgres_lease_seconds(value) == value


@pytest.mark.parametrize("value", [True, False, 0, 3601, "30", None])
def test_validate_postgres_lease_seconds_rejects_invalid_values(value: object) -> None:
    with pytest.raises(ValueError, match="integer between 1 and 3600"):
        validate_postgres_lease_seconds(value)
