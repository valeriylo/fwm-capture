from typing import Literal

from pydantic import BaseModel, Field, model_validator

from shared.schemas.hsi import Binning, Roi
from shared.schemas.recording import ZifonScanConfig
from tis_camera.modes import parse_mode

MAX_EXPOSURE_SCAN_US = 500_000


class ExposureScanRequest(BaseModel):
    scan: ZifonScanConfig
    mode: str
    pixel_format: Literal["mono8", "mono16"] = "mono16"
    binning: Binning = Field(default_factory=Binning)
    roi: Roi | None = None
    dark_current_profile: str | None = Field(None, min_length=1, max_length=128)
    exposure_us: float = Field(gt=0, allow_inf_nan=False)
    gain_db: float = Field(allow_inf_nan=False)
    gain_min_db: float = Field(0, ge=0, le=120, allow_inf_nan=False)
    gain_max_db: float = Field(20, ge=0, le=120, allow_inf_nan=False)
    y_start: int = Field(ge=0, strict=True)
    y_end: int = Field(gt=0, strict=True)
    max_exposure_us: float | None = Field(MAX_EXPOSURE_SCAN_US, gt=0, le=MAX_EXPOSURE_SCAN_US, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_region(self):
        mode = parse_mode(self.mode)
        if self.gain_min_db > self.gain_max_db:
            raise ValueError("Минимальный Gain не должен превышать максимальный.")
        if self.scan.center_h is None:
            raise ValueError("Перед быстрым сканированием задайте центр кадра и выберите проход относительно центра.")
        if self.y_end <= self.y_start:
            raise ValueError("Укажите спектральную область ROI: начало Y меньше конца Y.")
        roi, bh, bv = self.roi, self.binning.horizontal, self.binning.vertical
        if roi and (roi.x < 0 or roi.y < 0 or roi.width <= 0 or roi.height <= 0
                    or roi.x+roi.width > mode.width or roi.y+roi.height > mode.height
                    or roi.x % bh or roi.y % bv or roi.width % bh or roi.height % bv):
            raise ValueError("ROI должен находиться внутри сенсора и соответствовать биннингу.")
        if self.y_end > (roi.height if roi else mode.height)//bv:
            raise ValueError("Спектральная область Y выходит за кадр после биннинга.")
        return self
