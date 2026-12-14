from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from shared.schemas.hsi import Binning, Roi


class DarkCurrentRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    mode: str | None = None
    exposure_min_us: float = Field(gt=0, allow_inf_nan=False)
    exposure_max_us: float = Field(gt=0, allow_inf_nan=False)
    exposure_points: int = Field(9, ge=1, le=65, strict=True)
    gain_min_db: float = Field(ge=0, allow_inf_nan=False)
    gain_max_db: float = Field(ge=0, allow_inf_nan=False)
    gain_points: int = Field(5, ge=1, le=65, strict=True)
    frame_count: int = Field(16, ge=2, le=128, strict=True)
    pixel_formats: list[Literal["mono8", "mono16"]] = Field(
        default_factory=lambda: ["mono8", "mono16"], min_length=1, max_length=2,
    )
    binnings: list[Binning] = Field(
        default_factory=lambda: [Binning(), Binning(horizontal=2, vertical=2)],
        min_length=1, max_length=4,
    )
    roi: Roi | None = None

    @model_validator(mode="after")
    def validate_plan(self):
        self.name = self.name.strip()
        if not self.name or any(ord(char) < 32 for char in self.name):
            raise ValueError("Укажите название профиля без управляющих символов")
        for lower, upper, count, label in (
            (self.exposure_min_us, self.exposure_max_us, self.exposure_points, "экспозиции"),
            (self.gain_min_db, self.gain_max_db, self.gain_points, "Gain"),
        ):
            if lower > upper or (lower == upper) != (count == 1):
                raise ValueError(f"Для диапазона {label} выберите минимум ≤ максимум; одна точка означает одинаковые границы")
        if len(set(self.pixel_formats)) != len(self.pixel_formats):
            raise ValueError("Глубины сигнала не должны повторяться")
        factors = [(item.horizontal, item.vertical) for item in self.binnings]
        if len(set(factors)) != len(factors):
            raise ValueError("Значения биннинга не должны повторяться")
        if self.exposure_points * self.gain_points * len(factors) * len(self.pixel_formats) > 2048:
            raise ValueError("За один сбор можно измерить не более 2048 конфигураций")
        if self.roi and (self.roi.x < 0 or self.roi.y < 0 or self.roi.width <= 0 or self.roi.height <= 0):
            raise ValueError("ROI сенсора должен иметь положительный размер и неотрицательные смещения")
        return self


class DarkCurrentRenameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
