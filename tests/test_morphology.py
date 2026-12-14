"""shared.morphology must reproduce the scipy.ndimage calls it replaces."""
from __future__ import annotations

import numpy as np
import pytest

from shared import morphology

ndimage = pytest.importorskip("scipy.ndimage")


@pytest.fixture
def masks():
    rng = np.random.default_rng(7)
    blobs = rng.random((60, 80)) > 0.55
    ring = np.zeros((40, 40), bool)
    ring[10:30, 10:30] = True
    ring[15:25, 15:25] = False  # a hole
    ring[0:5, 0:5] = True  # touches the border
    line = rng.random(300) > 0.2
    return blobs, ring, line


@pytest.mark.parametrize("iterations", [1, 3, 15])
@pytest.mark.parametrize("border_value", [0, 1])
def test_erosion_matches_scipy(masks, iterations, border_value):
    blobs, ring, line = masks
    for mask in (blobs, ring, line):
        expected = ndimage.binary_erosion(mask, iterations=iterations, border_value=border_value)
        actual = morphology.binary_erosion(mask, iterations=iterations, border_value=border_value)
        np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("iterations", [1, 4, 30])
def test_dilation_matches_scipy(masks, iterations):
    blobs, ring, line = masks
    for mask in (blobs, ring, line):
        np.testing.assert_array_equal(
            morphology.binary_dilation(mask, iterations=iterations),
            ndimage.binary_dilation(mask, iterations=iterations),
        )


def test_opening_fill_and_labels_match_scipy(masks):
    blobs, ring, _ = masks
    for mask in (blobs, ring):
        np.testing.assert_array_equal(
            morphology.binary_opening_square(mask),
            ndimage.binary_opening(mask, structure=np.ones((3, 3))),
        )
        np.testing.assert_array_equal(morphology.binary_fill_holes(mask), ndimage.binary_fill_holes(mask))
        labels, slices = morphology.label_regions(mask)
        expected_labels, count = ndimage.label(mask)
        assert len(slices) == count
        # Same partition into regions, whatever the numbering.
        for region in range(1, count + 1):
            ours = np.unique(labels[expected_labels == region])
            assert ours.size == 1 and ours[0] > 0
            assert (labels == ours[0]).sum() == (expected_labels == region).sum()
            rows, cols = np.nonzero(expected_labels == region)
            assert slices[ours[0] - 1] == (slice(rows.min(), rows.max() + 1), slice(cols.min(), cols.max() + 1))


@pytest.mark.parametrize("size", [4, 5, 31])
@pytest.mark.parametrize("axis", [0, 1])
def test_uniform_filter_matches_scipy(size, axis):
    values = np.random.default_rng(3).random((40, 90)).astype(np.float32) * 100
    np.testing.assert_allclose(
        morphology.uniform_filter1d(values, size, axis=axis),
        ndimage.uniform_filter1d(values, size, axis=axis),
        rtol=1e-5, atol=1e-3,
    )
