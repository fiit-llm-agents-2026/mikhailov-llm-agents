from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    user_id: str = Field(min_length=1, max_length=100, pattern=r"^[\w-]+$")
    message: str | None = Field(default=None, min_length=1, max_length=12000)
    decision: Literal["approve", "reject", "edit"] | None = None
    edited_text: str | None = Field(default=None, min_length=1, max_length=12000)
    source: Literal["api", "telegram"] = "api"

    @model_validator(mode="after")
    def validate_turn(self) -> Self:
        if (self.message is None) == (self.decision is None):
            raise ValueError("send either message or decision")
        if (self.decision == "edit") != (self.edited_text is not None):
            raise ValueError("edited_text is required only for edit")
        return self
