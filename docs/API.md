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

**Server → Client (binary):** JPEG-кадры, до 30 кадров/с. Передаётся последний доступный кадр.

Для управления задержкой интерфейс подключается к `/ws/stream?flow=ack`.
Для измерений используется `/ws/stream?flow=ack&stats=1`: перед каждым JPEG
передаётся JSON `{"type":"frame_stats","frame_number":123,"min":0,"max":65535,"bit_depth":16}`.
Min/max вычисляются до преобразования в JPEG, после вычитания выбранного совместимого темнового профиля (если он включён).
`statistics_y_start` и `statistics_y_end` в `POST /camera/preview/start` ограничивают
измерения строками `[Y начало, Y конец)` кадра после sensor ROI и биннинга.
Границы измерений не перезапускают захват. Метаданные включают `roi_y_start`,
`roi_y_end` и `frame_height`. Если область выходит за кадр, min/max равны `null`.
Без этих параметров измеряется весь кадр.

В интерфейсе спектральная область задаётся под Preview на «Съёмке», сохраняется
в браузере и применяется в «Сборке» как `roi_y_start` / `roi_y_end`.
Клиент отправляет текст `ack` после декодирования каждого JPEG; до подтверждения
сервер не отправляет следующий кадр. Промежуточные кадры пропускаются, поэтому
медленный клиент не накапливает очередь. Если подтверждение не приходит за 10 с,
соединение закрывается. Подключение без `flow=ack` сохраняет обычный поток без подтверждений.

Интерфейс автоматически восстанавливает соединение после обрыва или отсутствия
кадров (5 с, с увеличением ожидания для длинной экспозиции). Настройки записи
60/120 кадров/с не зависят от ограничения Preview.

---

## 3. Оркестрированная съёмка (основной workflow)

### POST `/acquisition/sessions`

Создаёт сессию, проверяет доступность камеры и stage и выбирает `automated` либо `manual`.

Сессия — один подход к стенду: план автонастройки, один тёмный кадр и сканы
с их сборками. Запись сессии сохраняется в `data/sessions/<session_id>.json`
после каждого изменения и переживает перезапуск сервера (задачи, которые
шли в момент перезапуска, помечаются `failed`).

```json
{
  "session_id": "session_…", "stage_mode": "automated",
  "plan": { "...": "последний план автонастройки" },
  "dark": { "state": "completed", "settings": {"exposure_us": 190000, "gain_db": 6.9, "pixel_format": "mono16",
            "binning": {"horizontal": 2, "vertical": 2}, "roi": {"x": 0, "y": 780, "width": 2048, "height": 272}},
            "file_path": ".../dark_190ms_6.9dB_2x2_153507.avi", "frame_count": 40 },
  "scans": [ { "scan_id": "scan_…", "state": "completed", "file_path": ".../scan_001.avi",
               "dark_matches": true, "dark_path": ".../dark_190ms_6.9dB_2x2_153507.avi",
               "quicklook_job_id": "build_…", "build_job_id": "build_…" } ]
}
```

### POST `/acquisition/sessions/resume` · GET `/acquisition/sessions/latest` · GET `/acquisition/sessions/{session_id}`

`resume` — последняя сессия моложе 12 ч с обновлённым состоянием камеры и
слайдера, иначе новая. Так перезагрузка страницы не теряет тёмный кадр.
`latest` — последняя сессия без изменений (или `null`).

### POST `/acquisition/sessions/{session_id}/dark`

Тёмный кадр сессии (крышка на объективе), 202. Тело
`{"camera_settings": RecordingConfig | null, "frames": 35}`; без
`camera_settings` берутся настройки скана из плана автонастройки. Запись
`dark_<эксп>ms_<усил>dB_<биннинг>_<HHMMSS>`, длительность = кадры × период
кадра + 1 с. Ход — в `dark` сессии и событиях `session`.

Тёмный кадр вычитается автоматически из каждого скана сессии с теми же
настройками (`dark_matches`): экспозиция ±1 %, усиление ±0.05 дБ, тот же
формат, биннинг и ROI; fps не важен.

Пересъёмка не стирает прежний тёмный кадр: пока новый пишется и если запись
не удалась, прежний лежит в `dark.previous` и остаётся в силе для сессии.
`previous` очищается, когда новый тёмный кадр записан. Скан запоминает
тёмный кадр, с которым совпал (`scans[].dark_path`), и собирается с ним же
после любой пересъёмки.

`POST /acquisition/sessions/{session_id}/scans` проверяет имя записи до
движения слайдера. Занятое имя даёт 409, каретка остаётся на месте.
Поле `stage_mode` в `ScanPlanRequest` фиксирует режим оператора. При
`automated` потеря связи требует явного решения, при `manual` каретка сама
не стартует. Без явной скорости используется план замера с пересчётом по
частоте и горизонтальному биннингу. Само изменение усиления или экспозиции
сохраняет скорость. Для плана из замера интерфейс передаёт
`sync_from_setup=true`. В этом случае `stage_speed` служит контрольным
значением команды. Расхождение с расчётом сервера отклоняется до движения.
Подробности в [описании скана](./AUTOMATED_STAGE.md).

### POST `/acquisition/sessions/{session_id}/scans/{scan_id}/quicklook`

Сборка, этап 1 (202): сырые − тёмный кадр сессии, без сохранения куба.
Даёт изображение и подсказку о положении белого эталона. Яркие объекты
тоже могут попасть в подсказку, поэтому оператор проверяет её. Id задачи —
в `scans[].quicklook_job_id`, результат — `GET /hsi/quicklook/{job_id}`.

### POST `/acquisition/sessions/{session_id}/scans/{scan_id}/build`

Сборка, этап 2 (202): сохранённый куб. Тёмный кадр сессии подставляется сам.

```json
{
  "reflectance": true,
  "white_roi": {"x": 50, "y": 285, "width": 900, "height": 272},
  "white_reflectance": 0.99,
  "output_format": "envi",
  "output_name": null           // по умолчанию — имя записи скана
}
```

Для оценки коэффициента спектральной яркости (КСЯ) нужен тёмный кадр
сессии с настройками скана (иначе 409). При `reflectance=false` передают
запрос без эталона и получают полный куб в отсчётах камеры с вычетом
доступного тёмного кадра. Id задачи хранится в `scans[].build_job_id`.

Область `white_roi` задают в пикселях исходного быстрого просмотра после
обрезки по движению. Начало координат в левом верхнем углу, X идёт вдоль
щели, Y вдоль прохода. Поворот меняет только вид на экране. В прямоугольнике
можно дополнительно передать `threshold` (порог по яркости PNG от 0 до 255)
и `mask` (Base64 битовой маски, построчно слева направо, старший бит
первый, без выравнивания строк). При ненулевом пороге маска обязательна.
Именно она определяет выборку для расчёта и проверки эталона. Без маски
используются все пиксели прямоугольника.

Для каждого столбца и канала берётся медиана выбранных значений. Нужно
не менее 20 отмеченных пикселей вдоль хода в каждом столбце области.
Куб КСЯ сохраняет всю длину прохода, но только ширину выделенного эталона.
Исходная запись остаётся целой. В метаданных `processing.white` хранятся
`original_samples` и `roi` с исходной привязкой и маской. КСЯ эталона
`white_reflectance` считается постоянным по спектру. При выборе области
предполагается равномерная вдоль хода подсветка, карта по ярким участкам
вне эталона не строится.

Старые клиенты могут передать `white_lines` [начало, конец) вместо
`white_roi`. Если не задано ни одно из этих полей, сохранён прежний автопоиск
полосы полной ширины и расчёт карты освещения.

### POST `/acquisition/sessions/{session_id}/scans`

Создаёт единый `ScanPlan` и асинхронно запускает полный проход. В автоматическом режиме `stage_start`/`stage_end` можно не передавать: используются сохранённые A/B.

```json
{
  "capture_type": "experimental",
  "stage_mode": "automated",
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

Возвращает состояние оркестратора, запись и телеметрию. Во время записи
`progress` содержит `frames` (все кадры записи), `expected_frames` (по плану),
`elapsed_s`, `remaining_s` и `fraction` (0–1). При автоматическом проходе
`fraction` соответствует доле пути от A до B по данным каретки
(`from_position=true`). Без свежей позиции доля оценивается по времени движения.
До подтверждённого окончания движения прогресс ограничен 99 %. Если
расчётное время вышло и положение неизвестно, `remaining_s=null`.
Предзапись и завершение записи в путь не входят. При ручном проходе доля
считается по кадрам или длительности.

Скан, автонастройка и тёмный кадр сессии держат камеру целиком
(`services/capture/lease.py`). Пока они идут, превью, запись, замер света,
профиль темновых токов и экспозиционное сканирование от других клиентов
отклоняются с 409 «Камера занята: скан scan_…». Остановка (`stop`) не
блокируется. `GET /camera/status` показывает владельца в `busy_with`.

### GET `/acquisition/sessions/{session_id}/scene/{preview_id}`

Если `ScanStatus.scene_preview_id` задан, по этому идентификатору можно
получить JPEG сцены из пробного прохода автонастройки. Цвет приблизительный,
используются ближайшие к 640, 550 и 460 нм каналы до коррекции по эталону.
Координата каретки на изображении растёт слева направо. Если A больше B,
прогресс накладывают справа налево. Изображение не обновляется во время
записи, перемещается только граница пройденного участка.

Для каждой сессии сохраняется одно изображение. Скан получает идентификатор
только при совпадении слайдера, точек, скорости и настроек камеры. При
неполной спектральной или пространственной информации идентификатор может
отсутствовать. Для устаревшего или недоступного изображения сервер возвращает
404, клиент показывает обычную полосу прогресса.

### POST `/acquisition/scans/{scan_id}/stage-decision`

После потери stage до старта принимает `{"action":"retry"}`, `manual` или `cancel`. Камера до решения не запускается.

### POST `/acquisition/scans/{scan_id}/stop`

Безопасно останавливает активный проход и сохраняет уже полученные кадры.

### GET `/acquisition/capabilities`

Текущий процесс сервера возвращает `synchronized_scan` и `white_roi`.
Перед автонастройкой, запуском скана и сборкой по маске интерфейс проверяет
нужный признак без кеширования. Если работающий процесс старше интерфейса,
он может проигнорировать новые поля и выбрать фиксированную скорость.
В этом случае интерфейс не отправляет команду. Остановка доступна всегда.

### POST `/acquisition/sessions/{session_id}/auto-setup`

Автонастройка: замер освещённости (проходы слайдера A↔B с потоковой камерой
или статический замер без слайдера) и расчёт экспозиции, усиления, fps и
скорости слайдера. Возвращает `AutoSetupStatus` (202), дальше опрос по `setup_id`.

```json
{
  "camera_settings": { "exposure_us": 15000, "pixel_format": "mono16", "binning": {"horizontal": 1, "vertical": 1},
                       "roi": {"x": 0, "y": 780, "width": 2048, "height": 272}, "output_name": "scan_001" },
  "preset": "base",              // base | detail | balanced | fast
  "target_level": 0.75,          // p99.9 как доля диапазона над black level
  "max_gain_db": 20,
  "max_fps": null,               // по умолчанию предел записи: mono8 400, mono16 250
  "probe_mode": "auto",          // auto: sweep при автоматическом слайдере, иначе static
  "pixel_format": "mono16",      // формат скана; null — оставить из camera_settings
  "meter_spectrum_only": true,   // мерить свет только на строках 400–1000 нм по калибровке
  "start_scan": false            // true — сразу запустить скан с рассчитанным планом
}
```

При заданном `preset` шаг берётся из масштаба с учётом горизонтального
биннинга. Если масштаб неизвестен, число строк берётся по ширине кадра с
предупреждением. Без `preset` действуют `sampling_mode` и параметр
`lines`, `duration_s` или `units_per_line` для `lines`, `duration` или `step`
соответственно. После успешного замера в движении каретка возвращается к A.
При отмене движение прекращается. Для замера с режимом поле `alternatives`
содержит планы других режимов по тому же свету.

В плане `metering_rows` / `metering_range_nm` — на каких строках кадра мерился свет.

`plan.scan_request` — готовый `ScanPlanRequest` для `POST .../scans`.

### GET `/acquisition/auto-setups/{setup_id}` · POST `/acquisition/auto-setups/{setup_id}/cancel`

Состояния: `pending → moving_to_start → probing → planning → completed | failed | cancelled`.

### POST `/acquisition/auto-setups/{setup_id}/preset/{preset}`

Применяет один из рассчитанных планов завершённого замера без повторного
проезда. Возвращает обновлённый `AutoSetupStatus`. Слайдер и точки должны
совпадать с замером. После смены экспозиции или усиления нужен соответствующий
тёмный кадр.

### GET `/acquisition/stage-profile`

Профиль подключённого слайдера (`data/calibration/stage/<device_id>.json`):
`velocity_ratio` = измеренная скорость / команда, обновляется по каждому
движению с трассой координат; `units_per_line` / `mm_per_pixel` /
`mm_per_unit` — калибровка пространственного шага (биннинг 1).

Низкоуровневые `/recording/*` endpoints сохранены для совместимости и диагностики, но frontend обычной съёмки использует `/acquisition/*`.

### POST `/acquisition/stage-profile/pixel-aspect`

Калибровка пространственного шага по скану плоского предмета известного размера.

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

### POST `/slider/confirm-points`

Подтверждает восстановленные A/B без движения. Для автоматического
перемещения нужно подтвердить положение обеих точек или задать обе заново.

### POST `/slider/points/{point}`

Сохранить точку `a` или `b` в текущей позиции. Необязательное тело
`{"coordinate": -95567}` сохраняет заданную координату без движения
(например, восстановить точки после перезапуска сервера — они хранятся в памяти).

A/B сохраняются для каждого слайдера (по `device_id`) в
`data/settings/hardware.json` и восстанавливаются при следующем подключении.
`GET /slider/status` тогда возвращает `points_restored_at` (когда точки были
сохранены; сбрасывается при новой установке точки), а также `last_identifier`
и `last_name` последнего слайдера — `POST /slider/connect` с этим identifier
подключает его без отдельного поиска.

---

## 4. Низкоуровневая запись (Вкладка «Съёмка»)

### GET `/recording/next-name`

Возвращает свободное имя следующей записи, например `{ "output_name": "scan_004" }`.
Счётчик продолжается после максимального номера `scan_NNN` в папке записей;
учитываются видео, RAW, метаданные, папки кадров и незавершённые записи без
различия регистра. Активная запись также занимает своё имя, даже если первый
файл ещё не создан. Запрос не создаёт файлы и не резервирует имя.

В «Съёмке» имя обновляется после завершения записи. Его можно изменить вручную;
поздний ответ сервера не заменяет ввод пользователя. `/recording/start` повторно
проверяет имя и возвращает 422 при конфликте, сохраняя существующие файлы.

### POST `/recording/start`

Унифицированный режим: Start + опциональный таймер.

**Body:**
```json
{
  "exposure_us": 10000.0,
  "frame_interval_ms": 16.67,
  "pixel_format": "mono16",
  "recording_format": "raw",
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
| `recording_format` | `raw`, `mkv` или `avi`. API по умолчанию выбирает `avi`, интерфейс — `raw`. Занятое имя отклоняется с кодом 422. |
| `mode` | `null` — максимальное разрешение сенсора |
| `max_duration_s` | `null` — только ручной Stop; число — автоостановка |
| `output_name` | Имя без расширения. Расширение файла соответствует формату записи. |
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

Для `raw` создаются `<name>.raw`, `<name>.raw.json`, `<name>.raw.frames` и `<name>_build_params.json`; `source_data_type` равен `raw`. Переносите их вместе. Новый reader поддерживает TISRAW v2; старый CLI TISRAW v1 несовместим. `/files/recordings` и список записей показывают RAW после успешного закрытия и сохранения build metadata. Незавершённые/повреждённые RAW исключаются.

Для `mkv` создаются `<name>.mkv` и `<name>_build_params.json`. Кодек FFV1 сохраняет монохромные кадры Mono8 и Mono16 без потерь. Сборка читает MKV напрямую как `source_data_type=video`. При проходе Zyfon создаётся также `<name>.mkv.frames` с временными метками для отбора кадров по интервалу движения.

В ответах Start/Stop/GET добавлены `capture_elapsed_s`, `processing_elapsed_s`, `diagnostics`. После завершения `elapsed_s`/`duration_s` фиксируются. `diagnostics` включает `camera_fps` (интервал доставки на хост), `writer_fps` (кадры / acquisition до последнего write), `device_fps` (интервал доставленных timestamp), `actual_fps` (readback, не измеренная доставка), `delivered_frames`, `written_frames`, `io_queue_depth`/`io_queue_peak`/`queue_capacity`, `dropped_frames` (наблюдаемый минимум), `frame_number_gaps`, `io_dropped_frames`, `write_ms_avg`/`write_ms_p95`/`write_ms_max`, `actual_format`/`actual_codec`/`pixel_layout`, `drain_elapsed_s`, `close_elapsed_s`, `stream_statistics` и `warnings`. Неподдерживаемые значения — `null`; p95 ограничен последними 512 write. Объяснение счётчиков: [CAMERA_PERFORMANCE.md](CAMERA_PERFORMANCE.md).

Диагностика сохраняется в `capture_settings.diagnostics` build metadata. Необратимая ошибка IO/переполнение останавливает захват и оставляет RAW незавершённым. Status `processing` включает дозапись очереди, закрытие и восстановление камеры; status `completed` выдаётся после этого.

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

### Папка для сохранения

`GET /settings/output` возвращает `{ "directory": "...", "recordings_dir": ".../recordings", "hsi_dir": ".../hsi" }`.
`PUT /settings/output`, body `{ "directory": "абсолютный путь" }`, проверяет существующую папку и доступ на запись, сохраняет выбор в `output-settings.json` папки данных и переключает новые записи/сборки. Ответ 200 содержит активные пути; 422 — некорректный путь или ошибка записи, 409 — запись/обработка либо сборка активна. Существующие файлы не переносятся. Списки `/files/recordings` и `/files/hsi`, просмотр и скачивание используют выбранные подпапки. Задание сборки сохраняет папку назначения на момент запуска. При недоступности выбранной папки запуск записи/сборки возвращает 422 и не создаёт заново отсутствующую папку диска.

### GET `/hsi/calibration`

Список профилей, включая стандартные `default_1x1` и `default_2x2`.
Съёмка с `calibration_profile: "auto"` (значение по умолчанию) выбирает стандартный профиль по биннингу. Именованный профиль фиксирует свою геометрию; `default` сохраняет режим ручной области. Сборка с `recorded` использует параметры из записи.
Готовая калибровка импортируется отдельным объектом device_params в формате `roi: {top_left: [X,Y], bottom_right: [X,Y]}`, `wavelengths: [...]`, `frame_orientation: "h"`, `flip_wavelengths: false`, с необязательными конечными числовыми `pitch`, `tangent`, `focus_distance`, `rotation_angle` и `undistortion_coefficients: null`. ROI проверяется относительно полного кадра 2048×1536 (1×1) или 1024×768 (2×2), число длин волн должно совпадать с высотой ROI. Файлы с коррекцией дисторсии отклоняются. Импорт всегда создаёт новый ID и не заменяет профили.

Профиль со спектральной калибровкой по лазеру (`spectral_calibration.json`)
отдаётся с полем `spectral`: нулевой порядок, коэффициенты дисперсии,
найденные линии и `derived.recommended_capture_roi` / `rows_for_range` /
`nm_per_row_at_center`. Запись с `calibration_profile: "auto"` выбирает этот
профиль, если он есть (лазерная калибровка верна для любого ROI и биннинга
этого стенда); `default_1x1` / `default_2x2` — только запасной вариант.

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

### Управление профилями и эталонами

| Метод и путь | Результат |
|---|---|
| POST `/calibration/profiles/import?binning=1&filename=calibration.json` | Body — JSON device_params; binning=1 или 2 обязателен; 201 — новый профиль, 422 — ошибка формата/геометрии, 413 — размер больше 2 МБ |
| POST `/calibration/profiles/{profile_id}/measurements` | 201 — исходные измерения с новыми ID, Y-границы, диапазон и настройки расчёта; 422 — нет измерений, изменены эталоны, несовместимая геометрия или превышен предел 32 измерений |
| PATCH `/calibration/profiles/{profile_id}` | Body `{ "name": "Новое название" }`; 200 — профиль с прежним ID и новой `display_name` |
| DELETE `/calibration/profiles/{profile_id}` | 204; `default`, `default_1x1`, `default_2x2` удалить нельзя (422), активная запись или сборка блокируют удаление (409) |
| GET `/calibration/references` | 200 — `{ "revision": "...", "objects": [...] }` |
| PATCH `/calibration/references?object_id=...` | Body `{ "name": "Новое название" }`; 200 — обновлённый каталог |
| DELETE `/calibration/references?object_id=...` | 200 — обновлённый каталог, включая пустой список |

Для эталонов ID передаётся как URL-encoded query-параметр; это сохраняет произвольные ID из JSON, включая `.` и `..`. Совместимые path-варианты `/calibration/references/{object_id}` также доступны. Названия профилей — от 1 до 120 символов без путей/управляющих символов, эталонов — от 1 до 200 без управляющих символов; внешние пробелы удаляются. Неизвестный ID возвращает 404; ошибка названия или файлов — 422. Удаление профиля не затрагивает записи и кубы. Удаление эталона исключает его текущие измерения; сохранённые калибровки используют независимые копии спектров.

### POST `/calibration/solve`

Body: `measurement_ids`, `minimum_nm`, `maximum_nm`, `channels`, `direction`
(`auto` / `increasing` / `decreasing`), `model` (`auto` / `linear`, по умолчанию `auto`),
`use_derivative` и `use_peaks` (boolean, по умолчанию `true`),
`search_region: { "y_start": 140, "y_end": 361 }` (конец не включается).
Поля необязательны для совместимости с прежними клиентами.

В интерфейсе перед измерением обязательно подтверждается ограниченный диапазон Y
не менее 17 строк, меньше полной высоты кадра. Объект выбирается только по X;
все измерения получают одинаковые Y-границы выбранного спектрального порядка.
При изменении Y нужно подтвердить диапазон и повторить измерения. Явный
`search_region` ограничивает поиск и выходную сетку без расширения за его края;
выход за кадр или несовпадение Y-границ измерений возвращает 422.
Клиенты без `search_region` сохраняют прежний поиск с небольшим запасом.

В режиме `auto` сравниваются линейная, квадратичная и кубическая монотонные
модели λ(Y). Кривизна принимается только при нескольких спектральных особенностях
и заметном улучшении совпадения. Яркость и фон нормализуются отдельно для каждого
объекта. Критерий объединяет ошибку нормализованного сигнала и относительную ошибку
мягко сглаженных первых производных в исходных строках сенсора (вес 0.15).
При `use_peaks=true` дополнительно сопоставляются выраженные локальные максимумы
эталона с максимумами измерения рядом с предсказанными строками. Радиус — 8% размаха
модели (не меньше двух строк), каждый максимум измерения используется не больше
одного раза. Пики оцениваются по двусторонней выраженности и уровню шума;
мелкие неровности на широком пике и края диапазона исключаются. Плоская вершина
даёт одну центральную координату. У критерия максимумов вес 2, у формы — 1,
у производной — 0.15. Разница до половины строки учитывает дискретность сенсора.
Без надёжных пиков остаётся подгонка формы; несовпавшие пики дают предупреждение
и оценочный результат. `use_peaks=false` выключает этот критерий.
До ранжирования по этому критерию каждая модель должна пройти те же пороги
качества формы спектра, что и итоговый результат: корреляция не ниже 0.55
и нормализованная RMSE не выше 0.4 для каждого объекта. Пороги не ослаблены.
При ошибке численного расчёта исходные измерения, эталоны и параметры сохраняются
в `calibration/diagnostics/failed-<uuid>.json` для воспроизведения. Ошибка
сохранения диагностики не подменяет исходную ошибку расчёта.
Новые зависимости не требуются.

Результат включает `model`, `mapping.degree`, полиномиальные коэффициенты,
`fit_objective`, `model_candidates` и безразмерную `derivative_rmse`, а также
`search_region`, `use_peaks`, `peak_weight`, `matched_peak_count` и `peak_rmse`
(относительная ошибка сопоставления, null без доступных пар). В `object_fits`
добавлены `peak_matches`: `wavelength_nm`, `expected_row`, `measured_row` и
`residual_rows`; два последних значения — null для несопоставленного пика.
Границы и параметры критериев сохраняются в `provenance.solver_options`.
Графики содержат `reference_derivative` и `measured_derivative` в 1/нм на фактической
оси `wavelengths_nm`; при `use_derivative=false` массивы пустые, RMSE — null.
Выходные `wavelengths_nm` равномерны в запрошенном диапазоне; дробные
`spectral_sampling_rows` могут быть неравномерными и строго монотонны в выбранном
направлении. Профили, метаданные записи и сборка HSI используют эту явную сетку.
Нелинейный результат по двум особенностям помечается `estimated=true`: более сложная
форма шкалы не проверена. Сохранённые ранее профили автоматически не пересчитываются.

### POST `/hsi/build`

Запуск сборки (асинхронно). Если `output_name` не задан, используется имя источника
без расширения или суффикса `_frames`: `scan.avi` / `scan_frames` → `scan.tiff`
(для ENVI — `scan.dat` + `scan.hdr`). Интерфейс не запрашивает имя результата.

**Body:**
```json
{
  "source_path": "data/recordings/scan_001.avi",
  "metadata_path": "data/recordings/scan_001_build_params.json",
  "data_source": "video",
  "calibration_profile": "default",
  "roi_y_start": null,   // null — строки и длины волн из метаданных записи
  "roi_y_end": null,
  "dark_current_path": "data/recordings/dark_139ms_1x1.avi",  // запись с крышкой; или dark_current_profile
  "white_from_scene": true,      // автоматический поиск белого эталона
  "white_roi": null,             // или область и маска как в запросе сессии, при white_from_scene=false
  "white_lines": null,           // или [start, end) строк скана
  "white_reference_path": null,  // или отдельная запись эталона
  "white_reflectance": 0.99,
  "illumination_field": true,    // карта освещённости для white_lines или white_from_scene
  "stray_light_correction": true,// вычесть рассеянный свет (строки за 400 нм)
  "trim_to_motion": true         // только строки движения слайдера (без pre/post-roll)
}
```

Для mono16-записей вместо AVI берётся папка `_frames` (16-битные PNG без потерь).
С тёмным уровнем (запись или профиль) и белым эталоном куб содержит оценку
КСЯ, uint16 = R × 10000 (`reflectance scale factor = 10000` в .hdr).
`result` содержит `reflectance_scale_factor`, `white_reference_lines`, `white_roi`, `white_reflectance`,
`motion_frames`, `illumination_range`, `illumination_fit_rms`,
`stray_light_floor`. Без белого эталона тёмный уровень просто вычитается.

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

### GET `/hsi/quicklook/{job_id}` · GET `/hsi/quicklook/{job_id}/image`

Результат этапа 1 сборки. `image` — PNG 8 бит, строки скана сверху вниз.

```json
{
  "lines": 1461, "samples": 1024, "bands": 125, "wavelength_range_nm": [402.6, 996.4],
  "dark_subtracted": true, "motion_frames": [5, 1465],
  "white_fraction": [0.99, "...по строке: доля точек на уровне PTFE"],
  "white_fraction_threshold": 0.98, "min_white_lines": 20,
  "suggested_white_lines": [285, 557]
}
```

Номера строк — после обрезки по движению, как в `white_lines` этапа 2.

### WebSocket `/ws/events`

События скана, автонастройки, сессии и сборки (только сервер → клиент):

```json
{ "type": "scan" | "auto_setup" | "session" | "build", "id": "scan_…", "data": { }, "ts": "2026-12-15T15:35:07+00:00" }
```

`data` — тот же объект, что отдаёт REST для этого id (`ScanStatus`,
`AutoSetupStatus`, сессия, `BuildJobStatus` с `kind: cube | quicklook`).
Прогресс скана — не чаще раза в секунду, смена состояния — сразу. События —
уведомления: пропущенное после переподключения клиент перечитывает по REST.

---

## 6. Просмотр HSI (Вкладка «Просмотр»)

### GET `/hsi/{hsi_id}/info`

Метаданные куба.

### GET `/hsi/{hsi_id}/band/{index}`

Один спектральный канал, PNG 8 бит. Растяжка линейная между 1-м и 99-м
процентилями канала, чтобы один горячий или пересвеченный пиксель не делал
весь канал тёмным.

### GET `/hsi/{hsi_id}/spectrum`

Спектр в точке: среднее и разброс по квадрату (2·radius+1)² пикселей.

**Query:** `?x=512&y=256&radius=1` — `x` поперёк щели (0…width−1), `y` вдоль
прохода (0…height−1), `radius` 0–10. Вне куба — 400.

**Response:**
```json
{
  "x": 512, "y": 256, "radius": 1, "pixels": 9,
  "wavelengths_nm": [402.6, 407.4, "..."],
  "mean": [0.31, 0.29, "..."],
  "std": [0.02, 0.01, "..."],
  "unit": "reflectance",
  "revision": "18c1f2a3b4c5d6e7.164e0000-18c1f2a3b4c5d6e8.1a3"
}
```

`unit`: `reflectance` (уже поделено на `reflectance scale factor`) или
`counts` у куба без отражения. `revision` — та же, что `hsi.revision` в
`/review`: меняется при перезаписи данных или `.hdr` под тем же именем.
Клиент не показывает спектр, прочитанный из другой ревизии.

### GET `/hsi/{hsi_id}/review`

Как получен куб и проверка каждого этапа (`services/hsi/review.py`).
Сведения берутся из `.hdr`, файла задания сборки и сессии.

```json
{
  "hsi": { "...": "как /info" },
  "sections": [
    { "id": "scan", "title": "Съёмка", "state": "ok",
      "value": "скорость ±5,3 % · без пропусков кадров", "detail": null,
      "facts": [{ "label": "Экспозиция", "value": "190 мс · 6,9 дБ" }] }
  ],
  "ptfe_lines": [[285, 557]],
  "ptfe_spectrum": [0.99, "..."],
  "ptfe_window_nm": [450, 950],
  "session_id": "session_…", "scan_id": "scan_…", "build_job_id": "build_…"
}
```

`hsi.revision` меняется, когда куб или его `.hdr` перезаписаны (пересборка
под тем же именем); по ней клиент сбрасывает точки и кэш спектров.

`id` блоков по порядку: `cube`, `scan`, `sensor`, `dark`, `white`,
`spectral`. `state`: `ok`, `warn`, `bad`, `unknown` (проверить нечем); у
`cube` — `null`. Пороги — в `docs/SCANNER_PIPELINE_RU.md`, раздел «Просмотр
и проверка куба». `ptfe_lines` — полуинтервалы [начало, конец).

### POST `/hsi/{hsi_id}/rgb`

Цветное изображение куба, ответ — PNG (`services/hsi/rgb.py`).

```json
{ "mode": "natural", "brightness": 1.0 }
{ "mode": "wavelengths", "wavelengths_nm": [640, 550, 460], "window_nm": 10, "brightness": 1.0 }
{ "mode": "bands", "r_band": 80, "g_band": 50, "b_band": 20 }
{ "mode": "simplified" }
```

- `natural` — естественный цвет: спектр через кривые CIE 1931 → sRGB,
  идеальный белый отражатель нейтрален.
- `wavelengths` — R, G, B = среднее каналов в окне ±`window_nm`/2 вокруг
  заданных длин волн (без каналов в окне — ближайший). Вне диапазона куба — 400.
- `bands` — R, G, B по индексам каналов.
- `simplified` — старый предпросмотр CSBS без изменений: 500/550/650 нм в
  порядке R/G/B (красный и синий переставлены), одна растяжка min/max.

Кроме `simplified`: куб отражения (`reflectance scale factor` в `.hdr`)
показывается в фиксированной шкале, отражение 1.0 = белый; куб без
отражения — белым становится 99.5-й процентиль каждого канала. `brightness`
(0–16) умножает до кривой sRGB.

### GET `/hsi/rgb-presets`

Пресеты для интерфейса: `natural`, `rgb` (640/550/460), `cir`
(800/650/550, растительность красная), `nir` (950/850/750). У каждого
`label`, `mode`, `wavelengths_nm`, `description`.

`GET /hsi/{hsi_id}/info` отдаёт `reflectance_scale_factor` (null у куба без
отражения).

### GET `/hsi/{hsi_id}/export`

Что можно выгрузить и сколько это весит (`services/hsi/export.py`).

```json
{
  "hsi_id": "rigtest_scan_001",
  "native_format": "envi",
  "cube_sizes": { "envi": 374038190, "tiff": 374038190 },
  "parts": [
    { "id": "raw", "available": true, "size_bytes": 222986568, "files": 1471, "reason": null },
    { "id": "dark", "available": false, "size_bytes": null, "files": 0, "reason": "Куб собран без тёмного кадра" },
    { "id": "report", "available": true, "size_bytes": null, "files": 1, "reason": null }
  ]
}
```

Части: `cube`, `raw`, `dark`, `images`, `report`. `files` — число файлов;
`size_bytes` — `null`, если размер известен только после записи (небольшие
PNG и JSON). Размер куба в другом формате — оценка.

### GET `/hsi/{hsi_id}/export.zip`

Архив, пишется по ходу скачивания.

**Query:** `?parts=cube&parts=raw&parts=report&cube_format=tiff` — `parts`
можно повторять (по умолчанию все), `cube_format`: `tiff`, `envi`, `both`
(по умолчанию — формат сборки).

Ответ `application/zip`, `Content-Disposition: attachment; filename="<id>.zip"`.
Имя не в ASCII (например, кириллица) передаётся как `filename*=UTF-8''…`
с ASCII-заменой в `filename`.
Неизвестная часть — 400; `raw` или `dark`, которых нет, — 409. Состав
архива — в `docs/SCANNER_PIPELINE_RU.md`, раздел «Выгрузка».

---

## 7. Файлы

### GET `/files/recordings`

### GET `/files/hsi`

Собранные кубы. У каждого `modified_at` (ISO 8601, время изменения файла
данных) — «Просмотр» сортирует по нему.

### GET `/files/download?path=...`

Скачивание с проверкой sandbox (только `data/`).

---

## 8. Коды ошибок

| HTTP | Ситуация |
|---|---|
| 400 | Невалидные параметры |
| 404 | Запись / job / файл не найден |
| 409 | Камера занята (идёт запись) |
| 503 | Камера не подключена / build_csi недоступен |
| 500 | Внутренняя ошибка |

---

## 9. OpenAPI

Автогенерация: `http://localhost:8000/docs` (Swagger UI) после запуска FastAPI.

Pydantic-модели — в `shared/schemas/`.

## Темновые токи

`POST /api/v1/dark-current/plan` проверяет диапазоны и возможности подключённой
камеры, возвращая `configurations`, `frames`, `estimated_seconds`,
`estimated_bytes`, `exposures_us` и `gains_db`. Съёмка при планировании не запускается.

`POST /api/v1/dark-current/jobs` принимает тот же запрос и возвращает HTTP 202
с состоянием фонового сбора:

```json
{
  "name": "Основной профиль",
  "mode": "2048x1536@60",
  "exposure_min_us": 1000,
  "exposure_max_us": 100000,
  "exposure_points": 9,
  "gain_min_db": 0,
  "gain_max_db": 20,
  "gain_points": 5,
  "frame_count": 16,
  "pixel_formats": ["mono8", "mono16"],
  "binnings": [
    {"horizontal": 1, "vertical": 1},
    {"horizontal": 2, "vertical": 2}
  ],
  "roi": null
}
```

В интерфейсе «Темновые токи» доступны режимы `2048x1536@60` (по умолчанию)
и `2048x1536@120`. Выбор передаётся без подмены в план и запуск сбора.
Существующие профили и уже запущенные задачи сохраняют исходный режим.
FPS режима задаёт запрошенный верхний предел. Его допустимое значение определяется
после настройки каждой комбинации формата, биннинга, ROI и экспозиции, затем
проверяется чтением из камеры. Предел прежней конфигурации не блокирует план.
При ограничении FPS задача и профиль содержат предупреждение; `frame_rate` в
измерении и `current_configuration` хранит установленную камерой частоту отдельно
от исходного `mode`. Это настройка камеры, а не измеренный FPS доставки кадров.

Сетка экспозиции логарифмическая, Gain — линейная. Число точек каждой оси: 1–65,
при одной точке границы должны совпадать. Усредняются 2–128 кадров на конфигурацию.
Повторяющиеся глубины и биннинги запрещены; максимум 2048 конфигураций в запросе.
Реальный допустимый диапазон определяется камерой. До запуска проверяются
допустимый объём профиля и доступное место на диске.

`GET /api/v1/dark-current/jobs/active` возвращает `{ "job": null }` или активную
задачу. `GET /api/v1/dark-current/jobs/{job_id}` возвращает прогресс, число
завершённых конфигураций, `elapsed_seconds`, оценку `remaining_seconds`, текущую
конфигурацию, предупреждения и ошибку. Статусы: `running`, `cancelling`,
`completed`, `cancelled`, `failed`. `POST /jobs/{job_id}/cancel` запрашивает отмену;
профиль доступен только после успешного завершения. `profile_id` связывает
завершённую задачу с сохранённым профилем.

`GET /api/v1/dark-current/profiles` возвращает `{ "profiles": [...] }`.
`PATCH /profiles/{profile_id}` с `{ "name": "Новое название" }` переименовывает
профиль; `DELETE /profiles/{profile_id}` удаляет его (HTTP 204).

В `POST /api/v1/hsi/build` поле `dark_current_profile` задаёт ID профиля и
взаимоисключается с `dark_current_path`. Параметры записи выбирают точную карту
или интерполяцию соседних карт внутри измеренного диапазона. Профиль требует
совпадения камеры, режима/FPS, глубины сигнала, биннинга и ROI. Неполные сведения
о записи и выход за диапазон вызывают ошибку сборки. Метаданные результата
содержат происхождение коррекции в `dark_current`.

`CameraStatus.dark_current_active` сообщает занятость камеры сбором темновых
токов. Изменение настроек, подключение/отключение, Preview, запись и измерение
спектральной калибровки во время сбора возвращают конфликт HTTP 409.

Подробности и температурные ограничения: [DARK_CURRENT.md](DARK_CURRENT.md).


## ZIFON YT-2000

`GET /api/v1/zifon/ports` lists local Serial ports (`device`, `description`,
`serial_number`). `GET /api/v1/zifon/status` distinguishes the USB connection
from fresh head feedback. Unknown angles/speeds are null; `age_ms` and `fresh`
are based on head feedback, not merely a successful HTTP request.

| Method and path | JSON body / behavior |
|---|---|
| POST `/api/v1/zifon/connect` | `{ "port": "/dev/cu.usbserial-110" }`; 202, asynchronous firmware identification |
| POST `/api/v1/zifon/disconnect` | Stop active motion and wait; 409 if stop cannot be confirmed |
| POST `/api/v1/zifon/move` | `{ "direction": "left", "seconds": 1 }`; left/right/up/down, integer 1–5, 202 queued; up/down requires vertical capability |
| POST `/api/v1/zifon/speed` | `{ "axis": "H", "value": 1 }`; H/V, integer 1–8, 202 queued |
| POST `/api/v1/zifon/points/{point}` | `{ "action": "set" }` or `{ "action": "goto" }`; point A/B; requires points capability and LIVE, 202 queued; goto requires a saved point |
| POST `/api/v1/zifon/stop` | Cancel queued action or request confirmed stop |
| POST `/api/v1/zifon/head-off-confirmed` | Operator must physically turn head power OFF first; acknowledge a fault |

Status includes `connected`, `port`, `phase`, `operation`, `h`, `v`,
`h_raw`, `v_raw`, `h_speed`, `v_speed`, `age_ms`, `fresh`, `head_connected`,
`stable_probe`, `max_gap_ms`, `can_control`, `may_be_moving`, `fault`, `error`,
`last_result` and `last_operation` (kind, value and firmware result fields).
Fresh means age ≤200 ms at the API response. Configuration/action conflicts
return 409; invalid ports or argument ranges return 422. No arbitrary Serial
command endpoint is exposed. See [hardware limits and usage](ZIFON.md).

Поля статуса ZIFON: `control_mode` (`live`/`legacy`) сообщает выбранный режим
прошивки; `command_queue_ms` — ожидание последней команды в сервисе до её
обработки, не полная задержка физического привода. В `live` опрос непрерывный,
готовность поддерживается свежей квалифицированной телеметрией прошивки.

Zyfon status also includes `firmware_version`, `capabilities` (`vertical`,
`points`, `experimental`) and `points` (`A`/`B`, null or `h`, `v`, `h_raw`,
`v_raw`). Capabilities come from CAPS, never the version string alone. Old
firmware rejects unsupported actions with 409 before any Serial action is
sent. A/B coordinates are session-only and cleared on disconnect. Saving
requires fresh qualified feedback; the head has no separate radio write
acknowledgement. Goto success requires `reached=1` and `stop_confirmed=1`;
a stationary head away from the target is not success. See
[experimental firmware protocol and limits](../firmware/README.md).


Прошивка v4.9 добавляет в статус Zyfon возможности `vertical_poll` и
`link_diag`. В `feedback_count` передаётся число состояний за сеанс LIVE,
в `max_gap_ms` — максимальная пауза между ними, в `radio_gap_count` — число
пауз ≥200 мс. При отсутствии ответов максимальная измеренная пауза ещё
не определена, даже если счётчик прошивки равен нулю. Старые прошивки
совместимы; новые счётчики у них могут отсутствовать/null.

`last_operation.result` для HEAD в v4.9 включает `elapsed_ms`, `feedback`,
`max_gap_ms`, `queries`, `motion_packets`. Эти же данные пишутся в журнал
сервиса. HEAD UP/DOWN теперь чередуют ручное удержание и запрос положения35;
защитные пороги остановки и запрет автоматического возобновления сохранены.

## Синхронная запись с Zyfon

`POST /api/v1/recording/start` принимает дополнительное поле:

```json
{"exposure_us":15000,"recording_format":"raw","max_duration_s":null,
 "zifon_scan":{"direction":"right","speed":3,"angle_deg":60}}
```

Параметры камеры/калибровки прежние. Синхронный режим поддерживает RAW, MKV и AVI и требует отсутствия
таймера и прошивки с `scan=1`. Скорость — строгое целое 1–8, угол — конечное
число 0,5–180 с шагом 0,1°. Ошибки параметров/пересечение 0/360 — 422;
неподдерживаемая прошивка, занятость или неготовность — 409 до начала записи.
Ответ 202 и последующие статусы содержат `zifon_scan`: phase, result,
requested_deg, progress_deg, origin_h, current_h, speed, stop_confirmed,
motion_start_ns/motion_end_ns и telemetry_path. result: completed/cancelled/failed;
phase также содержит preparing/setting_speed/moving/stopping/saving.
Обычный `POST /recording/{recording_id}/stop` останавливает обе части операции;
ручной `/zifon/stop` отменяет и подготовку записи. Состояние head `reserved_by`
показывает владельца; `can_control=false` блокирует ручные команды, тогда как
`control_ready` описывает техническую готовность без учёта резервирования.
Новые подключения не могут сбросить резервирование ещё завершающейся съёмки.

Вся координация выполняется сервером. RAW, MKV и AVI сохраняются полностью. Временной
интервал в capture_settings применяется при сборке. Неопределённость границ
телеметрии и отсутствие аппаратного триггера сохраняются. Подробнее:
[Съёмка с Zyfon](ZIFON.md#съёмка-с-zyfon).

### Автоподбор Exposure/Gain

- `POST /api/v1/exposure-scan/start` → 202: `scan` (сохранённый `center_h`,
  `angle_deg`, рабочая `speed`, `direction=right`), `mode`, `pixel_format`,
  `binning`, необязательный аппаратный `roi`, `exposure_us`, `gain_db`,
  спектральные `y_start`/`y_end` в координатах выходного кадра,
  необязательный `max_exposure_us` (по умолчанию 500000, не более 500000 мкс;
  null сохраняет этот жёсткий предел), предпочитаемые `gain_min_db` (0) и
  `gain_max_db` (20). Границы Gain обязательны для всех автоматических
  настроек; если диапазон не пересекается с камерой, ответ 422.
  Измерительные движения всегда H6,
  вправо/влево/вправо, независимо от рабочей скорости съёмки.
- `GET /api/v1/exposure-scan/status` → текущая/последняя задача либо null:
  `job_id`, `status`, `phase`, `pass_index`, `direction`, `progress_deg`,
  снимок `request`, `original`, `recommended`, `verified`, `restored`,
  `passes` со статистикой, `warnings`, `error`, `report_path`.
  Также `target_fraction=0.85`, `exposure_cap_us`,
  `coverage_exposure_cap_us` и `head_actions` с результатами/повторами SCAN.
  Критерий `brightness_method=roi_absolute_max` (или `dark_corrected_roi_absolute_max`
  с темновым профилем); `passes` содержат
  `peak_fraction`, `near_clipped_pixels`, `clipped`, `frame_rate`.
  `bright`/`bright_fraction` в новых отчётах также обозначают абсолютный максимум.
  `recommended_pass_index` указывает выбранный измеренный проход,
  `fallback_used` — выбор более раннего прохода.
- `POST /api/v1/exposure-scan/cancel` → отмена всей активной задачи.
- `POST /api/v1/exposure-scan/{job_id}/restore` → вернуть исходные E/G
  последней задачи на той же камере, когда она свободна.

`camera/status.exposure_scan_active` обозначает резервирование камеры.
Конфликты операций дают 409, неверные параметры — 422. Результат
`completed, verified=false` означает три выполненных прохода без достижения
целевой яркости. `recommended` всегда относится к фактически измеренной
паре выбранного безопасного прохода; после отмены используйте `restored` и `original`,
а не рекомендацию. Поведение и ограничения: [ZIFON.md](ZIFON.md#быстрое-сканирование-exposure-и-gain).

Предел экспозиции половиной периода FPS больше не применяется. Вместо него
используются жёсткий потолок 500000 мкс, предел камеры, меньший явный предел
запроса и бюджет нескольких кадров
по измеренному времени движения H6 (бюджет экспозиции — 1/8 времени первого
прохода, с учётом нижней границы камеры и профиля). При длинной экспозиции реальный FPS
может быть ниже выбранного. Целевой диапазон абсолютного максимума ROI — 80–90%.
Любой пиксель ≥99% шкалы запрещает принимать проход, независимо от доли
насыщения. Процентили не используются для управления. При насыщении
Exposure уменьшается, при достижении её минимума уменьшается Gain;
при насыщении Gain не повышается. Неприемлемый третий
проход не становится рекомендацией; при отсутствии безопасной пары статус
failed, recommended=null, исходные настройки восстанавливаются.
Для SCAN допустим один повтор потерянного старта только после подтверждения
остановки, нулевого перемещения и свежей проверки связи; результат содержит
`startup_retries=1` и `failed_start`. После начавшегося движения повторы запрещены.

### Передача камеры из Preview быстрому сканированию

Начиная с 0.3.13 `POST /api/v1/exposure-scan/start` ожидает освобождения
кратковременной резервации обычного запроса камеры (до 5 с ожидания),
не блокируя поток SDK. Это устраняет ложную занятость при одновременном
завершении Preview. Активная запись, другой скан и сбор темнового тока
по-прежнему блокируют запуск. При незавершившейся резервации возвращается 409.

### Темновой профиль в «Съёмке»

`POST /api/v1/camera/preview/start` принимает `dark_current_profile: string | null`.
Null отключает коррекцию. В `frame_stats` WebSocket добавляется `dark_current`
с полями `profile_id`, `applied`, `error`. При ошибке карты Preview остаётся исходным.
С совместимой картой min/max вычисляются после вычитания в native float32,
с отсечением отрицательных значений к нулю. Эти значения могут быть дробными.
Дополнительно передаются `raw_max` и `raw_near_clipped_pixels` исходной области Y.
Насыщение исходного сигнала (>=99% шкалы) отображается отдельно: коррекция
не восстанавливает данные, потерянные при насыщении сенсора.

`POST /api/v1/exposure-scan/start` также принимает `dark_current_profile`.
Null/отсутствие поля сохраняет подбор по исходным кадрам. При выборе профиля
все три прохода используют вычтенный сигнал для максимума ROI и цели 85%.
Для каждого прохода карта выбирается заново по фактическим Exposure/Gain.
Поиск ограничен пересечением диапазона профиля для данной геометрии,
предпочитаемого Gain, пределов камеры и лимита Exposure 500000 мкс.
Отчёты содержат `brightness_method: "dark_corrected_roi_absolute_max"`,
`dark_current_ranges`, а в каждом проходе — `dark_current` с происхождением
интерполяции, `raw_maximum`, `raw_near_clipped_pixels` и `raw_near_clipped_fraction`.
Насыщение исходных пикселей блокирует безопасную рекомендацию даже после вычитания.
Ошибка карты прерывает подбор с восстановлением камеры, без перехода к исходным
измерениям. Несовместимая геометрия/диапазон выявляется до движения головки.

Native кадры, калибровочные измерения и RAW-запись остаются исходными;
выбор не входит в RecordingConfig. Совместимость и интерполяция проверяются
тем же хранилищем, что при сборке HSI.


Переходы POST `/api/v1/zifon/position` к левому краю, центру и правому краю
всегда выполняются на H6. Поле speed необязательно; значения старых клиентов
принимаются, но не меняют скорость позиционирования. Рабочая скорость
съёмки задаётся независимо в zifon_scan.speed.
При отказе быстрого сканирования по покрытию угла поле failed_pass содержит
статистику отклонённого прохода, его настройки, начальный/конечный угол и предел
coverage_limit_deg. Рекомендация при таком отказе не формируется.

Для съёмки AVI с Zyfon поддерживаются Mono8 (H.264) и Mono16 (FFV1). Создаётся `.avi.frames` с временными метками; при сборке выбирается сам AVI. Ограничение длительности при проходе по углу по-прежнему запрещено.


## Wi-Fi Raspberry: `/settings/network`

Опциональная системная служба NetworkManager, не требуется для desktop.

- `GET /settings/network`: режим, адреса, сохранённые общие сети, состояние точки
  и неподтверждённого переключения. Без установленного helper: `available=false`.
- `PUT /settings/network/hotspot`: `{ "ssid": "CSBS", "password": "…" }` — сохранить
  точку без включения. WPA2/RSN, пароль 8–63 печатных ASCII-символа, имя до 32 байт.
  Пароль в ответ не включается. Изменение активной точки заблокировано.
- `POST /settings/network/switch`: `{ "mode": "hotspot" }` либо
  `{ "mode": "client", "profile_uuid": "UUID сохранённой Wi-Fi-сети" }`. Ответ 202,
  активация через 5 с, возврат прежнего профиля через 180 с без подтверждения.
- `POST /settings/network/confirm`: `{ "transaction_id": "…" }`. Принимается только
  для активированного целевого профиля с IP и неистёкшим сроком подтверждения.
  Сохраняет выбор для следующего включения.
- `POST /settings/network/cancel`: тот же ID; отложенный возврат прежнего профиля.

Мутации проверяют Origin/Host браузера. Настройка и переключение возвращают 409
при активной съёмке/движении/неподтверждённой остановке; запуск новой записи или
движения заблокирован до завершения сетевого переключения. Остановка не блокируется.
Чтение и управление паролями общей сети, изменение Ethernet, произвольный запуск
команд и произвольные пути через API не доступны.
