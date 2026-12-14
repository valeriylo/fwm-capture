# Документация проекта HSI Web

Веб-интерфейс управления гиперспектральной системой съёмки и обработки.

**Быстрый старт (установка и запуск):** см. [README.md](../README.md) в корне репозитория.

## Содержание

**Продолжение работы на Raspberry Pi 4:** [актуальный контекст и возврат к USB ESP32](CSBS_RASPBERRY_PI4_HANDOFF.md).

| Документ | Описание |
|---|---|
| [ARCHITECTURE.md](./ARCHITECTURE.md) | Общая архитектура системы, сервисы, потоки данных |
| [PROJECT_STRUCTURE.md](./PROJECT_STRUCTURE.md) | Структура каталогов и модулей репозитория |
| [API.md](./API.md) | REST / WebSocket API веб-сервиса |
| [SERVICES.md](./SERVICES.md) | Детальное описание сервисов съёмки и сборки HSI |
| [AUTOMATED_STAGE.md](./AUTOMATED_STAGE.md) | Оркестрация камеры и слайдера, fallback и аппаратная итерация |
| [FRONTEND.md](./FRONTEND.md) | Вкладки UI, состояния, взаимодействие с API |
| [DATA_MODELS.md](./DATA_MODELS.md) | Форматы файлов, хранение, калибровка |
| [INTEGRATION_HSI.md](./INTEGRATION_HSI.md) | Локальная сборка HSI и совместимость форматов |
| [CAMERA_PERFORMANCE.md](./CAMERA_PERFORMANCE.md) | Аудит скорости записи, случай Windows 9 FPS и варианты оптимизации |
| [DEPLOYMENT.md](./DEPLOYMENT.md) | Развёртывание, зависимости, платформы |
| [RASPBERRY_PI.md](./RASPBERRY_PI.md) | Raspberry Pi 4: Wi-Fi, автозапуск и запись через браузер |
| [ZIFON_RASPBERRY_SPI.md](./ZIFON_RASPBERRY_SPI.md) | Zyfon без ESP32: nRF24L01 через SPI0 и распиновка |
| [ROADMAP.md](./ROADMAP.md) | Этапы реализации и будущие расширения |

## Current status

| Component | Status |
|---|---|
| Camera `tis_camera/` | IC4 (Windows/Linux) + Aravis (macOS) |
| Web API + React UI | Implemented |
| Capture (preview, recording) | Implemented |
| Stage orchestration + manual fallback | Software iteration implemented; hardware validation pending |
| HSI build (local engine) | Implemented |

## Quick start

See [README.md](../README.md) for setup and launch instructions.
