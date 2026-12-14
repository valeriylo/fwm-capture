# Быстрое сканирование Exposure/Gain — 2026-11-02

Реализованы три измерительных прохода H6: вправо, влево, вправо, с одним
первоначальным выходом на левый край. Измерения выполняются до JPEG;
создаётся JSON со статистикой, без производственных RAW/видеозаписей.
Подбор требует сохранённого центра. Обычная съёмка остаётся проходом
вправо с предварительным возвратом влево на H6.

Выполнено 222 проверки:

```sh
.venv/bin/python -m pytest tests/test_exposure_scan.py tests/test_zifon_scan.py tests/test_zifon.py tests/test_zifon_extended.py tests/test_recording_frontend.py tests/test_recording_diagnostics.py tests/test_preview.py tests/test_dark_current_acquisition.py tests/test_dark_current_api.py tests/test_calibration_preview.py tests/test_desktop.py -q
```

После последнего уточнения завершения desktop-приложения отдельно:
`tests/test_desktop.py tests/test_exposure_scan.py` — 42 passed.
TypeScript `tsc -b frontend --pretty false`, oxlint для изменённых файлов
клиента и `git diff --check` — без ошибок. Предупреждение Starlette об
установленной версии httpx не связано с изменениями.

Новые проверки используют синтетические исходные кадры и эмулятор
Serial-прошивки, без подключения физического оборудования:

- порядок H6 и направлений без промежуточных холостых возвратов;
- применение фактически измеренной пары третьего прохода и возврат исходной;
- распознавание плато 65520 в Mono16 и узкого яркого спектрального канала;
- исключение одиночного горячего пикселя и пикселей вне выбранных Y;
- пределы камеры, частоты и пользовательский предел экспозиции;
- отмена всей задачи через её Stop и отдельный Stop головки;
- отмена во время восстановления, включая согласованность отчёта;
- отказ подтверждения скорости, остановка при пропадании кадров;
- блокировка ручных операций камеры/головки, калибровки и тёмного тока;
- неверная геометрия/ROI, API запуска, статуса, отмены и восстановления;
- UI-параметры запроса, блокировки, Stop, заполнение E/G и сохранение
  последующих ручных изменений при повторных опросах статуса.

Визуально проверен источник интерфейса через Vite на обычной и узкой
ширине. Скриншоты: [desktop.png](desktop.png), [narrow.png](narrow.png).
При узкой ширине CSS 325 px горизонтального переполнения не было.
На скриншотах кнопка ожидает центр кадра; реальный измерительный проход
не запускался. Приложение запущено через `desktop.main --dev`, без сборки;
камера 02524135 и ESP32 /dev/cu.usbserial-110 подключены. Центр не задан.

Экспозиционная эвристика, покрытие сцены на реальной H6, механическая
остановка, качество ГСИ и смаз на рабочей скорости требуют пользовательской
проверки. Это программные замеры по дискретным кадрам и телеметрии,
не аппаратная синхронизация и не радиометрическая калибровка.

Файлы этой доработки: services/capture/exposure_scan.py,
services/capture/exposure_meter.py, services/capture/preview.py,
services/capture/service.py, shared/schemas/exposure_scan.py,
shared/schemas/camera.py, services/web_api/routers/exposure_scan.py,
services/web_api/app.py, desktop/runtime.py, frontend/src/pages/CapturePage.tsx,
frontend/src/api/client.ts, frontend/src/types/api.ts,
tests/test_exposure_scan.py, tests/frontend/recording_diagnostics.cjs,
docs/ZIFON.md, docs/API.md и этот каталог проверки.
