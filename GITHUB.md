# Preparing the repository for Git

## Commit contents

Commit source code, tests, documentation, dependency manifests, packaging recipes,
GitHub workflows, `calib.json`, `data/calibration/default/`,
`config/settings.example.yaml`, and `.env.example`.

Keep these local:

- Environments and caches: `.venv/`, `node_modules/`, Python bytecode.
- Generated output: `build/`, `dist/`, `frontend/dist/`, downloaded wheels.
- Camera recordings, HSI cubes, exports and job statuses under `data/`.
- User calibration profiles, imported references and dark-current profiles.
- Local configuration, `.env`, credentials and diagnostic logs.

The `.gitignore` keeps the default calibration template and `.gitkeep` placeholders.
Application installers and portable archives belong in release assets rather than
source commits. Ignoring a file does not remove it from the Git index if it was
already added; unstage generated additions before committing. Keep local files on
disk when removing them from tracking.

## Review and commit

```bash
git status --short
git diff --cached --stat
git diff --cached --check
git diff --cached
# After reviewing the changes:
git commit -m "Add desktop builds, native HSI processing and camera profiles"
```

An existing repository does not need another `git init`, branch rename or remote
replacement. Push only after checking the intended branch and remote.

## Fresh clone setup

Use Python 3.10 and a Node.js version compatible with the project's Vite version
(Node.js 22.12+ works). Follow [README.md](README.md) for platform-specific camera
requirements and [MACOS_APP.md](docs/MACOS_APP.md) /
[WINDOWS_APP.md](docs/WINDOWS_APP.md) for packaging.

```bash
python3.10 -m venv .venv
# macOS/Linux:
source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt -r requirements-dev.txt
python -m pip install pytest httpx
npm --prefix frontend ci
cp config/settings.example.yaml config/settings.yaml
```

macOS camera access uses Aravis; Windows uses IC4 and the official GenTL driver.
The HSI engine is implemented in this repository. GDAL and the old
`fw_monitor_hs` wheel are not required.

## Validation

```bash
python -m pytest -q
npm --prefix frontend run build
npm --prefix frontend run lint
```

The Windows GitHub Actions workflow is available as **Build Windows application**
with a manual trigger. It builds an installer and portable archive and runs a
packaged self-test unless explicitly skipped. A successful offline self-test
still requires separate physical-camera validation.
