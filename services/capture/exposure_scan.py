"""Exclusive three-pass Zyfon metering; never creates production recordings."""
from __future__ import annotations

import copy
from contextlib import contextmanager
import json
import math
from pathlib import Path
import threading
import time
import uuid

from services.dark_current.acquisition import DarkCurrentBusyError, _Features
from shared.schemas.exposure_scan import MAX_EXPOSURE_SCAN_US, ExposureScanRequest
from tis_camera.binning import SensorBinning
from tis_camera.modes import parse_mode
from tis_camera.roi import SensorRoi

from .exposure_meter import ExposureMeter, has_clipping, recommend, select_safe_pass, verified


class CameraOperationPendingError(RuntimeError):
    """A regular camera request still owns its short-lived reservation."""


class ExposureScanController:
    def __init__(self, manager, preview, recording, dark_current, head, reports_dir: Path):
        self.manager, self.preview, self.recording = manager, preview, recording
        self.dark_current, self.head, self.reports_dir = dark_current, head, reports_dir
        self.lock = threading.RLock()
        self.operations = 0
        self.job = None
        self.thread = None
        self.cancel_event = threading.Event()
        self.meter = None
        self.pass_dark_mean = self.pass_dark_status = self.pass_dark_revision = None

    @contextmanager
    def camera_operation(self):
        with self.lock:
            if self.job and self.job['status'] in {'running', 'cancelling'}:
                raise DarkCurrentBusyError("Камера занята быстрым сканированием")
            self.operations += 1
        try:
            yield
        finally:
            with self.lock:
                self.operations -= 1

    def status(self):
        with self.lock:
            return copy.deepcopy(self.job)

    def active(self):
        state = self.status()
        return state if state and state['status'] in {'running', 'cancelling'} else None

    def _update(self, **values):
        with self.lock:
            self.job.update(values)

    def start(self, request):
        request = ExposureScanRequest.model_validate(request)
        with self.lock:
            if self.active() or self.recording.is_recording():
                raise RuntimeError("Камера занята другой операцией")
            if self.operations:
                raise CameraOperationPendingError("Камера занята другой операцией")
            if not self.manager.is_connected or self.head is None:
                raise RuntimeError("Подключите камеру и Zyfon")
            # Held for the whole job, including restoration: dark-current start
            # checks the same reservation count before touching the camera.
            guard = self.dark_current.camera_operation()
            guard.__enter__()
            owner = 'exposure_' + uuid.uuid4().hex
            self.cancel_event = threading.Event()
            try:
                properties = {p.id: p for p in self.manager.get_properties()}
                for name, value in (('ExposureTime', request.exposure_us), ('Gain', request.gain_db)):
                    prop = properties.get(name)
                    if prop is None or not prop.writable or prop.min is None or prop.max is None:
                        raise RuntimeError("Камера не сообщает пределы Exposure/Gain")
                    if not prop.min <= value <= prop.max:
                        raise ValueError(f'{name}: значение вне диапазона камеры {prop.min:g}…{prop.max:g}')
                if min(request.max_exposure_us or MAX_EXPOSURE_SCAN_US, MAX_EXPOSURE_SCAN_US) < properties['ExposureTime'].min:
                    raise ValueError("Предел экспозиции ниже минимальной выдержки камеры")
                if max(properties['Gain'].min, request.gain_min_db) > min(properties['Gain'].max, request.gain_max_db):
                    raise ValueError("Предпочитаемый диапазон Gain не пересекается с пределами камеры")
                dark_ranges = None
                if request.dark_current_profile:
                    # These requested dimensions only bound the search. Each map
                    # is looked up again using confirmed native-frame readback.
                    mode, bh, bv = parse_mode(request.mode), request.binning.horizontal, request.binning.vertical
                    roi = request.roi
                    width, height = (roi.width if roi else mode.width)//bh, (roi.height if roi else mode.height)//bv
                    capture = dict(camera_serial=self.manager.get_status().serial, mode=request.mode,
                                   pixel_format=request.pixel_format, frame_width=width, frame_height=height,
                                   binning=request.binning.model_dump(), exposure_us=request.exposure_us,
                                   gain_db=request.gain_db, roi=None if roi is None else dict(
                                       offset_x=roi.x//bh, offset_y=roi.y//bv, width=width, height=height))
                    try:
                        dark_ranges = self.dark_current.store.parameter_ranges(request.dark_current_profile, capture)
                    except (ValueError, OSError, RuntimeError, KeyError) as exc:
                        raise ValueError(f"Темновой профиль не применён: {exc}") from exc
                    e_low, e_high = dark_ranges['exposure_us']
                    g_low, g_high = dark_ranges['gain_db']
                    if max(e_low, properties['ExposureTime'].min) > min(e_high, properties['ExposureTime'].max,
                            request.max_exposure_us or MAX_EXPOSURE_SCAN_US, MAX_EXPOSURE_SCAN_US):
                        raise ValueError("Диапазон Exposure темнового профиля не пересекается с пределами автоподбора")
                    if max(g_low, properties['Gain'].min, request.gain_min_db) > min(g_high, properties['Gain'].max, request.gain_max_db):
                        raise ValueError("Диапазон Gain темнового профиля не пересекается с предпочитаемым диапазоном")
                self.head.reserve_scan(owner, self.cancel_event, 'right', request.scan.angle_deg,
                                       center_h=request.scan.center_h)
                left = request.scan.center_h-request.scan.angle_deg/2
                right = left+request.scan.angle_deg
                job = dict(job_id=owner, status='running', phase='positioning', pass_index=0,
                           direction='right', speed=6, progress_deg=0, passes=[], error=None,
                           request=request.model_dump(), original=None, recommended=None, recommended_pass_index=None,
                           brightness_method='dark_corrected_roi_absolute_max' if dark_ranges else 'roi_absolute_max',
                           dark_current_ranges=dark_ranges, fallback_used=False, verified=False,
                           left_h=left, right_h=right, camera_serial=self.manager.get_status().serial,
                           report_path=None, restored=False,
                           head_actions=[], target_fraction=.85,
                           warnings=['Проверка яркости на H6 не подтверждает отсутствие смаза на рабочей скорости.'])
                self.job = job
                self.thread = threading.Thread(target=self._run, args=(request, guard), name='exposure-scan', daemon=False)
                self.thread.start()
            except BaseException:
                self.head.release_scan(owner)
                guard.__exit__(None, None, None)
                if self.job and self.job['job_id'] == owner:
                    self.job = None
                raise
            return self.status()

    def cancel(self):
        with self.lock:
            if self.active():
                self.job.update(status='cancelling')
                self.cancel_event.set()
                self.head.stop(owner=self.job['job_id'])
            return self.status()

    def finish(self):
        self.cancel()
        if self.thread is not None:
            self.thread.join()

    def _check(self, *, frames=False):
        if self.cancel_event.is_set():
            raise InterruptedError("Быстрое сканирование отменено")
        state = self.head.status()
        if not state['connected'] or state['fault']:
            raise RuntimeError(state.get('error') or "Связь с Zyfon потеряна")
        if frames:
            # Native delivery wakes waiters before the ROI observer completes.
            # In corrected scans, positioning can also outlast the timestamp
            # saved during preparation. Check actual delivery, not metering age.
            sample = self.preview.get_latest_raw_sample()
            if not self.preview.is_active or sample is None or time.monotonic()-sample.timestamp > self.frame_timeout_s:
                raise RuntimeError("Камера перестала выдавать новые кадры")
            if self.meter.error:
                raise RuntimeError(self.meter.error)
        return state

    def _ready(self):
        deadline = time.monotonic()+5
        while not self._check()['control_ready']:
            if time.monotonic() > deadline:
                raise RuntimeError("Дождитесь свежей телеметрии Zyfon")
            self.cancel_event.wait(.02)

    def _action(self, kind, value, *, frames=False):
        self._ready()
        self._check(frames=frames)
        self.head.submit(kind, value, owner=self.job['job_id'])
        deadline = time.monotonic()+(1807 if kind.startswith('scan_') else 8)
        while True:
            state = self._check(frames=frames)
            if frames and state.get('scan'):
                self._update(progress_deg=max(0, state['scan']['progress_deg']))
                if state['phase'] == 'retrying_start':
                    self._update(phase='retrying_start')
                elif state['phase'] == 'moving':
                    self._update(phase='measuring')
            if not state['operation']:
                last = state.get('last_operation')
                if kind.startswith('scan_') and last and last['kind'] == kind:
                    self._update(head_actions=self.job['head_actions']+[copy.deepcopy(dict(last, error=state.get('error')))])
                if state.get('error') or not last or last['kind'] != kind:
                    raise RuntimeError(state.get('error') or "Команда головки не завершена")
                result = last['result']
                if result.get('startup_retries') == '1':
                    warning = 'Стартовая команда Zyfon была повторена после подтверждённой остановки: головка не начинала движение.'
                    if warning not in self.job['warnings']:
                        self._update(warnings=self.job['warnings']+[warning])
                if kind.startswith('scan_') and (result.get('reached') != '1' or result.get('stop_confirmed') != '1'):
                    raise RuntimeError("Проход или остановка Zyfon не подтверждены")
                if kind == 'speed_h' and (result.get('confirmed') != '1' or state['h_speed'] != value):
                    raise RuntimeError("Скорость H6 не подтверждена")
                return result
            if time.monotonic() >= deadline:
                raise RuntimeError("Истекло время ожидания Zyfon")
            self.cancel_event.wait(.02)

    def _stop(self):
        self._update(phase='stopping')
        self.head.stop(owner=self.job['job_id'])
        deadline = time.monotonic()+3
        while time.monotonic() < deadline:
            state = self.head.status()
            if not state['operation'] and not state['may_be_moving']:
                return not state['fault']
            time.sleep(.02)
        return False

    def _observe(self, sample):
        # Runs inline with native delivery. No frame history and no JPEG sampling.
        meter = self.meter
        if meter is None:
            return
        try:
            state = self.head.status()
            if not state['fresh'] or state['h'] is None or abs(state['v']-self.origin_v) > .2:
                raise RuntimeError("Нет свежего положения Zyfon или изменился наклон")
            if self.pass_dark_status is not None and self.dark_current.store.revision != self.pass_dark_revision:
                raise RuntimeError("Темновой профиль изменился во время сканирования; повторите подбор")
            meter.add(sample, state['h'])
        except Exception as exc:
            meter.error = str(exc)

    def _prepare(self, request, values):
        self._update(phase='settling')
        self.preview.stop()
        self.preview.start(mode=request.mode, pixel_format=request.pixel_format,
                           max_fps=60, roi=SensorRoi.from_xywh(**request.roi.model_dump()) if request.roi else None,
                           binning=SensorBinning(**request.binning.model_dump()),
                           exposure_us=values['exposure_us'], gain_db=values['gain_db'], encode_jpeg=False)
        sample = None
        for _ in range(3):
            sample = self.preview.wait_native_frame(sample.frame_number if sample else -1, self.cancel_event,
                                                   timeout=max(5, values['exposure_us']/1e6*3))
        actual = sample.settings
        if any(value is None or not math.isfinite(value) for value in (actual.exposure_us, actual.gain_db)):
            raise RuntimeError("Камера не подтвердила Exposure/Gain")
        if actual.exposure_us > MAX_EXPOSURE_SCAN_US:
            raise RuntimeError("Камера превысила предел экспозиции быстрого сканирования 500000 мкс")
        if abs(actual.gain_db-values['gain_db']) > .5 or abs(actual.exposure_us-values['exposure_us']) > max(10, values['exposure_us']*.02):
            raise RuntimeError("Камера не применила Exposure/Gain")
        mode, bh, bv = parse_mode(request.mode), request.binning.horizontal, request.binning.vertical
        roi = request.roi
        expected = ((roi.height if roi else mode.height)//bv, (roi.width if roi else mode.width)//bh)
        if sample.data.shape != expected or actual.pixel_format != request.pixel_format or actual.binning != SensorBinning(bh, bv):
            raise RuntimeError("Камера не применила геометрию или формат кадра")
        active_roi = actual.roi
        if active_roi is None or (active_roi.offset_x, active_roi.offset_y) != ((roi.x if roi else 0)//bh, (roi.y if roi else 0)//bv):
            raise RuntimeError("Камера не применила смещения ROI")
        if not 0 <= request.y_start < request.y_end <= expected[0]:
            raise ValueError("Спектральная область Y выходит за кадр")
        self.pass_dark_mean = self.pass_dark_status = None
        if request.dark_current_profile:
            capture = actual.as_dict()
            capture.update(camera_serial=self.manager.get_status().serial, frame_width=sample.data.shape[1],
                           frame_height=sample.data.shape[0], parameter_readback=dict(
                               exposure_us=actual.exposure_gain_confirmed, gain_db=actual.exposure_gain_confirmed))
            self.pass_dark_revision = self.dark_current.store.revision
            try:
                self.pass_dark_mean, self.pass_dark_status = self.dark_current.store.lookup(request.dark_current_profile, capture)
                if self.dark_current.store.revision != self.pass_dark_revision:
                    raise RuntimeError("Темновой профиль изменился; повторите подбор")
            except (ValueError, OSError, RuntimeError, KeyError) as exc:
                raise RuntimeError(f"Темновой профиль не применён: {exc}") from exc
        self.frame_timeout_s = max(2, actual.exposure_us/1e6*3)
        return dict(exposure_us=actual.exposure_us, gain_db=actual.gain_db)

    def _position_left(self):
        self._update(phase='positioning')
        self._action('speed_h', 6)
        delta = self.job['left_h']-self.head.status()['h']
        if abs(delta) >= .5:
            self._action('scan_right' if delta > 0 else 'scan_left', round(abs(delta)*10))

    def _run(self, request, guard):
        snapshot = original = None
        terminal, error, final, final_frame_rate = 'completed', None, None, None
        try:
            snapshot = self.preview.snapshot_configuration()
            self.preview.stop()
            with self.manager._lock:
                original = _Features(self.manager.session).snapshot()
            self._update(original=dict(exposure_us=original['ExposureTime'], gain_db=original['Gain']))
            self.origin_v = self.head.status()['v']
            if not request.dark_current_profile:
                self._position_left()
            properties = {p.id: p for p in self.manager.get_properties()}
            preferred = (max(request.gain_min_db, properties['Gain'].min), min(request.gain_max_db, properties['Gain'].max))
            dark_ranges = self.job['dark_current_ranges']
            minimum_exposure = properties['ExposureTime'].min
            if dark_ranges:
                minimum_exposure = max(minimum_exposure, dark_ranges['exposure_us'][0])
                preferred = (max(preferred[0], dark_ranges['gain_db'][0]), min(preferred[1], dark_ranges['gain_db'][1]))
            # A short baseline provides enough angular samples to measure the H6
            # traversal time before choosing longer exposures. Gain obeys the
            # preferred range from the first pass, even after an older Gain=48 run.
            cap = min(properties['ExposureTime'].max, request.max_exposure_us or MAX_EXPOSURE_SCAN_US, MAX_EXPOSURE_SCAN_US)
            if dark_ranges:
                cap = min(cap, dark_ranges['exposure_us'][1])
            values = dict(exposure_us=max(minimum_exposure, min(request.exposure_us, 1e6/parse_mode(request.mode).fps, cap)),
                          gain_db=min(preferred[1], max(preferred[0], request.gain_db)))
            self._update(exposure_cap_us=cap)
            for index, direction in enumerate(('right', 'left', 'right'), 1):
                self._check()
                self._update(pass_index=index, direction=direction, progress_deg=0)
                values = self._prepare(request, values)
                # Validate the first corrected sample before any head movement.
                if index == 1 and request.dark_current_profile:
                    self._position_left()
                with self.manager._lock:
                    frame_rate = float(_Features(self.manager.session).read('AcquisitionFrameRate', 'float'))
                if not math.isfinite(frame_rate) or frame_rate <= 0:
                    raise RuntimeError("Камера не сообщает частоту кадров")
                properties = {p.id: p for p in self.manager.get_properties()}
                limits = []
                for key in ('ExposureTime', 'Gain'):
                    prop = properties[key]
                    if not prop.writable or prop.min is None or prop.max is None:
                        raise RuntimeError("Камера не сообщает пределы Exposure/Gain")
                    limits.append((float(prop.min), float(prop.max)))
                if dark_ranges:
                    limits = [(max(lo, dark_ranges[key][0]), min(hi, dark_ranges[key][1]))
                              for (lo, hi), key in zip(limits, ('exposure_us', 'gain_db'))]
                if cap < limits[0][0] or (index > 1 and values['exposure_us'] > cap+max(10, cap*.02)):
                    raise RuntimeError("Камера не соблюдает предел экспозиции")
                if not preferred[0]-1e-7 <= values['gain_db'] <= preferred[1]+1e-7:
                    raise RuntimeError("Камера не соблюдает предпочитаемый диапазон Gain")
                target = self.job['right_h' if direction == 'right' else 'left_h']
                origin = self.head.status()['h']
                distance = target-origin if direction == 'right' else origin-target
                if not .5 <= distance <= 181:
                    raise RuntimeError("После остановки край прохода вне диапазона. Уточните угол и центр")
                distance = min(180, distance)
                self.meter = ExposureMeter(request.y_start, request.y_end, self.pass_dark_mean)
                self.preview.set_native_observer(self._observe)
                # Include fresh stationary edge samples at the same E/G. Long
                # exposures can otherwise place the first/last delivered frame
                # several degrees inside the scene.
                latest = self.preview.get_latest_raw_sample()
                self.preview.wait_native_frame(latest.frame_number if latest else -1, self.cancel_event,
                                               timeout=self.frame_timeout_s+3)
                self._update(phase='measuring')
                self._action('scan_'+direction, round(distance*10), frames=True)
                latest = self.preview.get_latest_raw_sample()
                self.preview.wait_native_frame(latest.frame_number if latest else -1, self.cancel_event,
                                               timeout=self.frame_timeout_s+3)
                # Stop the producer before reading counters or changing settings.
                self.preview.stop()
                self.preview.set_native_observer(None)
                if self.meter.error:
                    raise RuntimeError(self.meter.error)
                stats = self.meter.result()
                self.meter = None
                coverage_limit = max(1., request.scan.angle_deg/4)
                if (stats['frames'] < 4 or stats['max_step_deg'] > coverage_limit
                    or stats['max_frame_gap_s'] > max(.5, values['exposure_us']/1e6*2)
                    or abs(stats['first_h']-origin) > coverage_limit
                    or abs(stats['last_h']-target) > 1.2):
                    self._update(failed_pass=dict(stats, pass_index=index, direction=direction,
                                 settings=values.copy(), frame_rate=frame_rate,
                                 coverage_limit_deg=coverage_limit, origin_h=origin, target_h=target))
                    raise RuntimeError("Недостаточное покрытие угла свежими кадрами. Сократите ROI или увеличьте частоту кадров")
                stats.update(pass_index=index, direction=direction, settings=values.copy(), frame_rate=frame_rate,
                             coverage_limit_deg=coverage_limit, clipped=has_clipping(stats))
                if self.pass_dark_status is not None:
                    stats['dark_current'] = self.pass_dark_status
                if index == 1:
                    # Eight nominal samples leave margin for telemetry timing,
                    # exposure rounding and delivery jitter before the maximum
                    # allowed angular gap (one quarter of the pass) is reached.
                    coverage_cap = stats['motion_elapsed_s']*1e6/8
                    cap = min(cap, max(limits[0][0], coverage_cap))
                    self._update(exposure_cap_us=cap, coverage_exposure_cap_us=coverage_cap)
                self._update(passes=self.job['passes']+[stats])
                if index < 3:
                    self._update(phase='adjusting')
                    values = recommend(stats, values['exposure_us'], values['gain_db'], *limits, cap, preferred_gain=preferred)
            selected = select_safe_pass(self.job['passes'], exposure_cap=cap)
            if selected is None:
                raise RuntimeError("Безопасная пара Exposure/Gain в пределах экспозиции и с максимумом ROI не выше 90% не найдена. Рекомендация не сформирована; уменьшите исходные Exposure/Gain или проверьте ROI.")
            final, final_frame_rate = selected['settings'].copy(), selected['frame_rate']
            confirmed = verified(selected)
            self._update(recommended=final, recommended_pass_index=selected['pass_index'],
                         fallback_used=selected['pass_index'] != 3, verified=confirmed)
            if selected['pass_index'] != 3:
                self._update(warnings=self.job['warnings']+[f"Применена пара замера {selected['pass_index']} без насыщения и с запасом до потолка ROI. Пара третьего прохода не принята."])
            if not confirmed:
                self._update(warnings=self.job['warnings']+['Целевая яркость максимума ROI 85% не достигнута. Применена ранее измеренная пара без насыщения; проверьте освещение и ROI или повторите подбор.'])
            if final and final['exposure_us'] > 1e6/parse_mode(request.mode).fps:
                self._update(warnings=self.job['warnings']+['Экспозиция длиннее периода выбранной частоты кадров: фактический FPS будет ниже. Проверьте смаз на рабочей скорости.'])
        except InterruptedError:
            terminal = 'cancelled'
        except Exception as exc:
            terminal, error = 'failed', str(exc)
        finally:
            if terminal != 'completed' or self.cancel_event.is_set():
                try:
                    if not self._stop():
                        terminal, error = 'failed', (error or '')+' Остановка не подтверждена. Выключите головку вручную.'
                except Exception as exc:
                    terminal, error = 'failed', f'{error or ""} Не удалось остановить головку: {exc}'
            self._update(phase='restoring')
            try:
                self.preview.stop()
                self.preview.set_native_observer(None)
                self.meter = None
                self.pass_dark_mean = self.pass_dark_status = None
                with self.lock:
                    if terminal == 'completed' and self.cancel_event.is_set():
                        terminal = 'cancelled'
                    if original is not None:
                        restored = original.copy()
                        if terminal == 'completed' and final is not None:
                            restored.update(ExposureTime=final['exposure_us'], Gain=final['gain_db'])
                            restored['AcquisitionFrameRate'] = min(original['AcquisitionFrameRate'], final_frame_rate)
                            for key in ('ExposureAuto', 'GainAuto'):
                                if key in restored:
                                    restored[key] = 'Off'
                        with self.manager._lock:
                            _Features(self.manager.session).restore(restored)
                        self.preview.restore_configuration(snapshot, exposure_us=restored['ExposureTime'], gain_db=restored['Gain'])
                        self.job['restored'] = terminal != 'completed'
                    elif snapshot is not None:
                        self.preview.restore_configuration(snapshot)
            except Exception as exc:
                terminal, error = 'failed', f'{error or ""} Не удалось восстановить камеру: {exc}'
            self._update(phase='saving_report')
            path = None
            try:
                self.reports_dir.mkdir(parents=True, exist_ok=True)
                path = self.reports_dir/(self.job['job_id']+'.json')
                report = self.status()
                report.update(status=terminal, phase=terminal, error=error, report_path=str(path))
                path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
                self._update(report_path=str(path))
            except Exception as exc:
                self._update(warnings=self.job['warnings']+[f'Не удалось сохранить отчёт: {exc}'])
            with self.lock:
                # Unlink the head's external Stop event before the final cancel
                # decision. API cancel shares this lock, including report saving.
                self.head.release_scan(self.job['job_id'])
                if terminal == 'completed' and self.cancel_event.is_set():
                    terminal = 'cancelled'
                    try:
                        self.preview.stop()
                        with self.manager._lock:
                            _Features(self.manager.session).restore(original)
                        self.preview.restore_configuration(snapshot, exposure_us=original['ExposureTime'], gain_db=original['Gain'])
                        self.job['restored'] = True
                    except Exception as exc:
                        terminal, error = 'failed', f'Не удалось восстановить камеру: {exc}'
                    if path is not None:
                        try:
                            report = self.status()
                            report.update(status=terminal, phase=terminal, error=error)
                            path.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
                        except Exception as exc:
                            self.job['warnings'].append(f'Не удалось обновить отчёт: {exc}')
                guard.__exit__(None, None, None)
                self.job.update(status=terminal, phase=terminal, error=error)

    def restore_original(self, job_id):
        with self.camera_operation(), self.dark_current.camera_operation():
            state = self.status()
            if not state or state['job_id'] != job_id or not state['original']:
                raise ValueError("Исходные настройки этой задачи недоступны")
            if self.recording.is_recording() or self.manager.get_status().serial != state['camera_serial']:
                raise RuntimeError("Камера занята или подключена другая камера")
            snapshot = self.preview.snapshot_configuration()
            self.preview.stop()
            applied = {p.id: p.value for p in self.manager.set_properties(
                dict(ExposureTime=state['original']['exposure_us'], Gain=state['original']['gain_db']))}
            if not all(math.isclose(float(applied[name]), state['original'][key], rel_tol=1e-7, abs_tol=1e-7)
                       for name, key in (('ExposureTime', 'exposure_us'), ('Gain', 'gain_db'))):
                raise RuntimeError("Камера не подтвердила исходные Exposure/Gain")
            self.preview.restore_configuration(snapshot, **state['original'])
            self._update(restored=True)
            return self.status()
