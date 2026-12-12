"""What each rule's `params` must look like, checked when an admin changes them."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Paise = Annotated[int, Field(strict=True, ge=0, le=10**15)]


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Threshold(_Params):
    threshold_paise: Paise


class Velocity(_Params):
    max_count: int = Field(strict=True, ge=1, le=100_000)
    window_minutes: int = Field(strict=True, ge=1, le=7 * 24 * 60)


class DailyLimit(_Params):
    limit_paise: Paise


PARAMS: dict[str, type[_Params]] = {
    "LARGE_AMOUNT": Threshold,
    "VELOCITY": Velocity,
    "NEW_PAYEE_HIGH_VALUE": Threshold,
    "KYC_DAILY_LIMIT": DailyLimit,
}
