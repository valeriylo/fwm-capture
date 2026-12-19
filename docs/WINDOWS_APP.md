# CSBS для Windows x64

## Сканирование со слайдером в 0.4.3

Версия **0.4.3** собирается на Windows-раннере GitHub Actions (PyInstaller,
Inno Setup, встроенная самопроверка). API, `packaging/windows.spec`,
`scripts/build_windows.ps1` и CI читают версию из `shared/version.py`.
Тег `windows-v0.4.3` запускает сборку, только если его номер совпадает
с `APP_VERSION`.

В 0.4.3 запись 16-битного AVI и перекодирование после записи больше не
открывают окно консоли. Точки A и B называются «Начало» и «Конец».
Слайдер переподключается по серийному номеру мотора, даже если сменился
его Bluetooth-адрес. Экспозиция превью на шаге фокуса по умолчанию 100 мс.

После обновления подтвердите или заново задайте начало и конец съёмки
и повторите автонастройку. Один замер даёт четыре варианта экспозиции и скорости.
Перед началом движения программа проверяет частоту камеры и передаёт слайдеру
скорость выбранного плана. Во время прохода положение каретки видно на превью.

В 0.4.0 самопроверка останавливалась при чтении профиля с кириллицей через
системную кодировку Windows. Начиная с 0.4.1 профили читаются в UTF-8.
В 0.4.2 исправлена ошибка компиляции установщика Inno Setup. Лазерная
калибровка работает без SciPy, а самопроверка EXE восстанавливает положение
линии 532 нм на синтетическом кадре.

Изменения для Windows:

- Bluetooth LE для слайдера YC Onion: в пакет входят bleak 3.0.2 и модули WinRT
  (`winrt-*` 3.2.1). bleak выбирает WinRT-бэкенд во время работы, поэтому модули
  указаны в spec явно, а скрипт сборки проверяет их наличие.
- Поток локального API входит в многопоточный COM-режим (MTA): WinRT-бэкенд bleak
  без цикла сообщений Windows работает только в нём.
- В комплект входит профиль слайдера `CE5FB902E1A4F7.json` с шагом квадратного
  пикселя и поправкой скорости. При первом запуске он копируется в
  `%LOCALAPPDATA%\CSBS\calibration\stage`. Профиль, измеренный на этой машине,
  не заменяется.
- На Windows окно открывается развёрнутым: на ноутбуке 15,6" 1920×1080 с масштабом
  125 % рабочая область около 1536×824, и окно 1280×850 уходило под панель задач.
- Самопроверка дополнительно импортирует Bluetooth-стек, проверяет COM-режим
  потока API, API слайдера (без поиска и подключения), сессий скана и наличие
  профиля слайдера. Слайдер не двигается, камера не открывается.

На целевом ноутбуке нужны: драйвер IC4 GenTL для камеры, WebView2 Runtime
(в Windows 11 уже есть; установщик проверяет версию), включённый Bluetooth.
Установщик не подписан, SmartScreen показывает предупреждение.

## 0.3.21: кросс-упаковка с macOS

Версия **0.3.21**. Установщик:
`dist/windows-portable-0.3.21/CSBS-0.3.21-Windows-x64-Setup.exe`,
Контрольные суммы находятся в `SHA256SUMS` рядом с установщиком.
Он включает Python, приложение, Windows-библиотеки и офлайн-установщик WebView2.
Переносимый ZIP: `dist/windows-portable-0.3.21/CSBS-0.3.21-Windows-x64-portable.zip`,
Встроены исправление запуска AVI и запись Mono8 в H.264.

Пакет создан на macOS. Проверены 36 wheels, 79 PE-файлов, статические DLL-импорты,
контрольные суммы, ZIP и CRC NSIS. Пройдено 203 профильных теста; сборка React проверена.
Запуск и установка на Windows ещё не проверены; установщик CSBS не подписан.
`dist/windows-portable-0.3.21/windows-build-report.json` содержит результаты проверки бинарных зависимостей.
Нативный вариант PyInstaller следует собирать на Windows по рецепту ниже.

В 0.3.18 исправлен ложный обрыв быстрого сканирования с темновым профилем;
бюджет экспозиции даёт больший запас для покрытия угла. Переходы по трём
линиям схемы Zyfon всегда идут на H6, независимо от скорости рабочего прохода.
В 0.3.17 исправлена блокировка темнового сбора по FPS прежней конфигурации.
60/120 FPS задают запрошенный верхний предел. Допустимая частота читается после
настройки каждого формата, биннинга, ROI и экспозиции, затем проверяется чтением
из камеры. Установленная частота сохраняется в профиле; её ограничение
сопровождается предупреждением. Ошибка записи FPS больше не подавляется.
В 0.3.15 темновая коррекция применяется к Preview, измерениям ROI и
автоподбору Exposure/Gain. Подбор ограничен диапазоном профиля, а насыщение
исходного сенсорного сигнала сохраняется как запрещающий признак.
В 0.3.14 добавлены выбор темнового профиля и режим съёмки 40 FPS.
В 0.3.13 исправлено ожидание камеры перед быстрым сканированием.
В 0.3.12 зеркально изменены ручные направления и схема Zyfon. Автоматические
проходы сохранены. Включены управление Zyfon, синхронизированный проход, автоподбор камеры и
обновлённые панели съёмки, темновых токов и калибровки.

Начиная с версии 0.3.4 запись использует непрерывный **IC4 QueueSink**, ограниченный
пул буферов и отдельный поток IO. **RAW 8/16 бит** выбран в интерфейсе по умолчанию;
AVI остаётся доступен. RAW сохраняет исходные пиксели без MJPEG/FFV1 и промежуточных
PNG; сборка HSI читает `.raw` непосредственно с калибровкой и тёмным током.
Диагностика показывает раздельные FPS доставки/записи, readback частоты,
очередь, пропуски, ошибки передачи и write/drain/close.
[Определения и ограничения замеров](CAMERA_PERFORMANCE.md).
Реальный прирост FPS с камерой на Windows пока не измерен.

В версии 0.3.5 расчёт калибровки допускает монотонную нелинейную шкалу λ(Y)
и по умолчанию учитывает первую производную после мягкого сглаживания.
В «Настройках расчёта» доступны линейный режим и отключение производной;
в диагностике — графики и относительная ошибка. Выходные длины волн равномерны,
а строки Y могут иметь неравномерный шаг. Сетка сохраняется в профиле и метаданных
записи, используется при сборке RAW8/16 в куб. Недостаток спектральных особенностей
отмечается предупреждением. Ранее сохранённые профили автоматически не пересчитываются.

В версии 0.3.6 добавлены **Темновые токи**: многоконфигурационный сбор
усреднённых native-карт, диапазоны экспозиции/Gain, прогресс/ETA, отмена и
сохранённые профили. В **Сборке HSI** профиль подбирается по параметрам
записи; несовпадающие камера, режим/FPS, глубина, биннинг, ROI и значения
вне измеренного диапазона отклоняются. Между измерениями используется
интерполяция. Температурная компенсация не выполняется;
[подробности](DARK_CURRENT.md). Вычитание использует временный буфер
до 16 МиБ. Реальный сбор профиля на Windows пока не проверен.

В версии 0.3.8 добавлены стандартные калибровки 1×1/2×2, импорт готовых
device_params JSON, сохранение параметров вкладок в текущем сеансе и
выбор папки для новых записей и сборок в **Настройках**. Путь сохраняется
после перезапуска в `%LOCALAPPDATA%\CSBS\output-settings.json`; существующие
файлы не перемещаются.

## Сборочная машина

Нужны Windows 10/11 x64, Python 3.10 x64, Node.js с npm и Inno Setup 6.3+ для создания
установщика. Скрипт устанавливает зависимости в отдельное окружение из
`requirements-windows.txt`, собирает React и упаковывает Python, локальный API,
HSI-обработку, FFmpeg, IC4 SDK и компоненты pywebview.

Из корня исходного проекта в PowerShell:

```powershell
.\scripts\build_windows.ps1 -PythonExe python
```

Без `-Version` версия берётся из `shared/version.py`.

При необходимости укажите пути явно:

```powershell
.\scripts\build_windows.ps1 `
  -PythonExe "C:\Python310\python.exe" `
  -Version 0.4.2 `
  -OutputDir "dist\windows" `
  -IsccPath "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" `
  -WebView2Installer "C:\Installers\MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
```

`-WebView2Installer` принимает заранее полученный официальный **Evergreen
Standalone Installer x64**, позволяющий установить WebView2 без сети.
Установщик runtime запускается при отсутствии WebView2. Без этого параметра
WebView2 нужно предварительно установить на целевой машине. Сам браузер Edge
не заменяет runtime; варианты распространения описаны у
[Microsoft](https://learn.microsoft.com/en-us/microsoft-edge/webview2/concepts/distribution).
Для этой сборки требуется .NET Framework 4.6.2 или новее; установщик проверяет
его наличие. WebView2 должен иметь версию 86 или новее.
Для Windows pywebview использует pythonnet и .NET; см.
[требования pywebview](https://pywebview.flowrl.com/guide/installation.html).

`-SkipInstaller` создаёт только папку приложения и ZIP. `-SkipSelfTest`
явно пропускает встроенную проверку; такую сборку нельзя считать проверенной.
Для версии 0.4.2 скрипт создаёт следующие файлы

```text
dist/windows/CSBS/CSBS.exe
dist/windows/CSBS-Windows-x64.zip
dist/windows/CSBS-0.4.2-Windows-x64-Setup.exe
dist/windows/self-test-report.json
dist/windows/build-manifest.json
```

Переносимый вариант требует всей папки `CSBS`, включая `_internal`; один
`CSBS.exe` без соседних файлов не является автономным приложением.
Manifest фиксирует выполненные проверки и контрольные суммы результатов.
Подпись Authenticode в этом процессе не настраивается.

## Упаковка Windows runtime с macOS

Альтернативный путь использует официальный Windows x64 embeddable Python
3.10 и совместимые Windows wheels. Это отдельная структура приложения,
без PyInstaller `_internal`:

```bash
.venv/bin/python scripts/build_windows_portable.py \
  --wheel-dir build/windows-portable/wheels \
  --cache-dir build/windows-portable/downloads \
  --stage dist/windows-portable-0.3.21/CSBS
```

Каталог содержит `runtime`, `site-packages`, `app`, лицензии,
`build-manifest.json` и `SHA256SUMS`. Для запуска нужны все эти файлы.
Launcher и установщик NSIS используют включённый Windows Python.
После подготовки runtime нужны NSIS и его стандартные include/plugins.
При локальной установке компилятора задайте `NSISDIR` на его `share/nsis`
и добавьте каталог `bin` с `makensis` в `PATH`. На macOS рецепт упаковки:

```bash
.venv/bin/python scripts/windows_icon.py
cp build/windows/CSBS.ico dist/windows-portable-0.3.21/CSBS/CSBS.ico
makensis -DStageDir="$(pwd)/dist/windows-portable-0.3.21/CSBS" -DAppVersion=0.3.21 \
  packaging/windows-portable-launcher.nsi
.venv/bin/python scripts/build_windows_portable.py \
  --stage dist/windows-portable-0.3.21/CSBS --finalize
.venv/bin/python scripts/windows_uninstall_manifest.py dist/windows-portable-0.3.21/CSBS \
  build/windows-portable/uninstall-files-0.3.21.nsh
makensis -DStageDir="$(pwd)/dist/windows-portable-0.3.21/CSBS" -DAppVersion=0.3.21 \
  -DOutputFile="$(pwd)/dist/windows-portable-0.3.21/CSBS-0.3.21-Windows-x64-Setup.exe" \
  -DUninstallManifest="$(pwd)/build/windows-portable/uninstall-files-0.3.21.nsh" \
  packaging/windows-portable-installer.nsi
.venv/bin/python -m zipfile -c dist/windows-portable-0.3.21/CSBS-0.3.21-Windows-x64-portable.zip \
  dist/windows-portable-0.3.21/CSBS
```

Для включения заранее полученного официального офлайн-установщика WebView2
в команду компиляции Setup добавьте `-DWebView2Installer=/absolute/path/installer.exe`.
При запуске `makensis` на Windows вместо `-D` используется `/D`.
После упаковки ожидаются отдельные результаты:

```text
dist/windows-portable-0.3.21/CSBS/CSBS.exe
dist/windows-portable-0.3.21/CSBS-0.3.21-Windows-x64-portable.zip
dist/windows-portable-0.3.21/CSBS-0.3.21-Windows-x64-Setup.exe
```

Проверка PE-зависимостей без запуска Windows:

```bash
.venv/bin/python scripts/audit_windows_bundle.py dist/windows-portable-0.3.21/CSBS \
  --report build/windows-portable/pe-audit.json
```

Контрольные суммы и структура пакета могут быть проверены на macOS;
исполнение Windows DLL, WebView2 и IC4 проверяется на Windows. Этот пакет
не получает успешный Windows self-test только на основании сборки на macOS.
Нативный PowerShell-путь выше позволяет дополнительно собрать и проверить
вариант PyInstaller/Inno Setup на Windows-хосте.

## Установка и пользовательские данные

Установщик рассчитан на текущего пользователя и размещает программу в
`%LOCALAPPDATA%\Programs\CSBS`. Данные хранятся отдельно в
`%LOCALAPPDATA%\CSBS`: `recordings`, `hsi`, `exports`, `calibration`, `jobs`,
`logs` и данные WebView. Импортированные эталоны находятся в
`calibration\reference_objects`. Обновление и удаление программы сохраняют
этот каталог. Старые записи рабочего проекта автоматически не перемещаются.
Названия и исключения встроенных эталонов хранятся в
`calibration\.reference-overrides.json`. Переименование и удаление доступны
на вкладке **Калибровка**; удаление не затрагивает записи и готовые кубы.
Базовый профиль защищён, удаление профилей блокируется во время записи/сборки.

Python и Node.js пользователю готовой сборки устанавливать не требуется.
Интерфейс открывается в обычном окне, API слушает только `127.0.0.1`.
Для съёмки требуется отдельно установленный совместимый **IC4 GenTL driver**
для используемой камеры. IC4 Python SDK включается в приложение, системный
драйвер USB3 Vision в установщик CSBS не включается. Требование драйвера
подтверждено в [руководстве The Imaging Source](https://www.theimagingsource.com/en-us/documentation/ic4python/technical-distributing.html).
Установка системного драйвера может требовать прав администратора.
OpenCV и IC4 используют системные компоненты Media Foundation. Для редакций
Windows N требуется [Media Feature Pack](https://support.microsoft.com/en-us/windows/experience/platform-variants/media-feature-pack-for-windows-n).
NSIS Setup проверяет наличие `mf.dll`, `mfplat.dll` и `mfreadwrite.dll`.

## Проверка перед распространением

PowerShell-скрипт по умолчанию запускает встроенную проверку. Упаковка с macOS
не запускает Windows EXE. Проверку установленного приложения можно выполнить
на Windows в отдельном каталоге данных:

```powershell
$checkRoot = Join-Path $env:TEMP ("csbs-check-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $checkRoot | Out-Null
$application = Join-Path $env:LOCALAPPDATA 'Programs\CSBS\CSBS.exe'
$process = Start-Process -FilePath $application `
  -ArgumentList @('--data-dir', ('"' + (Join-Path $checkRoot 'data') + '"'), `
                  '--self-test', ('"' + (Join-Path $checkRoot 'report.json') + '"')) `
  -PassThru -Wait
$process.ExitCode
Get-Content (Join-Path $checkRoot 'report.json')
```

На Windows проверка инициализирует IC4, получает версию SDK и перечисляет
устройства. Ноль устройств допустим: камера не открывается и съёмка не
запускается. Используется [официальный API IC4](https://www.theimagingsource.com/en-us/documentation/ic4python/api-reference.html).
Также проверяются FFmpeg и точность Mono16, TIFF/ENVI, RGB, синтетическая
калибровка, JSON-импорт, сохранение после повторного создания сервиса, API
и доставка frontend. Отчёт содержит список фактически загруженных DLL;
Windows-проверка не запрещает внешние DLL системных камерных драйверов.

`ok: true` подтверждает эти программные проверки. Отдельно нужно проверить
на целевой Windows-машине установку и удаление EXE, появление окна WebView2,
JSON-диалог, импорт и сохранение эталона после полного перезапуска, сохранение
данных при обновлении, блокировку второго экземпляра и завершение записи
при выходе. Физическая проверка камеры включает Preview, Mono8/Mono16,
биннинг, ROI, запись и последующую сборку куба.

## Сборка в GitHub Actions

Workflow `.github/workflows/build-windows.yml` запускается тегом `windows-vX.Y.Z`
(версия из тега должна совпадать с `shared/version.py`) или вручную через
`workflow_dispatch`. Ручной запуск доступен, только если workflow есть в ветке
по умолчанию репозитория; в форке без него используйте тег:

```bash
git tag windows-v0.4.2
git push fork windows-v0.4.2
```

Workflow собирает checkout на Windows x64 и сохраняет результаты как artifacts
`CSBS-Windows-x64` и `CSBS-Windows-self-test`. Он не публикует релиз и не
подписывает установщик. Inno Setup ставится через Chocolatey, если его нет на раннере.
После упаковки CI повторяет самопроверку в отдельном каталоге. На машине с
WebView2 он запускает установщик и проверяет установленную программу
(`installed-report.json`). При отсутствии WebView2 он распаковывает ZIP
и проверяет переносимую версию (`portable-report.json`). Для тега CI также
сверяет версию локального API с манифестом сборки. При выборе `skip_self_test`
обе проверки пропускаются. В комплекте нет офлайн-установщика WebView2
и системного драйвера камеры.
