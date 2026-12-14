# REST и WebSocket API

Базовый URL: `http://localhost:8000/api/v1`

WebSocket: `ws://localhost:8000/ws`

Все ответы — JSON. Ошибки: `{ "detail": "..." }` (FastAPI standard).

---

## 1. Камера (Вкладка «Подключение» + «Поток»)

### GET `/camera/status`

Статус подключения и информация об устройстве.

**Response 200:**
```json
{
  "connected": true,
  "model": "DMM 37UX252-ML",
  "serial": "02524135",
  "vendor": "The Imaging Source Europe GmbH",
  "usb_speed": "high_speed",
  "remembered_serial": "02524135",
  "preview_active": false,
  "recording_active": false
}
```

`remembered_serial` — serial последней подключённой камеры (хранится в
`data/settings/hardware.json`, переживает перезапуск сервера).

### POST `/camera/connect`

Подключить камеру.

**Body (optional):**
```json
{
  "serial": "02524135"
}
```

**Response 200:** `CameraStatus` (как выше, `connected: true`)

Без `serial` сервер сначала пробует запомненную камеру, затем любую найденную;
serial подключённой камеры запоминается.

**Response 503:** камера не найдена / драйвер не установлен

### POST `/camera/disconnect`

Отключить камеру. Останавливает preview и запись.

**Response 200:** `{ "connected": false }`

### GET `/camera/modes`

Список режимов съёмки.

**Response 200:**
```json
{
  "modes": [
    {
      "id": "2048x1536@60",
      "width": 2048,
      "height": 1536,
      "fps": 60.0,
      "pixel_formats": ["Mono8", "Mono16"]
    }
  ]
}
```

### GET `/camera/properties`

Текущие настраиваемые параметры камеры (GenICam).

**Response 200:**
```json
{
  "properties": [
    {
      "id": "ExposureTime",
      "type": "float",
      "value": 10000.0,
      "min": 1.0,
      "max": 4000000.0,
      "unit": "us",
      "writable": true
    },
    {
      "id": "Gain",
      "type": "float",
      "value": 0.0,
      "min": 0.0,
      "max": 48.0,
      "unit": "dB",
      "writable": true
    }
  ]
}
```

### PATCH `/camera/properties`

Применить параметры без перезапуска (live).

**Body:**
```json
{
  "properties": {
    "ExposureTime": 5000.0,
    "Gain": 3.0
  }
}
```

**Response 200:** обновлённый список properties

---

## 2. Видеопоток (Вкладка «Просмотр»)

### POST `/camera/preview/start`

Запуск preview-потока.

**Body (optional):**
```json
{
  "mode": "2048x1536@30",
  "pixel_format": "mono8"
}
```

### POST `/camera/preview/stop`

Остановка preview.

### WebSocket `/ws/stream`

**Client → Server:**
```json
{ "action": "subscribe", "quality": 80, "max_fps": 15 }
```

**Server → Client (binary):** JPEG-кадры

**Server → Client (text):**
```json
{
  "type": "frame_meta",
  "frame_number": 1024,
  "timestamp_ns": 123456789,
  "width": 2048,
  "height": 1536
}
```

---

## 3. Оркестрированная съёмка (основной workflow)

### POST `/acquisition/sessions`

Создаёт сессию, проверяет доступность камеры и stage и выбирает `automated` либо `manual`.

### POST `/acquisition/sessions/{session_id}/scans`

Создаёт единый `ScanPlan` и асинхронно запускает полный проход. В автоматическом режиме `stage_start`/`stage_end` можно не передавать: используются сохранённые A/B.

```json
{
  "capture_type": "experimental",
  "camera_settings": {
    "exposure_us": 10000,
    "mode": "2048x1536@60",
    "pixel_format": "mono16",
    "max_duration_s": 20,
    "output_name": "scan_001"
  },
  "expected_duration_s": 20,
  "pre_roll_s": 0.25,
  "post_roll_s": 0.25
}
```

### GET `/acquisition/scans/{scan_id}`

Возвращает состояние оркестратора, запись и телеметрию.

### POST `/acquisition/scans/{scan_id}/stage-decision`

После потери stage до старта принимает `{"action":"retry"}`, `manual` или `cancel`. Камера до решения не запускается.

### POST `/acquisition/scans/{scan_id}/stop`

Безопасно останавливает активный проход и сохраняет уже полученные кадры.

### POST `/acquisition/sessions/{session_id}/auto-setup`

Автонастройка: замер освещённости (проходы слайдера A↔B с потоковой камерой
или статический замер без слайдера) и расчёт экспозиции, усиления, fps и
скорости слайдера. Возвращает `AutoSetupStatus` (202), дальше опрос по `setup_id`.

```json
{
  "camera_settings": { "exposure_us": 15000, "pixel_format": "mono16", "binning": {"horizontal": 1, "vertical": 1},
                       "roi": {"x": 0, "y": 780, "width": 2048, "height": 272}, "output_name": "scan_001" },
  "sampling_mode": "lines",      // lines | duration | step
  "lines": 400,                  // для lines; duration_s — для duration; units_per_line — для step
  "target_level": 0.75,          // p99.9 как доля диапазона над black level
  "max_gain_db": 12,
  "max_fps": null,               // по умолчанию предел записи: mono8 400, mono16 250
  "probe_mode": "auto",          // auto: sweep при автоматическом слайдере, иначе static
  "pixel_format": "mono16",      // формат скана; null — оставить из camera_settings
  "meter_spectrum_only": true,   // мерить свет только на строках 400–1000 нм по калибровке
  "start_scan": false            // true — сразу запустить скан с рассчитанным планом
}
```

В плане `metering_rows` / `metering_range_nm` — на каких строках кадра мерился свет.

`plan.scan_request` — готовый `ScanPlanRequest` для `POST .../scans`.

### GET `/acquisition/auto-setups/{setup_id}` · POST `/acquisition/auto-setups/{setup_id}/cancel`

Состояния: `pending → moving_to_start → probing → planning → completed | failed | cancelled`.

### GET `/acquisition/stage-profile`

Профиль подключённого слайдера (`data/calibration/stage/<device_id>.json`):
`velocity_ratio` = измеренная скорость / команда, обновляется по каждому
движению с трассой координат; `units_per_line` / `mm_per_pixel` /
`mm_per_unit` — калибровка квадратного пикселя (биннинг 1).

Низкоуровневые `/recording/*` endpoints сохранены для совместимости и диагностики, но frontend обычной съёмки использует `/acquisition/*`.

### POST `/acquisition/stage-profile/pixel-aspect`

Калибровка квадратного пикселя по скану плоского предмета известного размера.

```json
{
  "source_path": "data/recordings/card_ptfe_002.avi",
  "object": "id1_card",          // "rectangle" | "round" — тогда нужен size_mm
  "size_mm": null,               // [длинная, короткая] или [d, d]
  "long_side": "along",          // длинная сторона вдоль хода | "across" | "auto"
  "save": true
}
```

Ответ: `measurement` (`aspect` = пикселей на строку, `method` edges|moments,
`width_px`, `height_lines`, `px_per_mm`), `square_units_per_line_1x`,
`mm_per_pixel_1x`, `mm_per_unit`, `warnings`, `profile` (если `save`).
В профиль пишутся `units_per_line`, `mm_per_pixel`, `mm_per_unit`.
422 — предмет не найден целиком или форма не согласуется с размерами.

### POST `/slider/move`

`{"coordinate": -234700, "speed": 20000}` — перемещение в координату внутри
отрезка A–B (вне его — 422; без A/B — 409). Например, поставить щель над
мишенью для фокусировки.

### POST `/slider/goto/{point}`

Перемещение в сохранённую точку `a` или `b` командой контроллера `0103`
(точная остановка на координате). Тело необязательно: `{"speed": 20000}`.
Пока идёт автоматическое движение, `/slider/jog` и `/slider/points/*`
возвращают 409; `/slider/stop` прерывает движение.

### POST `/slider/points/{point}`

Сохранить точку `a` или `b` в текущей позиции. Необязательное тело
`{"coordinate": -95567}` сохраняет заданную координату без движения
(например, восстановить точки после перезапуска сервера — они хранятся в памяти).

## 4. Низкоуровневая запись


A/B сохраняются для каждого слайдера (по `device_id`) в
`data/settings/hardware.json` и восстанавливаются при следующем подключении.
`GET /slider/status` тогда возвращает `points_restored_at` (когда точки были
сохранены; сбрасывается при новой установке точки), а также `last_identifier`
и `last_name` последнего слайдера — `POST /slider/connect` с этим identifier
подключает его без отдельного поиска.

### POST `/recording/start`

Унифицированный режим: Start + опциональный таймер.

**Body:**
```json
{
  "exposure_us": 10000.0,
  "frame_interval_ms": 16.67,
  "pixel_format": "mono16",
  "gain_db": 0.0,
  "mode": null,
  "roi": { "x": 0, "y": 100, "width": 2048, "height": 200 },
  "max_duration_s": 300.0,
  "output_name": "scan_001",
  "calibration_profile": "default",
  "frame_orientation": "v"
}
```

| Поле | Описание |
|---|---|
| `frame_interval_ms` | Интервал между спектральными кадрами (мс) |
| `mode` | `null` — максимальное разрешение сенсора |
| `max_duration_s` | `null` — только ручной Stop; число — автоостановка |
| `output_name` | Имя без расширения; видео → `data/recordings/{name}.avi` |
| `frame_orientation` | `h` или `v` — ориентация щели для `HSBuilder` |

**Response 202:**
```json
{
  "recording_id": "rec_20250623_001",
  "status": "recording",
  "file_path": null,
  "metadata_path": null
}
```

Файлы после завершения:
- `data/recordings/scan_001.avi` (или каталог `scan_001_frames/` при fallback PNG)
- `data/recordings/scan_001_build_params.json` — совместим с `fw-monitor load_build_metadata()`

### POST `/recording/{recording_id}/stop`

Ручная остановка.

**Response 200:**
```json
{
  "recording_id": "rec_20250623_001",
  "status": "completed",
  "duration_s": 47.3,
  "frame_count": 2838,
  "file_path": "data/recordings/scan_001.avi",
  "metadata_path": "data/recordings/scan_001_build_params.json",
  "source_data_type": "video"
}
```

### GET `/recording/{recording_id}`

Текущий статус записи.

**Response 200:**
```json
{
  "recording_id": "rec_20250623_001",
  "status": "recording",
  "elapsed_s": 12.5,
  "frame_count": 750,
  "file_path": "data/recordings/scan_001.avi"
}
```

### GET `/recordings`

Список завершённых записей.

---

## 5. Сборка HSI (Вкладка «Сборка»)

### GET `/hsi/presets`

Доступные пресеты сборки из `build_csi`.

### GET `/hsi/calibration`

Профили калибровки. У профиля со спектральной калибровкой есть `spectral`:
нулевой порядок, коэффициенты дисперсии, найденные линии и
`derived.recommended_capture_roi` / `rows_for_range` / `nm_per_row_at_center`.

### POST `/hsi/calibration/{profile}/spectral/laser`

Спектральная калибровка по записи с лазером (см. `docs/AUTOMATED_STAGE.md`).
Синхронно, ~40 с на 650 полных кадров.

```json
{
  "source_path": "data/recordings/laser_pass_b2a_frames",
  "laser_nm": 532,
  "sensor_offset_y": null,   // первая строка сенсора; из метаданных записи, если есть
  "save": true               // записать data/calibration/<profile>/spectral_calibration.json
}
```

Ответ: `calibration`, `laser_frames` / `frames_total`, `symmetry_error_rows`
(разница ±1 порядков), `warnings`, `saved_path`. 422 — линии не найдены.

### POST `/hsi/build`

Запуск сборки (асинхронно).

**Body:**
```json
{
  "source_path": "data/recordings/scan_001.avi",
  "metadata_path": "data/recordings/scan_001_build_params.json",
  "data_source": "video",
  "calibration_profile": "default",
  "output_name": "hsi_001",
  "roi_y_start": null,   // null — строки и длины волн из метаданных записи
  "roi_y_end": null,
  "dark_current_path": "data/recordings/dark_139ms_1x1.avi",  // запись с крышкой (AVI или _frames)
  "white_from_scene": true,      // белый = строки скана только с PTFE
  "white_lines": null,           // или [start, end) строк скана
  "white_reference_path": null,  // или отдельная запись PTFE
  "white_reflectance": 0.99,
  "illumination_field": true,    // карта освещённости по всем пикселям PTFE (лампа неподвижна)
  "stray_light_correction": true,// вычесть рассеянный свет (строки за 400 нм)
  "trim_to_motion": true         // только строки движения (без pre/post-roll)
}
```

Для mono16-записей вместо AVI берётся папка `_frames` (16-битные PNG без потерь).
С тёмным током и белым эталоном куб — коэффициент отражения, uint16 = R × 10000
(`reflectance scale factor = 10000` в .hdr); ответ `result` содержит
`reflectance_scale_factor`, `white_reference_lines`, `motion_frames`,
`illumination_range`, `illumination_fit_rms`, `stray_light_floor`.
Без белого эталона тёмный ток просто вычитается.

Каналы в результате идут по возрастанию длины волны (`flip_wavelengths`
применяется сервисом). При заданном `roi_y_*` длины волн пересчитываются по
`spectral_geometry` записи.

**Response 202:**
```json
{
  "job_id": "build_20250623_001",
  "status": "queued"
}
```

### GET `/hsi/build/{job_id}`

Статус задачи.

**Response 200:**
```json
{
  "job_id": "build_20250623_001",
  "status": "running",
  "progress": 0.42,
  "stage": "reconstruction",
  "message": "Processing line 850/2048"
}
```

### POST `/hsi/build/{job_id}/cancel`

Отмена сборки.

### GET `/hsi/build/{job_id}/result`

Результат после `status: completed`.

```json
{
  "job_id": "build_20250623_001",
  "hsi_path": "data/hsi/hsi_001.hsi",
  "bands": 224,
  "width": 2048,
  "height": 1500,
  "wavelengths_nm": [400.0, 402.5, "..."]
}
```

### WebSocket `/ws/jobs/{job_id}`

Стрим прогресса сборки.

```json
{
  "type": "progress",
  "progress": 0.65,
  "stage": "export",
  "message": "..."
}
```

---

## 5. Просмотр HSI (Вкладка «Просмотр»)

### GET `/hsi/{hsi_id}/info`

Метаданные куба.

### GET `/hsi/{hsi_id}/band/{index}`

Один спектральный канал (PNG/JPEG для отображения).

**Query:** `?format=png&normalize=true`

### GET `/hsi/{hsi_id}/spectrum`

Спектр в точке.

**Query:** `?x=512&y=256`

**Response:**
```json
{
  "x": 512,
  "y": 256,
  "wavelengths_nm": [400, 402, "..."],
  "values": [0.12, 0.15, "..."]
}
```

### POST `/hsi/{hsi_id}/rgb`

Цветосинтез (через библиотеку ComplexData / simplified).

**Body:**
```json
{
  "mode": "simplified",
  "r_band": 650,
  "g_band": 550,
  "b_band": 450
}
```

**Response:** URL или base64 PNG

### POST `/hsi/{hsi_id}/export`

Экспорт на диск.

**Body:**
```json
{
  "format": "geotiff",
  "include_sidecars": true,
  "bands": "all"
}
```

**Поддерживаемые `format`:** `geotiff`, `tiff`, `mat`, `npy`, `dat`, `hsi`

---

## 6. Файлы

### GET `/files/recordings`

### GET `/files/hsi`

### GET `/files/download?path=...`

Скачивание с проверкой sandbox (только `data/`).

---

## 7. Коды ошибок

| HTTP | Ситуация |
|---|---|
| 400 | Невалидные параметры |
| 404 | Запись / job / файл не найден |
| 409 | Камера занята (идёт запись) |
| 503 | Камера не подключена / build_csi недоступен |
| 500 | Внутренняя ошибка |

---

## 8. OpenAPI

Автогенерация: `http://localhost:8000/docs` (Swagger UI) после запуска FastAPI.

Pydantic-модели — в `shared/schemas/`.
