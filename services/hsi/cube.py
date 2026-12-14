from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np


@dataclass
class HsiCube:
    """A cube in (lines, samples, bands) order, without processing dependencies."""

    data: np.ndarray
    wavelengths: list[float] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.data = np.asarray(self.data)
        if self.data.ndim != 3 or any(size <= 0 for size in self.data.shape):
            raise ValueError("HSI data must have positive (lines, samples, bands) dimensions")
        if self.data.dtype.kind not in "uifc":
            raise ValueError(f"Unsupported HSI dtype: {self.data.dtype}")
        self.wavelengths = [float(value) for value in self.wavelengths] if self.wavelengths is not None else []
        if self.wavelengths and len(self.wavelengths) != self.data.shape[2]:
            raise ValueError("Wavelength count does not match the number of HSI bands")
        if not all(np.isfinite(value) for value in self.wavelengths):
            raise ValueError("HSI wavelengths must be finite numbers")
        if not isinstance(self.metadata, dict):
            raise ValueError("HSI metadata must be a dictionary")

    @property
    def shape(self) -> tuple[int, int, int]:
        return self.data.shape

    @property
    def dtype(self) -> np.dtype:
        return self.data.dtype

    @property
    def count_channels(self) -> int:
        return self.data.shape[2]

    def save(self, path: str | Path) -> tuple[Path, Path]:
        from services.hsi.formats import save_cube

        return save_cube(path, self)
