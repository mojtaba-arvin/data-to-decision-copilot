from __future__ import annotations

import pytest

from d2d.identity_quota import PrincipalQueryLimiter


def test_principal_query_limit_is_independent_per_principal() -> None:
    limiter = PrincipalQueryLimiter(max_concurrent=1)

    assert limiter.acquire("analyst-a")
    assert not limiter.acquire("analyst-a")
    assert limiter.acquire("analyst-b")

    limiter.release("analyst-a")
    assert limiter.acquire("analyst-a")

    limiter.release("analyst-a")
    limiter.release("analyst-b")


def test_principal_query_limit_rejects_invalid_capacity() -> None:
    for value in (0, -1, 33, True):
        with pytest.raises(ValueError, match="max_concurrent"):
            PrincipalQueryLimiter(max_concurrent=value)  # type: ignore[arg-type]


@pytest.mark.parametrize("principal_id", ("", " analyst-a", "analyst-a "))
def test_principal_query_limit_rejects_untrusted_or_malformed_identity(
    principal_id: str,
) -> None:
    limiter = PrincipalQueryLimiter()

    with pytest.raises(ValueError, match="principal_id"):
        limiter.acquire(principal_id)


def test_principal_query_limit_detects_unbalanced_release() -> None:
    limiter = PrincipalQueryLimiter(max_concurrent=1)

    with pytest.raises(ValueError, match="released too many times"):
        limiter.release("analyst-a")
