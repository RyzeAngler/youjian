"""Shared validation, service names and application errors."""

from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints, model_validator

ServiceName = Literal["llm", "stt", "tts", "image", "video"]


def nonblank(value: str) -> str:
    """Keep user text intact while rejecting blank fields."""
    if not value.strip():
        raise ValueError("blank text")
    return value


NonBlank = Annotated[str, StringConstraints(min_length=1), AfterValidator(nonblank)]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Patch(Schema):
    @model_validator(mode="after")
    def require_change(self) -> Self:
        """Reject empty patch objects, including nested objects."""
        if not self.model_fields_set:
            raise ValueError("empty patch")
        return self


class ErrorView(Schema):
    code: str
    message: str
    service: ServiceName | None = None


class ApiError(Exception):
    """A safe problem response for API clients and chat bubbles."""

    def __init__(
        self, status_code: int, code: str, message: str, service: ServiceName | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.detail = ErrorView(code=code, message=message, service=service)
