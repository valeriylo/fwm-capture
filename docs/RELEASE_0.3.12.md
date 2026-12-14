# CSBS 0.3.12 — macOS build 15

3 ноября 2026. Ручные направления «Влево» и «Вправо» Zyfon инвертированы
в отдельном окне и на панели съёмки. Схема, выбор крайних положений и
относительное смещение отражены по горизонтали. Автоматическая съёмка
и быстрое сканирование сохраняют прежние направления. Прошивка не менялась.

| Файл | Размер | SHA256 |
| --- | --- | --- |
| [CSBS-macOS-arm64.zip](../dist/macos-0.3.12/CSBS-macOS-arm64.zip) | 87.52 МБ | `e9005a9849ab4466208dba188be18056661b38ce0205929e288965ca5d251ecd` |
| [CSBS-0.3.12-Windows-x64-Setup.exe](../dist/windows-portable-0.3.12/CSBS-0.3.12-Windows-x64-Setup.exe) | 294.44 МБ | `9824ee17a5341e68a1c026ee1739b86d5dbba6025757c11bb0cb04591f964427` |
| [CSBS-0.3.12-Windows-x64-portable.zip](../dist/windows-portable-0.3.12/CSBS-0.3.12-Windows-x64-portable.zip) | 115.58 МБ | `f2e9cbed2ee781dbe89d5500af8f1523aa397d6465fb50ef8a40667bbeab0bb0` |

macOS arm64: macOS 26.0+, ad hoc подпись без нотариализации. Windows x64:
Windows 10/11, установщик с офлайн-WebView2, IC4 GenTL driver для камеры
устанавливается отдельно. Windows-исполнение пока не проверялось.

Все 1166 тестов прошли; направленные проверки ручного управления и
автоматических режимов — 63 passed. Успешны TypeScript, oxlint, Vite,
автономный macOS self-test, строгая проверка подписи, аудит 189 Mach-O
и 79 PE-файлов. Проверены SHA256, CRC ZIP/NSIS, состав и исходники пакетов.
Frontend в macOS и Windows совпал побайтно.

macOS установлена и запущена из /Applications/CSBS.app; версия API и
отданные frontend-файлы проверены. Сохранены 1296 пользовательских файлов.
Физические движения в ходе проверки не выполнялись.

[Описание и снимки проверки](validation/zifon-manual-directions-20261103/README.md).
Машинные отчёты: build/release-0.3.12 и build/install-0.3.12-20261103.
