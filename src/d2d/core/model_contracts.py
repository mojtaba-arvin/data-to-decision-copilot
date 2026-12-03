"""Provider-neutral request and identity contracts for model integrations."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

_MAX_RESPONSE_BYTES = 65_536


class ModelProviderIdentity(BaseModel):
    """Caller-supplied immutable model release identity, not deployment attestation."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=256)
    revision: str = Field(min_length=1, max_length=256)


class StructuredGenerationRequest(BaseModel):
    """Bounded request passed to an injected structured-output provider."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    system_prompt: str
    user_prompt: str
    response_schema: dict[str, object]
    max_output_bytes: int = Field(ge=1, le=_MAX_RESPONSE_BYTES)


__all__ = ["ModelProviderIdentity", "StructuredGenerationRequest"]
