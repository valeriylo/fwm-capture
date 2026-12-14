"""Binary morphology and box filtering on OpenCV, matching scipy.ndimage.

The runtime must not import scipy (see tests/test_hsi_service_native.py), so
the few ndimage calls used by the scanner pipeline are re-implemented here
with the same structuring elements and border rules:

* scipy's default structure is the 4-connected cross; ``iterations=n``
  grows it to a diamond of radius n. ``cv2`` with a 3x3 cross kernel and
  ``iterations=n`` gives the same diamond.
* ``border_value`` is passed as an explicit constant border, because cv2's
  default erosion border is "max" (always true), unlike scipy's default 0.

tests/test_morphology.py checks each function against scipy when it is
installed.
"""
from __future__ import annotations

import cv2
import numpy as np

_CROSS = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))


def _as_image(mask: np.ndarray) -> tuple[np.ndarray, bool]:
    """uint8 2-D view of a 1-D or 2-D boolean mask; flag tells if it was 1-D."""
    mask = np.asarray(mask, dtype=bool)
    if mask.ndim == 1:
        return mask.astype(np.uint8)[None, :], True
    if mask.ndim != 2:
        raise ValueError("Mask must be 1-D or 2-D")
    return mask.astype(np.uint8), False


def _kernel(one_dimensional: bool) -> np.ndarray:
    # In 1-D scipy's default structure is [1, 1, 1].
    return np.ones((1, 3), np.uint8) if one_dimensional else _CROSS


def binary_erosion(mask: np.ndarray, iterations: int = 1, border_value: int = 0) -> np.ndarray:
    """scipy.ndimage.binary_erosion(mask, iterations=n, border_value=b)."""
    image, flat = _as_image(mask)
    if iterations <= 0:
        return image[0].astype(bool) if flat else image.astype(bool)
    out = cv2.erode(
        image, _kernel(flat), iterations=int(iterations),
        borderType=cv2.BORDER_CONSTANT, borderValue=int(bool(border_value)),
    )
    return out[0].astype(bool) if flat else out.astype(bool)


def binary_dilation(mask: np.ndarray, iterations: int = 1) -> np.ndarray:
    """scipy.ndimage.binary_dilation(mask, iterations=n) (border 0)."""
    image, flat = _as_image(mask)
    if iterations <= 0:
        return image[0].astype(bool) if flat else image.astype(bool)
    out = cv2.dilate(image, _kernel(flat), iterations=int(iterations),
                     borderType=cv2.BORDER_CONSTANT, borderValue=0)
    return out[0].astype(bool) if flat else out.astype(bool)


def binary_opening_square(mask: np.ndarray, size: int = 3) -> np.ndarray:
    """scipy.ndimage.binary_opening(mask, structure=np.ones((size, size)))."""
    image, flat = _as_image(mask)
    if flat:
        raise ValueError("Opening expects a 2-D mask")
    kernel = np.ones((size, size), np.uint8)
    # Both steps with a 0 border, as scipy does by default.
    eroded = cv2.erode(image, kernel, borderType=cv2.BORDER_CONSTANT, borderValue=0)
    opened = cv2.dilate(eroded, kernel, borderType=cv2.BORDER_CONSTANT, borderValue=0)
    return opened.astype(bool)


def binary_fill_holes(mask: np.ndarray) -> np.ndarray:
    """scipy.ndimage.binary_fill_holes(mask): background not 4-connected to the border."""
    image, flat = _as_image(mask)
    if flat:
        raise ValueError("Hole filling expects a 2-D mask")
    padded = np.pad(image, 1)
    flood = padded.copy()
    seed_mask = np.zeros((padded.shape[0] + 2, padded.shape[1] + 2), np.uint8)
    cv2.floodFill(flood, seed_mask, (0, 0), 1, flags=4)
    holes = flood == 0
    return (padded.astype(bool) | holes)[1:-1, 1:-1]


def label_regions(mask: np.ndarray) -> tuple[np.ndarray, list[tuple[slice, slice] | None]]:
    """Labels and bounding slices of 4-connected regions.

    Same contract as ``ndimage.label`` followed by ``ndimage.find_objects``:
    region ``i`` has label ``i + 1`` and bounding box ``slices[i]``.
    """
    image, flat = _as_image(mask)
    if flat:
        raise ValueError("Labelling expects a 2-D mask")
    count, labels, stats, _ = cv2.connectedComponentsWithStats(image, connectivity=4, ltype=cv2.CV_32S)
    slices: list[tuple[slice, slice] | None] = []
    for index in range(1, count):
        x, y, width, height = (int(v) for v in stats[index, :4])
        slices.append((slice(y, y + height), slice(x, x + width)))
    return labels, slices


def uniform_filter1d(values: np.ndarray, size: int, axis: int = -1) -> np.ndarray:
    """scipy.ndimage.uniform_filter1d on a 2-D float array (mode 'reflect')."""
    array = np.asarray(values, dtype=np.float32)
    if array.ndim != 2:
        raise ValueError("uniform_filter1d expects a 2-D array")
    axis = axis % 2
    # scipy centres even windows one sample to the left of cv2's anchor.
    anchor = (size // 2, 0) if axis == 1 else (0, size // 2)
    ksize = (size, 1) if axis == 1 else (1, size)
    return cv2.blur(array, ksize, anchor=anchor, borderType=cv2.BORDER_REFLECT)
