import json
from pathlib import Path

import numpy as np
import pytest
import tifffile

from services.hsi.cube import HsiCube
from services.hsi.formats import load_cube, save_cube


@pytest.mark.parametrize("suffix", [".tiff", ".tif", ".dat"])
@pytest.mark.parametrize("dtype", [np.uint8, np.uint16, np.float32])
@pytest.mark.parametrize("shape", [(3, 5, 7), (1, 5, 7), (3, 1, 7), (3, 5, 1), (1, 1, 1)])
def test_roundtrip_values_dimensions_and_wavelengths(tmp_path, suffix, dtype, shape):
    data = np.arange(np.prod(shape), dtype=dtype).reshape(shape)
    if dtype == np.float32:
        data = data / 7 - 3
    wavelengths = np.linspace(400.25, 1000.5, shape[-1]).tolist()
    cube = HsiCube(data, wavelengths, {"capture": {"exposure": 120.5}, "note": "Скан {1}"})
    data_path, hdr_path = save_cube(tmp_path / f"cube{suffix}", cube)

    for source in (data_path, hdr_path):
        loaded = load_cube(source)
        np.testing.assert_array_equal(loaded.data, data)
        assert loaded.data.dtype == np.dtype(dtype)
        assert loaded.shape == shape
        assert loaded.wavelengths == wavelengths
        assert loaded.metadata["capture"] == {"exposure": 120.5}
        assert loaded.metadata["note"] == "Скан {1}"
    assert not list(tmp_path.glob(".*.tmp"))


@pytest.mark.parametrize("interleave", ["bsq", "bil", "bip"])
@pytest.mark.parametrize("byte_order", [0, 1])
@pytest.mark.parametrize("dtype,code", [(np.uint8, 1), (np.int16, 2), (np.uint16, 12), (np.float32, 4), (np.float64, 5)])
def test_envi_standard_interleave_endian_and_offset(tmp_path, interleave, byte_order, dtype, code):
    data = np.arange(2 * 5 * 3).reshape(2, 5, 3).astype(dtype)
    if np.issubdtype(dtype, np.floating):
        data = data / 9 - 1
    storage = data.transpose(2, 0, 1) if interleave == "bsq" else data.transpose(0, 2, 1) if interleave == "bil" else data
    path = tmp_path / "cube.dat"
    with path.open("wb") as stream:
        stream.write(b"HEADER!")
        stream.write(storage.astype(np.dtype(dtype).newbyteorder(">" if byte_order else "<")).tobytes())
    path.with_suffix(".hdr").write_text(
        "ENVI\n"
        f"samples = 5\nlines = 2\nbands = 3\ndata type = {code}\n"
        f"interleave = {interleave.upper()}\nbyte order = {byte_order}\nheader offset = 7\n"
        "wavelength = {400.25,\n 500.5,\n 650.75}\n",
        encoding="utf-8",
    )

    loaded = load_cube(path)
    np.testing.assert_array_equal(loaded.data, data)
    assert loaded.data.dtype == np.dtype(dtype)
    assert loaded.wavelengths == [400.25, 500.5, 650.75]


def test_legacy_rasterio_band_first_tiff_with_hdr(tmp_path):
    data = (np.arange(2 * 4 * 7).reshape(2, 4, 7) * 811).astype(np.uint16)
    path = tmp_path / "legacy.tiff"
    # Rasterio's interleave='band' layout is a single page of separate samples.
    tifffile.imwrite(path, data.transpose(2, 0, 1), photometric="minisblack", planarconfig="separate", metadata=None)
    path.with_suffix(".hdr").write_text(
        "ENVI\nsamples = 4\nlines = 2\nbands = 7\nfile type = TIFF\n"
        "interleave = bip\nwavelength = {410, 420, 430, 440, 450, 460, 470}\n",
        encoding="utf-8",
    )

    loaded = load_cube(path)
    np.testing.assert_array_equal(loaded.data, data)
    assert loaded.data.dtype == np.uint16
    assert loaded.wavelengths == [410, 420, 430, 440, 450, 460, 470]


def test_legacy_tiff_json_metadata_and_hdr_precedence(tmp_path):
    data = np.arange(4 * 5 * 3, dtype=np.uint8).reshape(4, 5, 3)
    path = tmp_path / "legacy.tiff"
    tifffile.imwrite(path, data.transpose(2, 0, 1), photometric="minisblack", planarconfig="separate", metadata=None)
    json_path = path.with_name("legacy_metadata.json")
    json_path.write_text(json.dumps({"wavelengths": [10, 20, 30], "coordinates": {"center": [1, 2]}}))
    loaded = load_cube(path)
    assert loaded.wavelengths == [10, 20, 30]
    assert loaded.metadata["coordinates"] == {"center": [1, 2]}
    path.with_suffix(".hdr").write_text("ENVI\nwavelength = {400, 500, 600}\n")
    assert load_cube(path).wavelengths == [400, 500, 600]
    assert load_cube(path, path_to_metadata=json_path).wavelengths == [10, 20, 30]


def test_tiff_embedded_metadata_without_sidecar(tmp_path):
    data = np.arange(4 * 5 * 6, dtype=np.uint16).reshape(4, 5, 6)
    path, hdr = HsiCube(data, [410, 420, 430, 440, 450, 460], {"sensor": "test"}).save(tmp_path / "cube.tiff")
    hdr.unlink()
    loaded = load_cube(path)
    np.testing.assert_array_equal(loaded.data, data)
    assert loaded.wavelengths == [410, 420, 430, 440, 450, 460]
    assert loaded.metadata["sensor"] == "test"


def test_tiff_saved_as_separate_bands_without_rgb_conversion(tmp_path):
    data = np.full((4, 5, 3), 32000, dtype=np.uint16)
    path, _ = save_cube(tmp_path / "cube.tiff", HsiCube(data))
    with tifffile.TiffFile(path) as image:
        assert image.pages[0].planarconfig == tifffile.PLANARCONFIG.SEPARATE
        assert image.pages[0].photometric == tifffile.PHOTOMETRIC.MINISBLACK
        assert image.series[0].shape == (3, 4, 5)
    np.testing.assert_array_equal(load_cube(path).data, data)


@pytest.mark.parametrize("rgb", [False, True])
def test_external_grayscale_or_rgb_tiff_preserves_16_bits(tmp_path, rgb):
    shape = (4, 5, 3) if rgb else (4, 5)
    data = np.arange(np.prod(shape), dtype=np.uint16).reshape(shape) * 911
    path = tmp_path / "external.tif"
    tifffile.imwrite(path, data, photometric="rgb" if rgb else "minisblack", metadata=None)
    loaded = load_cube(path)
    np.testing.assert_array_equal(loaded.data, data if rgb else data[:, :, None])
    assert loaded.data.dtype == np.uint16


def test_tiff_pages_are_bands(tmp_path):
    data = np.arange(7 * 4 * 5, dtype=np.uint16).reshape(7, 4, 5)
    path = tmp_path / "pages.tif"
    tifffile.imwrite(path, data, photometric="minisblack", metadata=None)
    np.testing.assert_array_equal(load_cube(path).data, data.transpose(1, 2, 0))


def test_legacy_envi_metadata_header_name(tmp_path):
    path, hdr = save_cube(tmp_path / "cube.dat", HsiCube(np.arange(30, dtype=np.uint16).reshape(2, 5, 3)))
    hdr.rename(tmp_path / "cube_metadata.hdr")
    assert load_cube(path).shape == (2, 5, 3)


def test_envi_save_header_path_and_raw_extension(tmp_path):
    cube = HsiCube(np.arange(30, dtype=np.float32).reshape(2, 5, 3))
    path, hdr = save_cube(tmp_path / "cube.hdr", cube)
    assert path == tmp_path / "cube.dat"
    assert hdr == tmp_path / "cube.hdr"
    raw, hdr = save_cube(tmp_path / "raw.raw", cube)
    np.testing.assert_array_equal(load_cube(hdr).data, cube.data)
    np.testing.assert_array_equal(load_cube(raw).data, cube.data)


@pytest.mark.parametrize("modification,match", [
    ("samples = 9", "size"),
    ("data type = 99", "data type"),
    ("byte order = 2", "byte order"),
    ("header offset = -1", "offset"),
    ("interleave = invalid", "interleave"),
    ("bands = 0", "dimensions"),
])
def test_invalid_envi_headers_are_rejected(tmp_path, modification, match):
    path, hdr = save_cube(tmp_path / "cube.dat", HsiCube(np.zeros((2, 5, 3), dtype=np.uint16)))
    key = modification.split(" = ")[0]
    lines = [line if not line.startswith(key + " = ") else modification for line in hdr.read_text().splitlines()]
    hdr.write_text("\n".join(lines) + "\n")
    with pytest.raises(ValueError, match=match):
        load_cube(path)


def test_truncated_or_extra_envi_data_is_rejected(tmp_path):
    path, _ = save_cube(tmp_path / "cube.dat", HsiCube(np.zeros((2, 5, 3), dtype=np.uint16)))
    original = path.read_bytes()
    for invalid in (original[:-1], original + b"extra"):
        path.write_bytes(invalid)
        with pytest.raises(ValueError, match="size"):
            load_cube(path)


@pytest.mark.parametrize("header", ["not ENVI\n", "ENVI\nwavelength = {1, 2\n", "ENVI\nsamples = abc\n", "ENVI\nsamples = 1\nsamples = 2\n"])
def test_invalid_header_syntax_is_rejected(tmp_path, header):
    path = tmp_path / "cube.dat"
    path.write_bytes(b"\0")
    path.with_suffix(".hdr").write_text(header)
    with pytest.raises(ValueError):
        load_cube(path)


def test_missing_envi_metadata_is_rejected(tmp_path):
    path = tmp_path / "cube.dat"
    path.write_bytes(b"\0")
    with pytest.raises(ValueError, match="hdr"):
        load_cube(path)


def test_tiff_metadata_dimensions_and_wavelength_count_are_validated(tmp_path):
    path, hdr = save_cube(tmp_path / "cube.tiff", HsiCube(np.zeros((2, 5, 3), dtype=np.uint16)))
    hdr.write_text("ENVI\nlines = 1\n")
    with pytest.raises(ValueError, match="dimensions"):
        load_cube(path)
    hdr.write_text("ENVI\nwavelength = {400, 500}\n")
    with pytest.raises(ValueError, match="count"):
        load_cube(path)


def test_multiple_tiff_series_are_rejected(tmp_path):
    path = tmp_path / "multi.tif"
    with tifffile.TiffWriter(path) as writer:
        writer.write(np.zeros((4, 5), np.uint16))
        writer.write(np.zeros((7, 8), np.uint16))
    with pytest.raises(ValueError, match="one image series"):
        load_cube(path)


def test_volume_tiff_axes_are_rejected(tmp_path):
    path = tmp_path / "volume.tif"
    tifffile.imwrite(path, np.zeros((7, 4, 5), np.uint16), photometric="minisblack", metadata={"axes": "ZYX"})
    with pytest.raises(ValueError, match="axis"):
        load_cube(path)


def test_cube_rejects_empty_or_incorrect_data_and_wavelengths():
    for data in (np.zeros((2, 5)), np.zeros((0, 5, 3)), np.zeros((2, 5, 3), dtype=object)):
        with pytest.raises(ValueError):
            HsiCube(data)
    with pytest.raises(ValueError, match="count"):
        HsiCube(np.zeros((2, 5, 3)), [400])
    with pytest.raises(ValueError, match="finite"):
        HsiCube(np.zeros((2, 5, 3)), [400, 500, np.nan])


def test_unsupported_save_dtype_or_extension_does_not_create_output(tmp_path):
    with pytest.raises(ValueError, match="dtype"):
        save_cube(tmp_path / "unsupported.dat", HsiCube(np.zeros((2, 5, 3), dtype=np.float16)))
    with pytest.raises(ValueError, match="extension"):
        save_cube(tmp_path / "unsupported.png", HsiCube(np.zeros((2, 5, 3), dtype=np.uint16)))
    assert list(tmp_path.iterdir()) == []


def test_invalid_metadata_does_not_overwrite_existing_cube(tmp_path):
    path = tmp_path / "cube.dat"
    path.write_bytes(b"original")
    with pytest.raises(TypeError, match="serializable"):
        save_cube(path, HsiCube(np.zeros((2, 5, 3)), metadata={"invalid": object()}))
    assert path.read_bytes() == b"original"


def test_numpy_and_path_metadata_are_serialized(tmp_path):
    cube = HsiCube(np.zeros((2, 5, 3)), metadata={"gain": np.float32(1.25), "roi": np.array([1, 2]), "source": Path("scan.avi")})
    path, _ = save_cube(tmp_path / "cube.dat", cube)
    loaded = load_cube(path)
    assert loaded.metadata["gain"] == 1.25
    assert loaded.metadata["roi"] == [1, 2]
    assert loaded.metadata["source"] == "scan.avi"
