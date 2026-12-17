"""Milestone 5: cube review (quality checks, spectra) and the one-archive export.

Synthetic frames as in test_reflectance_build_native.py, built by the native
engine, then reviewed and exported through the same functions the API uses.
"""
from __future__ import annotations

import io
import json
import os
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import tifffile
from fastapi import FastAPI
from fastapi.testclient import TestClient

from services.hsi.export import export_plan, export_sources, stream_zip
from services.hsi.quality import line_runs, point_spectrum, ptfe_profile, raw_clipping
from services.hsi.review import build_review
from services.hsi.service import HSIBuilderAdapter, HsiBuildService
from services.hsi.viewer import hsi_to_info, load_hsi_cube
from shared.schemas.hsi import BuildParams

ROWS, SAMPLES, LINES = 40, 64, 120
BAND_ROWS = (5, 30)
DARK = 100
OBJECT_LINES, OBJECT_SAMPLES = slice(50, 80), slice(10, 40)
GLINT = (60, 20)  # (line, sample) clipped in every band


def _sidecar(path, frame_count, extra=None):
    bands = BAND_ROWS[1] - BAND_ROWS[0]
    payload = {
        "hyper_device_params": {
            "roi": {"top_left": [0, BAND_ROWS[0]], "bottom_right": [SAMPLES, BAND_ROWS[1]]},
            "wavelengths": list(np.linspace(1000, 400, bands)),
            "flip_wavelengths": True,
            "frame_orientation": "h",
        },
        "capture_settings": {
            "bits_per_pixel": 16, "video_width": SAMPLES, "video_height": ROWS, "frame_count": frame_count,
            "exposure_us": 190000.0, "gain_db": 6.9, "pixel_format": "mono16",
            "binning": {"horizontal": 2, "vertical": 2},
        },
        "spectral_geometry": {
            "calibration": {"zero_order_row": 100.0, "side": -1, "coefficients": [2.4, 0.0],
                            "range_nm": [400, 1000], "method": "laser_2nd_order"},
            "capture": {"offset_y": 780, "binning_vertical": 2, "height": ROWS},
            "band_rows": list(BAND_ROWS),
            "coverage_nm": [400, 1000],
            "complete": True,
        },
    }
    payload.update(extra or {})
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_frames(folder, frames):
    folder.mkdir()
    for index, frame in enumerate(frames):
        assert cv2.imwrite(str(folder / f"frame_{index:05d}.png"), frame)


@pytest.fixture
def built(tmp_path):
    """A reflectance cube with PTFE lines 0-32, an object and one glint."""

    rows = np.arange(ROWS)[:, None]
    cols = np.arange(SAMPLES)[None, :]
    panel = 2000 + 40 * (ROWS - rows) + 600 * np.exp(-((cols - 32) / 30) ** 2)
    scan = []
    for line in range(LINES):
        frame = np.full((ROWS, SAMPLES), DARK, np.float64)
        signal = panel.copy()
        if OBJECT_LINES.start <= line < OBJECT_LINES.stop:
            signal[:, OBJECT_SAMPLES] *= 0.3 / 0.99
        frame[BAND_ROWS[0]:BAND_ROWS[1]] += signal[BAND_ROWS[0]:BAND_ROWS[1]]
        if line == GLINT[0]:
            frame[BAND_ROWS[0]:BAND_ROWS[1], GLINT[1]] = 65535
        scan.append(np.rint(frame).astype(np.uint16))
    _write_frames(tmp_path / "scan_frames", scan)
    (tmp_path / "scan_frame_times.json").write_text("[]", encoding="utf-8")
    _sidecar(tmp_path / "scan_build_params.json", LINES, {"acquisition": {
        "motion_frame_start": 2, "motion_frame_end": LINES - 3, "frame_count": LINES, "motion_lines": LINES - 4,
        "velocity_cv": 0.05, "stage_mode": "automated", "qc_flags": [],
        "camera_start_timestamp": "2026-12-15T12:36:21+00:00", "session_id": "session_test", "scan_id": "scan_test",
    }})
    _write_frames(tmp_path / "dark_frames", [np.full((ROWS, SAMPLES), DARK, np.uint16)] * 6)
    _sidecar(tmp_path / "dark_build_params.json", 6)
    # The review dates the dark by its sidecar's mtime: keep it 10 min before
    # the scan above, so the check does not depend on the day the test runs.
    dark_time = datetime(2026, 12, 15, 12, 26, 21, tzinfo=timezone.utc).timestamp()
    os.utime(tmp_path / "dark_build_params.json", (dark_time, dark_time))
    params = BuildParams(
        source_path=str(tmp_path / "scan_frames"),
        dark_current_path=str(tmp_path / "dark_frames"),
        white_lines=(0, 33),
        stray_light_correction=False,
        output_format="envi",
    )
    info = HSIBuilderAdapter().build(params, tmp_path / "hsi" / "scan")
    return SimpleNamespace(root=tmp_path, params=params, info=info)


# --- quality numbers ------------------------------------------------------


def test_raw_clipping_counts_positions_and_wavelengths():
    data = np.zeros((4, 5, 3), np.uint16)
    data[1, 2, 1] = 65535
    data[3, 0, 2] = 65000  # >= 99 % of full scale
    data[0, 0, 0] = 64000  # below
    clipping = raw_clipping(data, [400.0, 500.0, 600.0])
    assert (clipping.clipped_pixels, clipping.pixels, clipping.peak) == (2, 20, 65535)
    assert clipping.clipped_range_nm == [500.0, 600.0]
    assert raw_clipping(np.zeros((2, 2, 2), np.uint16)).clipped_pixels == 0
    assert raw_clipping(np.zeros((2, 2, 2), np.float32)) is None


def test_line_runs_and_point_spectrum():
    assert line_runs([0, 1, 1, 0, 1]) == [[1, 3], [4, 5]]
    data = np.arange(5 * 4 * 2, dtype=np.uint16).reshape(5, 4, 2) * 100
    mean, std, pixels = point_spectrum(data, 0, 0, 1, 100)
    assert pixels == 4  # clipped at the corner
    assert mean.tolist() == pytest.approx([(0 + 2 + 8 + 10) / 4, (1 + 3 + 9 + 11) / 4])
    with pytest.raises(IndexError):
        point_spectrum(data, 4, 0, 1, None)


def test_ptfe_profile_reports_spread_across_and_along():
    wavelengths = [400.0, 500.0, 700.0, 900.0, 990.0]
    across = np.linspace(0.95, 1.03, 50)
    data = np.zeros((20, 50, 5), np.uint16)
    data[:10] = np.rint(across[None, :, None] * 10_000)
    data[:10, :, 0] = 15_000  # weak blue edge: outside the judged window
    profile = ptfe_profile(data, [[0, 10]], wavelengths, 10_000)
    assert profile["lines"] == 10
    assert profile["window_nm"] == [500.0, 900.0]
    assert profile["across"][0] == pytest.approx(0.954, abs=0.002)
    assert profile["across"][1] == pytest.approx(1.026, abs=0.002)
    assert profile["along"][0] == pytest.approx(profile["along"][1])
    assert profile["spectrum"][0] == pytest.approx(1.5)


# --- build records, review ------------------------------------------------


def test_build_and_quicklook_record_clipping_and_how_the_cube_was_made(built):
    assert built.info.raw_clipping.clipped_pixels == 1
    assert built.info.raw_clipping.pixels == LINES * SAMPLES
    cube = load_hsi_cube(Path(built.info.hsi_path))
    processing = cube.metadata["processing"]
    assert processing["source_path"] == built.params.source_path
    assert processing["dark"]["path"] == built.params.dark_current_path
    assert processing["white"] == {"source": "lines", "path": None, "runs": [[0, 33]], "lines": 33, "panel_reflectance": 0.99}
    assert processing["raw_clipping"]["clipped_pixels"] == 1
    quicklook = HSIBuilderAdapter().quicklook(built.params, built.root / "ql" / "scan.png")
    assert quicklook.raw_clipping.clipped_pixels == 1


def _review(built, **kwargs):
    path = Path(built.info.hsi_path)
    cube = load_hsi_cube(path)
    return build_review("scan", path, cube, hsi_to_info("scan", path, cube), **kwargs)


def test_review_has_one_section_per_part_with_its_check(built):
    review = _review(built)
    sections = {section.id: section for section in review.sections}
    assert list(sections) == ["cube", "scan", "sensor", "dark", "white", "spectral"]
    assert sections["cube"].state is None
    assert sections["scan"].state == "ok" and "5,0 %" in sections["scan"].value
    assert sections["sensor"].state == "warn"  # one glint in 7680 positions
    assert sections["sensor"].value.startswith("1 точка ")
    assert sections["dark"].state == "ok" and sections["dark"].value.startswith("те же настройки")
    assert sections["white"].state == "ok" and sections["white"].value == "0,99–0,99 по щели"
    assert sections["spectral"].state == "ok" and sections["spectral"].value == "400–1000 нм"
    assert review.ptfe_lines == [[0, 33]]
    assert review.ptfe_spectrum == pytest.approx([0.99] * len(review.hsi.wavelengths_nm), abs=0.01)
    assert (review.session_id, review.scan_id) == ("session_test", "scan_test")
    # Every value once: no fact label repeats across sections.
    labels = [fact.label for section in review.sections for fact in section.facts]
    assert len(labels) == len(set(labels))


def test_review_flags_a_dark_with_other_settings(built):
    sidecar = built.root / "dark_build_params.json"
    payload = json.loads(sidecar.read_text(encoding="utf-8"))
    payload["capture_settings"]["exposure_us"] = 100000.0
    sidecar.write_text(json.dumps(payload), encoding="utf-8")
    dark = {section.id: section for section in _review(built).sections}["dark"]
    assert dark.state == "bad"
    assert "экспозиция 100 мс вместо 190 мс" in dark.detail


def test_review_of_an_older_cube_uses_the_job_and_says_what_is_unknown(built):
    raw = SimpleNamespace(
        data=np.full((10, 4, 3), 500, np.uint16), wavelengths=[400.0, 700.0, 1000.0],
        metadata={"capture_settings": {"exposure_us": 15000.0}},
    )
    path = built.root / "old.dat"
    path.write_bytes(b"")
    job = {"job_id": "build_old", "params": {"dark_current_path": None}, "result": {}}
    review = build_review("old", path, raw, hsi_to_info("old", path, raw), job=job)
    sections = {section.id: section for section in review.sections}
    assert sections["sensor"].state == "unknown"
    assert sections["dark"].state == "bad"
    assert sections["white"].state == "warn"  # counts, not reflectance
    assert sections["scan"].state == "unknown"
    assert sections["spectral"].state == "unknown"
    assert review.build_job_id == "build_old" and review.ptfe_lines is None


# --- export ---------------------------------------------------------------


def test_export_streams_the_chosen_parts_and_converts_the_cube(built, tmp_path):
    path = Path(built.info.hsi_path)
    cube = load_hsi_cube(path)
    sources = export_sources("scan", path, cube, job=None, quicklook_job=None)
    plan = export_plan(sources)
    parts = {part.id: part for part in plan.parts}
    assert plan.native_format == "envi"
    assert parts["raw"].files == LINES + 2  # frames, build params, frame times
    assert parts["dark"].files == 6 + 1
    assert plan.cube_sizes["tiff"] >= cube.data.nbytes

    temp_root = tmp_path / "exports"
    body = b"".join(stream_zip(
        sources, {"cube", "raw", "dark", "images", "report"}, "both",
        load_cube=lambda: cube, render_rgb=lambda: b"png", report=lambda: {"checks": "ok"}, temp_root=temp_root,
    ))
    archive = zipfile.ZipFile(io.BytesIO(body))
    assert archive.testzip() is None
    names = set(archive.namelist())
    assert {"scan/README.txt", "scan/report.json", "scan/images/scan_natural.png",
            "scan/cube_envi/scan.dat", "scan/cube_envi/scan.hdr",
            "scan/cube_tiff/scan.tiff", "scan/cube_tiff/scan.hdr",
            "scan/raw/scan_frames/frame_00000.png", "scan/raw/scan_build_params.json", "scan/raw/scan_frame_times.json",
            "scan/dark/dark_build_params.json"} <= names
    tiff = tifffile.imread(io.BytesIO(archive.read("scan/cube_tiff/scan.tiff")))
    assert np.array_equal(np.moveaxis(tiff, 0, 2), cube.data)
    assert json.loads(archive.read("scan/report.json")) == {"checks": "ok"}
    assert "cube_tiff/" in archive.read("scan/README.txt").decode("utf-8")
    assert list(temp_root.iterdir()) == []  # the converted cube is removed


def test_api_review_spectrum_and_export(built):
    from services.web_api.routers import hsi

    jobs = built.root / "jobs"
    jobs.mkdir()
    (jobs / "build_test.json").write_text(json.dumps({
        "job_id": "build_test", "status": "completed", "kind": "cube", "updated_at": "2026-12-15T13:00:00+00:00",
        "params": built.params.model_dump(), "result": built.info.model_dump(),
    }), encoding="utf-8")
    app = FastAPI()
    app.state.hsi_service = HsiBuildService(hsi_dir=Path(built.info.hsi_path).parent, jobs_dir=jobs)
    app.include_router(hsi.router, prefix="/api/v1/hsi")
    client = TestClient(app)

    review = client.get("/api/v1/hsi/scan/review").json()
    assert review["build_job_id"] == "build_test"
    assert [section["id"] for section in review["sections"]][:2] == ["cube", "scan"]

    spectrum = client.get("/api/v1/hsi/scan/spectrum", params={"x": 25, "y": 60, "radius": 0}).json()
    assert spectrum["unit"] == "reflectance" and spectrum["pixels"] == 1
    assert len(spectrum["mean"]) == len(spectrum["wavelengths_nm"])
    assert spectrum["mean"][10] == pytest.approx(0.3, abs=0.01)  # inside the object
    assert client.get("/api/v1/hsi/scan/spectrum", params={"x": 999, "y": 0}).status_code == 400

    plan = client.get("/api/v1/hsi/scan/export").json()
    assert {part["id"]: part["available"] for part in plan["parts"]} == {
        "cube": True, "raw": True, "dark": True, "images": True, "report": True}

    assert client.get("/api/v1/hsi/scan/export.zip", params={"parts": ["video"]}).status_code == 400
    response = client.get("/api/v1/hsi/scan/export.zip", params={"parts": ["report", "images"]})
    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="scan.zip"'
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    report = json.loads(archive.read("scan/report.json"))
    assert report["review"]["hsi"]["hsi_id"] == "scan"
    assert report["build_job"]["job_id"] == "build_test"
    assert report["cube_metadata"]["processing"]["white"]["runs"] == [[0, 33]]
    assert {name.split("/")[1] for name in archive.namelist()} == {"README.txt", "report.json", "images"}


# --- M5 review fixes --------------------------------------------------------


def _api(built):
    from services.web_api.routers import hsi

    jobs = built.root / "jobs"
    jobs.mkdir(exist_ok=True)
    app = FastAPI()
    app.state.hsi_service = HsiBuildService(hsi_dir=Path(built.info.hsi_path).parent, jobs_dir=jobs)
    app.include_router(hsi.router, prefix="/api/v1/hsi")
    return TestClient(app)


def test_revision_follows_a_rewritten_header_and_tags_point_spectra(built):
    from services.hsi.viewer import cube_revision

    path = Path(built.info.hsi_path)
    header = path.with_suffix(".hdr")
    client = _api(built)
    before = client.get("/api/v1/hsi/scan/review").json()["hsi"]["revision"]
    spectrum = client.get("/api/v1/hsi/scan/spectrum", params={"x": 25, "y": 60, "radius": 0}).json()
    assert before and spectrum["revision"] == before == cube_revision(path)

    # Same name, new header (e.g. a rebuild that only rewrote metadata): new revision, and the
    # server's cube cache does not serve the old wavelengths.
    text = header.read_text(encoding="utf-8")
    header.write_text(text + "\n; rebuilt\n", encoding="utf-8")
    stamp = header.stat().st_mtime + 5
    os.utime(header, (stamp, stamp))
    after = client.get("/api/v1/hsi/scan/review").json()["hsi"]["revision"]
    assert after != before
    assert client.get("/api/v1/hsi/scan/spectrum", params={"x": 25, "y": 60}).json()["revision"] == after


def test_lost_frames_are_counted_once():
    from services.hsi.review import lost_frames

    # dropped_frames already is gaps + frames the writer lost (tis_camera/recording_diagnostics.py).
    assert lost_frames({"dropped_frames": 3, "frame_number_gaps": 2, "io_dropped_frames": 1}, {}) == 3
    assert lost_frames({"frame_number_gaps": 2, "io_dropped_frames": 1}, {}) == 3
    assert lost_frames({}, {"frame_number_gaps": 2}) == 2
    assert lost_frames({"dropped_frames": 0}, {}) == 0
    assert lost_frames({}, {}) is None


def test_scan_check_never_says_no_gaps_next_to_a_dropped_frames_flag(built):
    from services.hsi.review import _scan_section

    acquisition = {"motion_lines": 100, "velocity_cv": 0.02, "stage_mode": "automated", "qc_flags": ["FRAMES_DROPPED"]}
    section = _scan_section({}, acquisition)
    assert section.state == "bad"
    assert "без пропусков" not in section.value and "пропущены кадры" in section.value

    counted = _scan_section({"diagnostics": {"dropped_frames": 3, "frame_number_gaps": 2}}, {**acquisition, "qc_flags": []})
    assert "пропущено кадров: 3" in counted.value
    unmeasured = _scan_section({}, {**acquisition, "qc_flags": [], "velocity_cv": None})
    assert unmeasured.state == "ok" and unmeasured.value == "пропуски кадров не измерялись"


def test_export_of_a_cube_with_a_cyrillic_name(built):
    from services.web_api.routers.hsi import attachment_disposition

    header = attachment_disposition("сцена 1.zip")
    header.encode("latin-1")  # what Starlette does with header values
    assert header == "attachment; filename=\"_____ 1.zip\"; filename*=UTF-8''%D1%81%D1%86%D0%B5%D0%BD%D0%B0%201.zip"
    assert attachment_disposition('a"b.zip') == "attachment; filename=\"a_b.zip\"; filename*=UTF-8''a%22b.zip"

    folder = Path(built.info.hsi_path).parent
    for suffix in (".dat", ".hdr"):
        (folder / f"сцена{suffix}").write_bytes((folder / f"scan{suffix}").read_bytes())
    response = _api(built).get("/api/v1/hsi/сцена/export.zip", params={"parts": ["report"]})
    assert response.status_code == 200
    assert "filename*=UTF-8''%D1%81%D1%86%D0%B5%D0%BD%D0%B0.zip" in response.headers["content-disposition"]
    assert zipfile.ZipFile(io.BytesIO(response.content)).namelist() == ["сцена/README.txt", "сцена/report.json"]


def test_archive_groups_by_header_without_opening_cube(built):
    from services.web_api.routers.files import list_hsi_files

    directory = built.root / "hsi"
    settings = SimpleNamespace(recordings_dir=built.root, hsi_dir=directory)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(output_settings=settings)))
    (directory / "old.tiff").write_bytes(b"not a TIFF")
    damaged = directory / "old.hdr"
    damaged.write_text("corrupt", encoding="utf-8")
    entries = {entry["hsi_id"]: entry for entry in list_hsi_files(request)["files"]}
    assert entries["scan"]["session_id"] == "session_test"
    assert entries["scan"]["camera_start_timestamp"] == "2026-12-15T12:36:21+00:00"
    assert "session_id" not in entries["old"]
    # Session metadata is read from .hdr for TIFF too, after a header rewrite.
    damaged.write_text('ENVI\ncsbs metadata = {"acquisition":{"session_id":"session_2"}}\n', encoding="utf-8")
    entries = {entry["hsi_id"]: entry for entry in list_hsi_files(request)["files"]}
    assert entries["old"]["session_id"] == "session_2"
