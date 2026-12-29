# Photostok — Semi-Automated Commercial AI Stock Pipeline

Локальный Python-конвейер для подготовки, апскейла, технической/комплаенс-валидации и публикации коммерческих серий AI-изображений на **Adobe Stock** (основная площадка: SFTP + UTF-8 CSV) и **Freepik** (Human-in-the-Loop Playwright + UTF-8 CSV).

Проект спроектирован под нулевой бюджет (`$0`) и слабый локальный ПК: тяжёлая генерация и 4x-апскейл вынесены в бесплатные облачные API и на GPU-воркеры в локальной сети через [`AlexandrVK/lan-render`](https://github.com/AlexandrVK/lan-render).

## Архитектура конвейера

```text
[Cloudflare Workers AI / Hugging Face / Digen.ai inbox]
                         │
                         ▼
         data/01_raw/<batch> + manifest.json
                         │  (визуальный отбор человеком)
                         ▼
      4x Upscale (lan-render UDP GPU pool / Colab T4)
                         │
                         ▼
   Parallel sRGB + EXIF/XP + Aspect Crop (ThreadPoolExecutor)
          ├──► data/03_ready_adobe/<batch>   (JPEG sRGB <= 45 MB, , CSV)
          └──► data/03_ready_freepik/<batch> (JPEG sRGB >= 1.5 MB, ; CSV + _ai_generated)
                         │
                         ▼
   Parallel QA & IP Compliance Validator (Laplacian sharpness, sRGB ICC, stoplist)
                         │
          ┌──────────────┴──────────────┐
          ▼                             ▼
 Adobe Stock SFTP (paramiko)    Freepik HITL Helper (Playwright)
          │                             │
          └──────────────┬──────────────┘
                         ▼
              SQLite Analytics (tracker.db)
```

## Ключевые возможности

- **Нулевой бюджет и гибкий ввод**:
  - Автогенерация через Cloudflare Workers AI (`@cf/black-forest-labs/flux-1-schnell`, Apache 2.0) или резервный Hugging Face Serverless.
  - Импорт готовых изображений из внешних генераторов (например, Digen.ai) через `data/00_inbox/<niche>/` (`--from-inbox`).
- **Распределённый 4x-апскейл в локальной сети**:
  - Интеграция с [`lan-render`](https://github.com/AlexandrVK/lan-render): автоматическое обнаружение GPU-воркеров по UDP (zero-config), распределение задач через `pool.map_jobs` и резервный Google Colab T4 notebook (`notebooks/colab_upscale.ipynb`).
- **Параллельная подготовка и QA-валидация (`ThreadPoolExecutor`)**:
  - Конвертация в строгий профиль `sRGB` (ICC), кадрирование `16:9`, вшивка `EXIF`/`XPTitle`/`XPKeywords`.
  - Автоматический подбор веса JPEG `>= 1.5 MB` для Freepik (включая деликатное микро-зерно только для Freepik-копии при недоборе).
  - Проверка резкости (Laplacian variance), засветов/провалов теней, динамического диапазона, длины имён/заголовков и стоп-листа IP/брендов/запрещённых ИИ-тегов (`config/compliance_stoplist.yaml`).
- **Раздельные метаданные и комплаенс**:
  - Синхронизированная генерация UTF-8 CSV для Adobe Stock (`,` разделитель, 20–49 ключей) и Freepik (`;` разделитель, обязательный тег `_ai_generated`, `Prompt`).
  - Human-in-the-Loop выгрузка: автозагрузка на Adobe Stock по SFTP (`paramiko`) и Playwright-помощник для Freepik без обхода капч и без авто-Submit.
- **Локальный трекер аналитики (`tracker.db`)**:
  - SQLite-учёт воронки `uploaded -> approved / rejected (reason) -> downloads / revenue` и 5-строчное ревью.
- **Опциональный Free LLM/Vision каскад (`pipeline/free_llm.py`)**:
  - Зависимости только из stdlib (`urllib.request`), `strict_free_only=True`, кеш `/models`, кулдаун 45с, очистка `<think>`. По умолчанию в спящем режиме (`AGENTS.md`).

## Структура проекта

- `run_batch.py` — единый оркестратор полного цикла батча.
- `config/` — `settings.yaml`, `niches.yaml`, `compliance_stoplist.yaml`.
- `pipeline/` — модули `generate.py`, `ingest_inbox.py`, `upscale.py`, `prepare_image.py`, `validate.py`, `metadata_csv.py`, `sftp_upload.py`, `freepik_helper.py`, `tracker.py`, `free_llm.py`, `ai_assist.py`.
- `notebooks/colab_upscale.ipynb` — резервный 4x Real-ESRGAN апскейл в Google Colab.
- `docs/` — операционный регламент (`SOP.md`) и runbook (`HANDOFF.md`).

## Быстрый старт

```powershell
# 1. Виртуальное окружение (Python 3.11)
c:\python\python.exe -m venv .venv
.venv\Scripts\pip.exe install -r requirements.txt

# 2. Настройка переменных окружения
copy .env.example .env
# Заполнить CF_ACCOUNT_ID, CF_API_TOKEN, ADOBE_SFTP_USER, ADOBE_SFTP_PASSWORD

# 3. Тестовый прогон без API и без сети (3 синтетических файла)
.venv\Scripts\python.exe run_batch.py --niche b2b_cyber_podium --count 3 --mock --upscale pillow_fallback --sftp-dry-run

# 4. Боевой запуск с LAN GPU-апскейлом и SFTP pre-flight проверкой
.venv\Scripts\python.exe run_batch.py --niche b2b_cyber_podium --count 10 --provider cloudflare --upscale lan_render --sftp-dry-run
```
