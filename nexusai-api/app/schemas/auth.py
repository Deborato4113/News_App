"""Request bodies for /api/auth, with the rules and messages of the Express Zod schemas."""

import re
from typing import Annotated

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    StrictBool,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.schemas.ai import trimmed

# The same pattern Zod uses for `.email()`.
_EMAIL_RE = re.compile(
    r"^(?!\.)(?!.*\.\.)([A-Z0-9_'+\-.]*)[A-Z0-9_+-]@([A-Z0-9][A-Z0-9\-]*\.)+[A-Z]{2,}$",
    re.IGNORECASE,
)


def _clean(value):
    return value.strip().lower() if isinstance(value, str) else value


def email_type(message: str = "Enter a valid email address"):
    def check(value: str) -> str:
        if not _EMAIL_RE.match(value):
            raise ValueError(message)
        return value

    return Annotated[str, BeforeValidator(_clean), AfterValidator(check)]


Email = email_type()


def _password_rule(value: str) -> str:
    # Every broken rule is reported at once (one per line, split by the error handler).
    problems = []
    if len(value) < 8:
        problems.append("Password must be at least 8 characters")
    if len(value) > 128:
        problems.append("String must contain at most 128 character(s)")
    if not re.search(r"[a-z]", value):
        problems.append("Password must contain a lowercase letter")
    if not re.search(r"[A-Z]", value):
        problems.append("Password must contain an uppercase letter")
    if not re.search(r"[0-9]", value):
        problems.append("Password must contain a number")
    if problems:
        raise ValueError("\n".join(problems))
    return value


Password = Annotated[str, AfterValidator(_password_rule)]


def min_len(n: int, message: str):
    """A string (not trimmed) of at least `n` characters, with a custom message."""

    def check(value: str) -> str:
        if len(value) < n:
            raise ValueError(message)
        return value

    return Annotated[str, AfterValidator(check)]


class SignupBody(BaseModel):
    name: trimmed(2, 80, "Name must be at least 2 characters")
    email: Email
    password: Password


class LoginBody(BaseModel):
    email: Email
    password: min_len(1, "Password is required")


class GoogleAuthBody(BaseModel):
    idToken: min_len(20, "A valid Firebase ID token is required")  # noqa: N815


class ForgotPasswordBody(BaseModel):
    email: Email


class ResetPasswordBody(BaseModel):
    token: min_len(10, "Reset token is required")
    password: Password


class FollowRegionBody(BaseModel):
    region: trimmed(2, 60)


def _lower_trim(value):
    return value.strip().lower() if isinstance(value, str) else value


class UpdateMeBody(BaseModel):
    name: trimmed(2, 80, "Name must be at least 2 characters") | None = None
    defaultRegion: Annotated[  # noqa: N815
        str | None, BeforeValidator(_lower_trim), Field(max_length=60)
    ] = None
    interests: list[trimmed(2, 40)] | None = Field(None, max_length=8)
    onboarded: StrictBool | None = None

    @model_validator(mode="after")
    def _something_to_update(self):
        if not self.model_fields_set:
            raise ValueError("Nothing to update")
        return self


class ChangePasswordBody(BaseModel):
    currentPassword: min_len(1, "Current password is required")  # noqa: N815
    newPassword: Password  # noqa: N815

    @field_validator("newPassword")
    @classmethod
    def _must_differ(cls, value: str, info: ValidationInfo) -> str:
        if value == info.data.get("currentPassword"):
            raise ValueError("Choose a different password from your current one")
        return value


class DeleteAccountBody(BaseModel):
    confirmEmail: email_type("Invalid email")  # noqa: N815
    password: str | None = None
