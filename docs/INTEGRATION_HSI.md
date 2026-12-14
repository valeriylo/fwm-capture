# Локальная обработка HSI

Рабочий путь CSBS реализован в проекте и не требует fw_monitor_hs:

| Модуль | Назначение |
|---|---|
| services/hsi/builder.py | JSON/TOML-параметры, кадры/видео, ориентация, ROI, поворот, сборка push-broom |
| services/hsi/cube.py | Контейнер HsiCube в порядке (lines, samples, bands) |
| services/hsi/formats.py | TIFF и ENVI, метаданные и спектральная шкала |
| services/hsi/color.py | Совместимый упрощённый RGB-просмотр |
| services/hsi/service.py | Задания API, темновая коррекция, сохранение результата |

## Зависимости

    pip install -r requirements.txt -r requirements-dev.txt

Для HSI используются NumPy, OpenCV, tifffile, Pillow и небольшой TOML-парсер.
PyTorch, LLVM/Numba, SciPy, Rasterio/GDAL, Panel, Bokeh и внешний HSI wheel
не используются. Упаковка macOS выполняется в отдельном чистом окружении;
см. [MACOS_APP.md](MACOS_APP.md).

## Сборка и форматы

    from services.hsi.builder import build_cube, load_build_metadata
    from services.hsi.formats import load_cube, save_cube

    params = load_build_metadata("data/recordings/scan_001_build_params.json")
    cube = build_cube("data/recordings/scan_001.avi", "video", params)
    data_path, hdr_path = save_cube("data/hsi/scan_001.tiff", cube)
    reloaded = load_cube(data_path)

Для PNG-последовательности передайте папку scan_001_frames и тип images.
Значения Mono8/Mono16 сохраняются; видеозапись CSBS с упакованным Mono16
распознаётся по метаданным записи. Для FFV1 MKV передайте путь к `.mkv` и тип
`video`. Сборщик читает исходные 8- или 16-битные монохромные кадры напрямую.
Для записи Zyfon рядом также нужен файл `.mkv.frames` или `.avi.frames` с метками кадров. AVI Zyfon в 8 и 16 бит читается напрямую; кадры вне интервала движения исключаются.
Ориентация и ROI сохраняют геометрию
прежней сборки: при h кадр транспонируется; затем ROI [X, Y] выбирает
пространственные точки и спектральные каналы. При v транспонирования нет.

TIFF записывается с отдельными плоскостями каналов, ENVI — BIP little-endian
в паре .dat + .hdr. Чтение ENVI поддерживает BSQ/BIL/BIP, обе endian и
header offset. Существующие TIFF, .hdr, _metadata.hdr и _metadata.json
читаются без конвертации исходных файлов.

Если ROI выбирает поддиапазон внутри калиброванной полосы, шкала длин волн
обрезается вместе с ним. При переносе полосы с тем же числом каналов шкала
остаётся прежней. Несогласованные размеры и параметры вызывают явную ошибку.

## Совместимость и границы

Backend по умолчанию — native; старые значения fw_monitor_hs и fw-monitor
принимаются как его псевдонимы. mock сохранён для разработки интерфейса.
API и JSON метаданных записей не изменены.

Упрощённый RGB сохраняет прежний выбор полос от 500/550/650 нм, порядок
каналов и общую нормализацию яркости. Это трёхполосный просмотр; CIE-синтез
в данной замене не добавляется. Постоянный сигнал возвращает чёрное изображение.
Параметр flip_wavelengths сохраняется как метаданные без перестановки каналов,
как в прежнем сборщике.

Текущий интерфейс использует push-broom без GPS. UAV/GPS, snapshot и ненулевая
дисторсия неизвестной модели явно отклоняются. Профиль default остаётся
шаблоном, для измерений нужна калибровка конкретной установки.
Большие кубы всё ещё собираются в памяти; переход к обработке с диска
и управление отменой задач в эту замену зависимостей не входят.
