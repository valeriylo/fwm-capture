"""Native-precision display and metering correction without changing camera data."""
import numpy as np


def subtract_dark(frame: np.ndarray, mean: np.ndarray) -> np.ndarray:
    if mean.shape != frame.shape:
        raise ValueError("Геометрия темновой карты не соответствует кадру")
    corrected = np.subtract(frame, mean, dtype=np.float32)
    np.clip(corrected, 0, np.iinfo(frame.dtype).max, out=corrected)
    return corrected
