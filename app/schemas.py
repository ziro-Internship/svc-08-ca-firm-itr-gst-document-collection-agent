"""Structured response schemas for the CA Agent."""

from typing import Any

from pydantic import BaseModel, Field


class AgentResponse(BaseModel):
    status: str = Field(
        description="Response status: success, pending or error"
    )

    message: str = Field(
        description="Human-readable response from the agent"
    )

    data: Any = Field(
        default=None,
        description="Relevant information retrieved by the agent"
    )

    requires_approval: bool = Field(
        default=False,
        description="Whether human approval is required"
    )