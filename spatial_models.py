from datetime import time
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Mode = Literal["foot", "bike", "bus", "subway", "drive"]
Goal = Literal["analyze_space", "recommend_activity", "direct_route"]
Category = Literal[
    "supermarket", "shopping_mall", "convenience", "bookstore", "fast_food", "hotpot",
    "chinese_cuisine", "bbq", "hospital", "bank", "pharmacy", "florist", "hotel",
    "park", "cinema", "amusement_park", "bar",
]


class SpatialPatch(BaseModel):
    """Only fields that a user can change with natural language."""
    model_config = ConfigDict(extra="forbid", strict=True)

    departure: str | None = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    arrival: str | None = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    mode: Mode | None = None
    category: Category | None = None
    stay_min: float | None = Field(default=None, ge=1, le=240, allow_inf_nan=False)
    limit: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class SpatialSlots(SpatialPatch):
    origin: list[float] | None = Field(default=None, min_length=2, max_length=2)
    destination: list[float] | None = Field(default=None, min_length=2, max_length=2)
    goal: Goal = "analyze_space"

    @field_validator("origin", "destination")
    @classmethod
    def in_service_area(cls, point):
        if point is not None and not (118 <= point[0] <= 120 and 30.8 <= point[1] <= 33):
            raise ValueError("请选择南京及周边的坐标")
        return point


def minutes(label):
    clock = time.fromisoformat(label)
    return clock.hour * 60 + clock.minute
