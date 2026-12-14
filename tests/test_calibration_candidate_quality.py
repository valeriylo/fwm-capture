"""Regression from acquired spectra: peak agreement cannot override quality gates."""
import copy
import json
from pathlib import Path

from services.calibration.solver import solve_calibration


def test_peak_search_selects_a_usable_candidate_for_every_measured_reference():
    inputs = json.loads((Path(__file__).parent / 'fixtures/calibration_peak_conflict.json').read_text())
    before = copy.deepcopy(inputs)
    result = solve_calibration(inputs['measurements'], inputs['references'], 400, 950, 120,
                               model='auto', use_derivative=False, use_peaks=True,
                               search_region={'y_start': 570, 'y_end': 765})
    assert inputs == before
    assert result['use_peaks']
    assert result['roi_y_start'] >= 570 and result['roi_y_end'] <= 765
    assert result['estimated']  # Saturation and unmatched broad peaks stay visible.
    for fit in result['object_fits']:
        assert fit['correlation'] >= .55
        assert fit['rmse'] <= .4
    laser = next(fit for fit in result['object_fits'] if fit['object_id'] == 'red-laser')
    assert laser['correlation'] > .65
    peak = laser['peak_matches'][0]
    assert abs(peak['expected_row'] - 702.23) < 2
    assert abs(peak['residual_rows']) < 2
    assert any('насыщена' in warning for warning in result['warnings'])
    assert any('часть максимумов' in warning for warning in result['warnings'])
