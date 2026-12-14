"""Fit a monotonic detector-row/wavelength map from spectra, slopes and peaks."""
from __future__ import annotations

import copy
import math

import numpy as np

_MIN_CORRELATION = .55
_MAX_NORMALIZED_RMSE = .4


def _vector(value, name: str) -> np.ndarray:
    try:
        values = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name}: требуется числовой спектр") from exc
    if values.ndim != 1 or values.size < 3 or not np.isfinite(values).all():
        raise ValueError(f"{name}: спектр должен содержать конечные числовые значения")
    return values


def _number(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name}: требуется конечное число")
    return float(value)


def _curve(t, a=0.0, b=0.0):
    # Endpoint-preserving cubic: both curvature terms vanish at t=0 and t=1.
    return t + a * t * (1 - t) + b * t * (1 - t) * (2 * t - 1)


def _minimum_slope(a, b):
    a, b = np.broadcast_arrays(np.asarray(a, dtype=float), np.asarray(b, dtype=float))
    minimum = np.minimum(1 + a - b, 1 - a - b)
    vertex = .5 - np.divide(a, 6 * b, out=np.zeros_like(a), where=b != 0)
    slope = 1 + a * (1 - 2 * vertex) + b * (-6 * vertex ** 2 + 6 * vertex - 1)
    return np.minimum(minimum, np.where((b != 0) & (vertex > 0) & (vertex < 1), slope, np.inf))


def _inverse_curve(values, a=0.0, b=0.0):
    # Monotonicity is checked analytically before inversion. No extrapolation.
    values, a, b = np.broadcast_arrays(np.asarray(values, dtype=float), a, b)
    if not np.any(a) and not np.any(b):
        return np.clip(values, 0, 1)
    low, high = np.zeros_like(values), np.ones_like(values)
    for _ in range(40):
        middle = (low + high) / 2
        below = _curve(middle, a, b) < values
        low, high = np.where(below, middle, low), np.where(below, high, middle)
    return np.where(values <= 0, 0.0, np.where(values >= 1, 1.0, (low + high) / 2))


def _smooth_derivative(values):
    # Fixed one-pixel binomial smoothing affects only the derivative criterion.
    # Apply the identical filter to native-Y observations and predictions;
    # differentiating the prediction already includes d(lambda)/dY.
    padded = np.pad(values, [(0, 0)] * (values.ndim - 1) + [(2, 2)], mode="edge")
    smoothed = sum(weight * padded[..., i:i + values.shape[-1]]
                   for i, weight in enumerate((1, 4, 6, 4, 1))) / 16
    return np.gradient(smoothed, axis=-1)


def _derivative_mask(mask):
    interior = np.zeros_like(mask)
    # Exclude the acquisition-range boundary and its filter support. A candidate
    # must not gain a better slope score by including outside-order background.
    if mask.shape[-1] > 6:
        interior[..., 3:-3] = np.logical_and.reduce([
            mask[..., offset:mask.shape[-1] - 6 + offset] for offset in range(7)
        ])
    return interior


def _local_maxima(coordinates, values, *, noise=0.0):
    """Prominent two-sided maxima, including the midpoint of flat peaks."""
    radius = max(3, len(values) // 4)
    threshold = max(float(np.ptp(values)) * .08, noise * 6, 1e-12)
    peaks = []
    index = 1
    while index < len(values) - 1:
        if values[index] <= values[index - 1]:
            index += 1
            continue
        end = index
        while end + 1 < len(values) and values[end + 1] == values[index]:
            end += 1
        if end == len(values) - 1 or values[end] <= values[end + 1]:
            index = end + 1
            continue
        left = values[max(0, index - radius):index]
        right = values[end + 1:min(len(values), end + radius + 1)]
        # Stop at a higher summit: a ripple on one broad peak is not an
        # independent feature just because its distant baseline is low.
        higher_left = np.flatnonzero(left > values[index])
        higher_right = np.flatnonzero(right > values[index])
        if higher_left.size:
            left = left[higher_left[-1]:]
        if higher_right.size:
            right = right[:higher_right[0] + 1]
        prominence = values[index] - max(left.min(), right.min())
        if prominence >= threshold:
            position = float((coordinates[index] + coordinates[end]) / 2)
            if index == end:
                # Fit in local coordinates, also supporting uneven reference grids.
                x = coordinates[index - 1:index + 2] - coordinates[index]
                quadratic, linear, _ = np.polyfit(x, values[index - 1:index + 2] - values[index], 2)
                if quadratic < 0:
                    position += float(np.clip(-linear / (2 * quadratic), x[0] / 2, x[2] / 2))
            peaks.append((position, float(prominence)))
        index = end + 1
    # Bound candidate work and keep the spectral ordering for unique matches.
    return sorted(sorted(peaks, key=lambda peak: peak[1], reverse=True)[:12])


def _match_peaks(expected_rows, measured_rows, radius):
    """Ordered local correspondence; each detector maximum is used once."""
    order = np.argsort(expected_rows, axis=1)
    distances = np.abs(np.take_along_axis(expected_rows, order, axis=1)[..., None] - measured_rows)
    # Subpixel maxima of sampled or unresolved lines have a half-row uncertainty.
    pair_loss = (np.maximum(distances - .5, 0) / radius[:, None, None]) ** 2
    pair_loss = np.where(distances <= radius[:, None, None], pair_loss, np.inf)
    batches, references, measured = distances.shape
    cost = np.zeros((batches, references + 1, measured + 1))
    cost[:, :, 0] = np.arange(references + 1)
    moves = np.zeros_like(cost, dtype=np.int8)
    for i in range(1, references + 1):
        for j in range(1, measured + 1):
            alternatives = np.stack((cost[:, i - 1, j - 1] + pair_loss[:, i - 1, j - 1],
                                     cost[:, i - 1, j] + 1, cost[:, i, j - 1]), axis=1)
            moves[:, i, j] = alternatives.argmin(axis=1)
            cost[:, i, j] = alternatives.min(axis=1)
    indices = np.zeros((batches, references), dtype=int)
    matched = np.zeros_like(indices, dtype=bool)
    loss = np.ones_like(indices, dtype=float)
    i, j = np.full(batches, references), np.full(batches, measured)
    for _ in range(references + measured):
        active = np.flatnonzero((i > 0) & (j > 0))
        if not active.size:
            break
        move = moves[active, i[active], j[active]]
        paired = active[move == 0]
        original = order[paired, i[paired] - 1]
        indices[paired, original] = j[paired] - 1
        matched[paired, original] = True
        loss[paired, original] = pair_loss[paired, i[paired] - 1, j[paired] - 1]
        i[active[move != 2]] -= 1
        j[active[move != 1]] -= 1
    return indices, matched, loss


def _feature_count(prepared, reference_grid):
    positions = []
    for item in prepared:
        values = np.interp(reference_grid, item["wavelengths"], item["reference"])
        # A peak must have substantial prominence on BOTH sides. Small wiggles
        # and one laser line cannot justify additional mapping parameters.
        radius = max(3, len(values) // 4)
        for index in range(1, len(values) - 1):
            if values[index] > values[index - 1] and values[index] >= values[index + 1]:
                prominence = values[index] - max(values[max(0, index - radius):index].min(),
                                                  values[index + 1:min(len(values), index + radius + 1)].min())
                if prominence > item["reference_scale"] * .12:
                    positions.append(reference_grid[index])
    separated = []
    for position in sorted(positions):
        if not separated or position - separated[-1] >= np.ptp(reference_grid) * .035:
            separated.append(position)
    return len(separated)


def solve_calibration(measurements: list[dict], references: list[dict], minimum_nm: float,
                      maximum_nm: float, channels: int, direction: str = "auto", *,
                      model: str = "auto", use_derivative: bool = True,
                      search_region: dict | None = None, use_peaks: bool = True) -> dict:
    """Fit both spectral directions; normalize gain/offset separately per object.

    All available reference wavelengths constrain the fit, including features
    outside the requested output range. The selected Y region chooses the
    diffraction order. Explicit search bounds are hard limits; legacy callers
    retain their selected-order margin. Candidate evaluation is batched NumPy work.
    """
    minimum_nm = _number(minimum_nm, "Минимальная длина волны")
    maximum_nm = _number(maximum_nm, "Максимальная длина волны")
    if not 0 < minimum_nm < maximum_nm:
        raise ValueError("Минимальная длина волны должна быть меньше максимальной")
    if isinstance(channels, bool) or not isinstance(channels, int) or not 2 <= channels <= 2048:
        raise ValueError("Число каналов должно быть от 2 до 2048")
    if not isinstance(direction, str) or direction not in ("auto", "increasing", "decreasing"):
        raise ValueError("Направление спектра: auto, increasing или decreasing")
    if not isinstance(model, str) or model not in ("auto", "linear"):
        raise ValueError("Модель спектральной шкалы: auto или linear")
    if not isinstance(use_derivative, bool):
        raise ValueError("Учитывать первую производную: требуется логическое значение")
    if not isinstance(use_peaks, bool):
        raise ValueError("Учитывать локальные максимумы: требуется логическое значение")
    if not isinstance(measurements, list) or not measurements:
        raise ValueError("Нужно хотя бы одно измерение эталона")
    reference_by_id = {item["id"]: item for item in references}
    prepared = []
    width = height = None
    warnings = ["Спектральная чувствительность камеры и отличие освещения от эталона не компенсированы."]
    for index, sample in enumerate(measurements):
        object_id = sample.get("object_id")
        if object_id not in reference_by_id:
            raise ValueError(f"Эталон не найден: {object_id}")
        spectrum = _vector(sample.get("intensity"), "Измеренная интенсивность")
        sample_width, sample_height = sample.get("frame_width"), sample.get("frame_height")
        if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
               for value in (sample_width, sample_height)):
            raise ValueError("В измерении отсутствует размер кадра")
        if spectrum.size != sample_height:
            raise ValueError("Измеренный спектр должен содержать все строки кадра")
        if height is None:
            width, height = sample_width, sample_height
        elif (width, height) != (sample_width, sample_height):
            raise ValueError("Измерения должны иметь одинаковый размер кадра")
        region = sample.get("region") or {"y_start": 0, "y_end": height}
        start, end = region.get("y_start"), region.get("y_end")
        if any(isinstance(value, bool) or not isinstance(value, int) for value in (start, end)) or not 0 <= start < end <= height:
            raise ValueError("Область объекта должна находиться внутри кадра")
        reference = reference_by_id[object_id]
        wavelengths = _vector(reference.get("wavelengths_nm"), "Длины волн эталона")
        intensity = _vector(reference.get("intensity"), "Интенсивность эталона")
        if wavelengths.size != intensity.size or not np.all(np.diff(wavelengths) > 0) or np.ptp(intensity) <= 0:
            raise ValueError("Некорректный спектр эталона")
        saturation = _number(sample.get("saturated_fraction", 0), "Доля насыщения")
        if not 0 <= saturation <= 1:
            raise ValueError("Доля насыщения должна быть от 0 до 1")
        if saturation > 0.01:
            warnings.append(f"{object_id}: часть выбранного объекта насыщена; уменьшите экспозицию или усиление.")
        prepared.append({"sample": sample, "object_id": object_id,
                         "measurement_id": sample.get("measurement_id", f"measurement_{index}"),
                         "measured": spectrum, "wavelengths": wavelengths, "reference": intensity,
                         "region": (start, end)})

    reference_min = max(item["wavelengths"][0] for item in prepared)
    reference_max = min(item["wavelengths"][-1] for item in prepared)
    if reference_min >= reference_max or minimum_nm < reference_min or maximum_nm > reference_max:
        raise ValueError("Запрошенный диапазон должен находиться внутри общего диапазона эталонов")
    reference_grid = np.linspace(reference_min, reference_max, min(256, max(item["wavelengths"].size for item in prepared)))
    # A broad selected object defines the order. A narrow laser box only
    # locates its line; it must not shrink the whole reference spectrum to it.
    anchor = max(prepared, key=lambda item: item["region"][1] - item["region"][0])
    anchor_start, anchor_end = anchor["region"]
    anchor_span = anchor_end - anchor_start
    margin = max(32.0, anchor_span * 0.75)
    if anchor_span < 32:
        margin = max(margin, min(height * 0.16, 128.0))
    lower = max(0.0, anchor_start - margin)
    upper = min(float(height - 1), anchor_end - 1 + margin)
    if upper - lower < 16:
        raise ValueError("Для калибровки требуется спектральная область не меньше 16 строк")
    if search_region is not None:
        if not isinstance(search_region, dict):
            raise ValueError("Укажите диапазон поиска по Y")
        search_start, search_end = search_region.get("y_start"), search_region.get("y_end")
        if (any(type(value) is not int for value in (search_start, search_end))
                or not 0 <= search_start < search_end <= height or search_end - search_start < 17):
            raise ValueError("Диапазон поиска по Y должен содержать не меньше 17 строк внутри кадра")
        lower, upper = float(search_start), float(search_end - 1)
        # All objects describe the same spectral branch; Y is not object position.
        for item in prepared:
            if item["region"] != (search_start, search_end):
                raise ValueError("Диапазон поиска по Y изменился. Повторите измерения в одном диапазоне.")
    domain = slice(int(math.floor(lower)), int(math.ceil(upper)) + 1)
    native_rows = np.arange(domain.start, domain.stop, dtype=np.float64)
    counts = {item["object_id"]: sum(other["object_id"] == item["object_id"] for other in prepared)
              for item in prepared}
    for item in prepared:
        target = np.interp(reference_grid, item["wavelengths"], item["reference"])
        centered = target - target.mean()
        norm = np.linalg.norm(centered)
        if norm <= np.finfo(float).eps * max(1.0, np.abs(target).max()):
            raise ValueError("Эталон постоянен в общем диапазоне длин волн")
        item.update(reference_min=float(target.min()), reference_scale=float(np.ptp(target)),
                    peak_wavelength=float(reference_grid[np.argmax(target)]),
                    weight=1 / (len(counts) * counts[item["object_id"]]),
                    narrow=float(np.mean(target > target.min() + np.ptp(target) * 0.5)) < 0.12)
        selected = item["measured"][domain]
        noise = np.median(np.abs(np.diff(selected))) / 0.9539 if selected.size > 1 else 0
        if np.ptp(selected) <= max(1e-8, noise * 8):
            raise ValueError(f"{item['object_id']}: недостаточно выраженного сигнала; повторите измерение")
        reference_mask = (item["wavelengths"] >= reference_min) & (item["wavelengths"] <= reference_max)
        peaks = _local_maxima(item["wavelengths"][reference_mask], item["reference"][reference_mask])
        measured_peaks = _local_maxima(native_rows, selected, noise=noise)
        item["reference_peaks"] = np.array([peak[0] for peak in peaks])
        item["peak_prominences"] = np.array([peak[1] for peak in peaks])
        item["measured_peaks"] = np.array([peak[0] for peak in measured_peaks])
        if use_peaks and not peaks:
            warnings.append(f"{item['object_id']}: в эталоне нет выраженных локальных максимумов; использована форма спектра.")
        elif use_peaks and not measured_peaks:
            warnings.append(f"{item['object_id']}: в измерении не найдены надёжные локальные максимумы; использована форма спектра.")

    from .direction import infer_order_direction

    direction_check = infer_order_direction(prepared)
    applied_direction = direction
    direction_source = "spectrum_fit" if direction == "auto" else "manual"
    if direction == "auto" and direction_check:
        applied_direction = direction_check["direction"]
        direction_source = "diffraction_orders"
        warnings.append(
            f"Направление оценено по симметричным дифракционным полосам относительно общей узкой полосы "
            f"Y≈{direction_check['zero_order_row']:.1f}. Спектральная шкала остаётся предварительной; "
            "проверьте её по второй известной спектральной линии."
        )
    elif direction_check and direction != direction_check["direction"]:
        warnings.append("Выбранное направление расходится с геометрией обнаруженных полос. Проверьте направление по известным спектральным линиям.")

    derivative_weight = .15 if use_derivative else 0.0
    peak_weight = 2.0 if use_peaks else 0.0
    for item in prepared:
        item["native_derivative"] = _smooth_derivative(item["measured"][domain])

    def scores(points: np.ndarray, include_derivative=use_derivative) -> np.ndarray:
        result = np.full(len(points), np.inf)
        valid = ((points[:, :2].min(axis=1) >= lower) & (points[:, :2].max(axis=1) <= upper)
                 & (np.abs(points[:, 1] - points[:, 0]) >= 16))
        curvature = points[:, 2:] if points.shape[1] == 4 else np.zeros((len(points), 2))
        valid &= (_minimum_slope(curvature[:, 0], curvature[:, 1]) >= .2)
        valid &= np.abs(curvature).sum(axis=1) <= .75
        if applied_direction == "increasing":
            valid &= points[:, 1] > points[:, 0]
        elif applied_direction == "decreasing":
            valid &= points[:, 1] < points[:, 0]
        for first in range(0, len(points), 512):
            last = min(first + 512, len(points))
            starts = points[first:last, :1]
            spans = points[first:last, 1:2] - starts
            t = np.divide(native_rows[None, :] - starts, spans,
                          out=np.zeros((last - first, len(native_rows))), where=spans != 0)
            a, b = curvature[first:last, :1], curvature[first:last, 1:]
            wavelengths = reference_min + _curve(t, a, b) * (reference_max - reference_min)
            mask = (t >= 0) & (t <= 1)
            derivative_mask = _derivative_mask(mask) if include_derivative else None
            count = mask.sum(axis=1)
            safe_count = np.maximum(count, 1)
            loss = np.zeros(last - first)
            accepted = valid[first:last] & (count >= 16)
            for item in prepared:
                # Compare native detector values to the reference evaluated at
                # lambda(Y). Interpolating the camera data first broadens narrow
                # laser peaks a second time and biases the fitted slope.
                target = np.interp(wavelengths.ravel(), item["wavelengths"], item["reference"]).reshape(wavelengths.shape)
                observed = item["measured"][domain]
                target_mean = (target * mask).sum(axis=1) / safe_count
                observed_mean = (observed[None, :] * mask).sum(axis=1) / safe_count
                target_centered = (target - target_mean[:, None]) * mask
                observed_centered = (observed[None, :] - observed_mean[:, None]) * mask
                target_energy = np.einsum("ij,ij->i", target_centered, target_centered)
                observed_energy = np.einsum("ij,ij->i", observed_centered, observed_centered)
                covariance = np.einsum("ij,ij->i", target_centered, observed_centered)
                correlation = np.divide(covariance, np.sqrt(target_energy * observed_energy),
                                        out=np.zeros_like(covariance), where=(target_energy > 1e-12) & (observed_energy > 1e-12))
                # Peak agreement must not rank a candidate that the final
                # spectrum-quality check would reject for any reference.
                accepted &= correlation >= _MIN_CORRELATION
                if item["narrow"]:
                    peak_fraction = (item["peak_wavelength"] - reference_min) / (reference_max - reference_min)
                    peak_rows = starts[:, 0] + _inverse_curve(peak_fraction, a[:, 0], b[:, 0]) * spans[:, 0]
                    region_start, region_end = item["region"]
                    tolerance = max(2.0, (region_end - region_start) * 0.1)
                    accepted &= (peak_rows >= region_start - tolerance) & (peak_rows < region_end + tolerance)
                # The same fixed reference range normalizes candidates and
                # output charts; gain/offset remove amplitude and background.
                squared_rmse = np.divide(target_energy * np.maximum(1 - correlation ** 2, 0),
                                         safe_count * item["reference_scale"] ** 2 * correlation ** 2,
                                         out=np.full_like(correlation, np.inf), where=correlation > 0)
                accepted &= squared_rmse <= _MAX_NORMALIZED_RMSE ** 2
                if include_derivative:
                    gain = np.divide(covariance, target_energy, out=np.ones_like(covariance), where=target_energy > 1e-12)
                    target_derivative = _smooth_derivative(target)
                    difference = item["native_derivative"][None, :] / np.maximum(gain[:, None], 1e-30) - target_derivative
                    energy = np.sum(target_derivative ** 2 * derivative_mask, axis=1)
                    derivative_error = np.sum(difference ** 2 * derivative_mask, axis=1)
                    relative_error = np.divide(derivative_error, energy, out=np.zeros_like(energy),
                                               where=energy > 1e-12 * item["reference_scale"] ** 2)
                    squared_rmse += derivative_weight * relative_error
                if use_peaks and item["reference_peaks"].size and item["measured_peaks"].size:
                    fractions = (item["reference_peaks"] - reference_min) / (reference_max - reference_min)
                    expected_rows = starts + _inverse_curve(fractions[None, :], a, b) * spans
                    radius = np.maximum(2.0, np.abs(spans[:, 0]) * .08)
                    _, _, peak_loss = _match_peaks(expected_rows, item["measured_peaks"], radius)
                    prominence = item["peak_prominences"] / item["peak_prominences"].sum()
                    squared_rmse += peak_weight * (peak_loss @ prominence)
                loss += item["weight"] * squared_rmse
            result[first:last] = np.where(accepted, loss, np.inf)
        return result

    endpoints = np.linspace(lower, upper, 57)
    row0, row1 = np.meshgrid(endpoints, endpoints, indexing="ij")
    coarse = np.column_stack((row0.ravel(), row1.ravel()))
    coarse_scores = scores(coarse)
    if not np.isfinite(coarse_scores).any():
        raise ValueError("Эталон и измеренный спектр не совпадают в выбранном порядке")
    def fit_linear(include_derivative, seed_points=None):
        values = scores(coarse, include_derivative)
        order = np.argsort(values)[:16]
        best_points = coarse[order[np.isfinite(values[order])]]
        if seed_points is not None:
            best_points = np.concatenate([best_points, seed_points])
        step = (upper - lower) / 56
        for _ in range(5):
            delta0, delta1 = np.meshgrid(np.linspace(-step, step, 9), np.linspace(-step, step, 9), indexing="ij")
            offsets = np.column_stack((delta0.ravel(), delta1.ravel()))
            candidates = np.unique(np.concatenate((best_points, (best_points[:, None, :] + offsets).reshape(-1, 2))), axis=0)
            candidate_scores = scores(candidates, include_derivative)
            order = np.argsort(candidate_scores)[:16]
            valid_order = order[np.isfinite(candidate_scores[order])]
            best_points, best_scores = candidates[valid_order], candidate_scores[valid_order]
            step /= 4
        return best_points, best_scores

    # A line narrower than detector spacing can create several derivative-loss
    # basins. Seed from intensity-only fitting as well, then rank by the full
    # requested criterion; this does not remove the derivative from the fit.
    intensity_seeds = fit_linear(False)[0][:4] if use_derivative else None
    best_points, best_scores = fit_linear(use_derivative, intensity_seeds)
    linear_points, linear_scores = best_points.copy(), best_scores.copy()
    chosen = np.r_[best_points[0], 0.0, 0.0]
    chosen_score, degree = float(best_scores[0]), 1
    feature_count = _feature_count(prepared, reference_grid)
    model_candidates = [{"degree": 1, "objective": chosen_score}]

    def fit_curved(order, seeds):
        row_step = max(2.0, abs(chosen[1] - chosen[0]) * .08)
        shapes = np.array([(a, b) for a in np.linspace(-.6, .6, 9)
                           for b in (np.linspace(-.3, .3, 5) if order == 3 else [0.0])])
        offsets = np.array([(x, y, a, b) for x in (-row_step, 0, row_step)
                            for y in (-row_step, 0, row_step) for a, b in shapes])
        initial = np.unique(np.concatenate([seeds, (seeds[:, None, :] + offsets).reshape(-1, 4)]), axis=0)
        if order == 2:
            initial[:, 3] = 0
        values = scores(initial)
        finite = np.flatnonzero(np.isfinite(values))
        if not len(finite):
            return chosen[None, :], np.array([chosen_score])
        order_indices = finite[np.argsort(values[finite])[:8]]
        candidates, candidate_scores = initial[order_indices], values[order_indices]
        steps = np.array([row_step, row_step, .15, .15 if order == 3 else 0])
        moves = np.array([(x, y, a, b) for x in (-1, 0, 1) for y in (-1, 0, 1)
                          for a in (-1, 0, 1) for b in ((-1, 0, 1) if order == 3 else [0])])
        for _ in range(7):
            for _ in range(2):
                trials = np.unique(np.concatenate([candidates,
                    (candidates[:, None, :] + moves[None, :, :] * steps).reshape(-1, 4)]), axis=0)
                trial_scores = scores(trials)
                indices = np.argsort(trial_scores)[:8]
                candidates, candidate_scores = trials[indices], trial_scores[indices]
            steps /= 3
        # Grid refinement finds the basin, but endpoint and curvature changes
        # are strongly coupled. A small simplex then follows those directions
        # to convergence instead of stopping at the grid's coordinate steps.
        dimensions = 3 if order == 2 else 4
        scale = np.array([abs(chosen[1] - chosen[0])] * 2 + [1., 1.])
        refined = []
        for seed in candidates[:2]:
            simplex = np.tile(seed, (dimensions + 1, 1))
            simplex[1:, :dimensions] += np.eye(dimensions) * scale[:dimensions] * .01
            losses = scores(simplex)
            for _ in range(350):
                indices = np.argsort(losses)
                simplex, losses = simplex[indices], losses[indices]
                if np.max(np.abs((simplex[1:] - simplex[0]) / scale)) < 1e-6:
                    break
                center = simplex[:-1].mean(axis=0)
                reflected = center + (center - simplex[-1])
                reflected_loss = float(scores(reflected[None, :])[0])
                if reflected_loss < losses[0]:
                    expanded = center + 2 * (reflected - center)
                    expanded_loss = float(scores(expanded[None, :])[0])
                    replacement, replacement_loss = (expanded, expanded_loss) if expanded_loss < reflected_loss else (reflected, reflected_loss)
                elif reflected_loss < losses[-2]:
                    replacement, replacement_loss = reflected, reflected_loss
                else:
                    outside = reflected_loss < losses[-1]
                    contracted = center + .5 * ((reflected if outside else simplex[-1]) - center)
                    contracted_loss = float(scores(contracted[None, :])[0])
                    if contracted_loss < (reflected_loss if outside else losses[-1]):
                        replacement, replacement_loss = contracted, contracted_loss
                    else:
                        simplex[1:] = simplex[0] + .5 * (simplex[1:] - simplex[0])
                        losses[1:] = scores(simplex[1:])
                        continue
                simplex[-1], losses[-1] = replacement, replacement_loss
            best_index = int(np.argmin(losses))
            refined.append(simplex[best_index])
        candidates = np.unique(np.concatenate([candidates, refined]), axis=0)
        candidate_scores = scores(candidates)
        indices = np.argsort(candidate_scores)[:8]
        return candidates[indices], candidate_scores[indices]

    curved_seeds = np.column_stack([linear_points[:4], np.zeros((min(4, len(linear_points)), 2))])
    if model == "auto" and feature_count >= 2 and any(not item["narrow"] for item in prepared):
        for candidate_degree in (2, 3):
            if candidate_degree == 3 and feature_count < 3:
                break
            candidate_points, candidate_scores = fit_curved(candidate_degree, curved_seeds)
            best = candidate_points[0]
            value = float(candidate_scores[0])
            model_candidates.append({"degree": candidate_degree, "objective": value})
            extra = candidate_degree - degree
            improvement = max(5e-5 * extra, chosen_score * .03 * extra)
            departure = abs(best[1] - best[0]) * np.max(np.abs(_curve(np.linspace(0, 1, 65), *best[2:]) - np.linspace(0, 1, 65)))
            if value < chosen_score - improvement and departure >= .5:
                chosen, chosen_score, degree = best, value, candidate_degree
            curved_seeds = np.unique(np.concatenate([candidate_points[:4], curved_seeds[:2]]), axis=0)
    elif model == "auto":
        warnings.append("Для оценки неравномерности нужны несколько различимых спектральных особенностей; использована линейная шкала.")
    row_at_min, row_at_max, a, b = chosen
    requested = np.linspace(minimum_nm, maximum_nm, channels)
    fraction = (requested - reference_min) / (reference_max - reference_min)
    rows = row_at_min + _inverse_curve(fraction, a, b) * (row_at_max - row_at_min)
    if not np.all(np.diff(requested) > 0) or not (np.all(np.diff(rows) > 0) or np.all(np.diff(rows) < 0)):
        raise ValueError("Диапазон слишком мал для указанного числа каналов")
    if rows.min() < 0 or rows.max() > height - 1:
        raise ValueError("Запрошенные длины волн выходят за границы кадра")

    object_fits = []
    quality = 0.0
    t = (native_rows - row_at_min) / (row_at_max - row_at_min)
    native_wavelengths = reference_min + _curve(t, a, b) * (reference_max - reference_min)
    fitted = (t >= 0) & (t <= 1)
    derivative_mask = _derivative_mask(fitted)
    wavelength_slope = (reference_max - reference_min) / (row_at_max - row_at_min) * (
        1 + a * (1 - 2 * t) + b * (-6 * t ** 2 + 6 * t - 1))
    derivative_quality = 0.0
    derivative_available = False
    peak_quality, peak_available, matched_peak_count, unmatched_peak_count = 0.0, False, 0, 0
    chart_order = np.argsort(native_wavelengths[fitted])
    chart_wavelengths = native_wavelengths[fitted][chart_order]
    for item in prepared:
        observed = item["measured"][domain][fitted][chart_order]
        target = np.interp(chart_wavelengths, item["wavelengths"], item["reference"])
        target_centered = target - target.mean()
        target_energy = float(np.dot(target_centered, target_centered))
        centered = observed - observed.mean()
        covariance = float(np.dot(centered, target_centered))
        gain = covariance / target_energy
        offset = float(observed.mean() - gain * target.mean())
        correlation = covariance / (np.linalg.norm(centered) * math.sqrt(target_energy))
        if gain <= 0 or correlation < _MIN_CORRELATION:
            raise ValueError(f"{item['object_id']}: слишком слабое совпадение спектров; проверьте выбранную область")
        scale = item["reference_scale"]
        reference_normalized = (target - item["reference_min"]) / scale
        measured_normalized = ((observed - offset) / gain - item["reference_min"]) / scale
        rmse = float(np.sqrt(np.mean((reference_normalized - measured_normalized) ** 2)))
        if rmse > _MAX_NORMALIZED_RMSE:
            raise ValueError(f"{item['object_id']}: ошибка сопоставления слишком велика; повторите измерение")
        if rmse > 0.12:
            warnings.append(f"{item['object_id']}: заметное расхождение формы спектра; проверьте освещение и область объекта.")
        quality += item["weight"] * rmse ** 2
        derivative_rmse = None
        reference_derivative, measured_derivative = [], []
        if use_derivative:
            native_target = np.interp(native_wavelengths, item["wavelengths"], item["reference"])
            target_gradient = _smooth_derivative(native_target) / scale
            observed_gradient = item["native_derivative"] / (gain * scale)
            energy = float(np.sum(target_gradient[derivative_mask] ** 2))
            if energy > 1e-12:
                derivative_rmse = math.sqrt(float(np.sum((observed_gradient[derivative_mask] - target_gradient[derivative_mask]) ** 2)) / energy)
                derivative_quality += item["weight"] * derivative_rmse ** 2
                derivative_available = True
            reference_derivative = (target_gradient[fitted] / wavelength_slope[fitted])[chart_order].tolist()
            measured_derivative = (observed_gradient[fitted] / wavelength_slope[fitted])[chart_order].tolist()
        peak_matches = []
        if use_peaks and item["reference_peaks"].size:
            fractions = (item["reference_peaks"] - reference_min) / (reference_max - reference_min)
            predicted = row_at_min + _inverse_curve(fractions, a, b) * (row_at_max - row_at_min)
            radius = np.array([max(2.0, abs(row_at_max - row_at_min) * .08)])
            indices = np.zeros((1, len(predicted)), dtype=int)
            matched = np.zeros_like(indices, dtype=bool)
            if item["measured_peaks"].size:
                indices, matched, peak_loss = _match_peaks(predicted[None, :], item["measured_peaks"], radius)
                prominence = item["peak_prominences"] / item["peak_prominences"].sum()
                peak_quality += item["weight"] * float(peak_loss[0] @ prominence)
                peak_available = True
            for index, wavelength in enumerate(item["reference_peaks"]):
                measured_row = float(item["measured_peaks"][indices[0, index]]) if matched[0, index] else None
                matched_peak_count += int(matched[0, index])
                unmatched_peak_count += int(not matched[0, index])
                peak_matches.append({"wavelength_nm": float(wavelength), "expected_row": float(predicted[index]),
                                     "measured_row": measured_row,
                                     "residual_rows": measured_row - float(predicted[index]) if measured_row is not None else None})
            if not matched.all():
                warnings.append(f"{item['object_id']}: часть максимумов эталона не найдена рядом с ожидаемыми строками.")
        object_fits.append({"object_id": item["object_id"], "measurement_id": item["measurement_id"],
                            "rmse": rmse, "correlation": float(correlation), "gain": float(gain), "offset": offset,
                            "wavelengths_nm": chart_wavelengths.tolist(), "reference_normalized": reference_normalized.tolist(),
                            "measured_normalized": measured_normalized.tolist(),
                            "reference_derivative": reference_derivative, "measured_derivative": measured_derivative,
                            "derivative_rmse": derivative_rmse, "peak_matches": peak_matches})
    estimated = (len(counts) == 1 or direction_check is not None or unmatched_peak_count > 0
                 or any(item["sample"].get("saturated_fraction", 0) > 0.01 for item in prepared))
    if degree > 1 and feature_count < 3:
        estimated = True
        warnings.append("Неравномерность оценена по двум спектральным особенностям. Более сложная форма шкалы не проверена; добавьте независимые особенности или спектральные линии.")
    if len(counts) == 1 and all(item["narrow"] for item in prepared):
        warnings.append("Один узкий лазерный пик не определяет наклон спектральной шкалы однозначно. Результат оценочный; добавьте широкополосный эталон.")
    elif len(counts) == 1:
        warnings.append("Результат по одному объекту предварительный. Добавьте лазер или другой независимый эталон для проверки спектральной шкалы.")
    near = coarse[coarse_scores <= linear_scores[0] + max(0.003, linear_scores[0] * 0.1)]
    if len(near) and np.any(np.max(np.abs(near - chosen[:2]), axis=1) > abs(row_at_max - row_at_min) * 0.2):
        warnings.append("Существуют близкие по качеству спектральные шкалы. Добавьте второй эталон для проверки неоднозначности.")
    if channels > math.ceil(abs(rows[-1] - rows[0])) + 1:
        warnings.append("Число каналов превышает число измеренных строк: часть спектральных каналов интерполирована.")
    geometry = copy.deepcopy(prepared[0]["sample"].get("settings", {}))
    return {"roi_y_start": int(math.floor(rows.min())), "roi_y_end": int(math.ceil(rows.max())) + 1,
            "wavelengths_nm": requested.tolist(), "spectral_sampling_rows": rows.tolist(),
            "frame_width": width, "frame_height": height, "geometry": geometry,
            "method": "affine_normalized" if degree == 1 else "monotonic_polynomial_normalized",
            "model": "linear" if degree == 1 else "nonlinear", "requested_model": model,
            "use_derivative": use_derivative,
            "use_peaks": use_peaks, "peak_weight": peak_weight,
            "peak_rmse": math.sqrt(peak_quality) if peak_available else None,
            "matched_peak_count": matched_peak_count, "search_region": copy.deepcopy(search_region),
            "derivative_rmse": math.sqrt(derivative_quality) if derivative_available else None,
            "fit_objective": chosen_score, "derivative_weight": derivative_weight,
            "model_candidates": model_candidates, "spectral_features": feature_count,
            "normalized_rmse": math.sqrt(quality),
            "object_fits": object_fits, "warnings": list(dict.fromkeys(warnings)), "estimated": estimated,
            "direction": "increasing" if row_at_max > row_at_min else "decreasing",
            "direction_source": direction_source, "direction_check": direction_check,
            "mapping": {"row_at_reference_min": float(row_at_min), "row_at_reference_max": float(row_at_max),
                        "reference_min_nm": float(reference_min), "reference_max_nm": float(reference_max),
                        "curvature": [float(a), float(b)], "degree": degree,
                        "polynomial_coefficients": [0.0, float(1 + a - b), float(-a + 3 * b), float(-2 * b)],
                        "minimum_normalized_slope": float(_minimum_slope(a, b))}}
