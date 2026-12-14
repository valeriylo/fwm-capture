from pathlib import Path

import pytest

from services.hsi.service import HsiBuildService, _BuildJob
from shared.schemas.hsi import BuildParams


@pytest.mark.parametrize('source,output_format,explicit,expected', [
    ('scan_001.avi', 'tiff', None, 'scan_001.tiff'),
    ('test-02.mp4', 'tiff', None, 'test-02.tiff'),
    ('scan_001_frames', 'tiff', None, 'scan_001.tiff'),
    ('scan_001_frames', 'envi', None, 'scan_001.dat'),
    ('scan_001.avi', 'tiff', 'custom', 'custom.tiff'),
])
def test_build_output_name_uses_source(tmp_path, source, output_format, explicit, expected):
    jobs = tmp_path / 'jobs'
    jobs.mkdir()
    service = HsiBuildService(hsi_dir=tmp_path / 'hsi', jobs_dir=jobs, backend='mock')
    job = _BuildJob(job_id='build_test', params=BuildParams(
        source_path=str(tmp_path / source), output_format=output_format, output_name=explicit,
    ))
    service._run_build(job)
    assert job.status == 'completed', job.error
    assert Path(job.result.hsi_path).name == expected
    assert Path(job.result.hsi_path).is_file()
