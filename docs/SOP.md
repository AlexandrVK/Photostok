# Photostok — Standard Operating Procedure (SOP)

Минималистичный повторяемый конвейер коммерческих AI-изображений для **Adobe Stock** (основная, SFTP + CSV) и **Freepik** (вторая, HITL Playwright + CSV).

## 1. Первичная настройка (1 раз)
1. Скопировать `.env.example` в `.env` и заполнить:
   - `CF_ACCOUNT_ID` и `CF_API_TOKEN` (Cloudflare Workers AI — 10 000 Neurons/день бесплатно, `FLUX.1-schnell`, Apache 2.0).
   - `ADOBE_SFTP_USER` и `ADOBE_SFTP_PASSWORD` (из кабинета Adobe Stock Contributor → Upload → SFTP).
   - Для `lan-render` ничего в `.env` прописывать не нужно — воркеры в локальной сети находятся автоматически по UDP.
2. Убедиться, что виртуальное окружение создано на `c:\python\python.exe` (Python 3.11.4):
   ```powershell
   .venv\Scripts\python.exe --version
   ```

## 2. Стандартный цикл одного батча (10–15 файлов на нишу)

### Шаг A — Генерация серии (0 токенов ИИ-агента)
- **Вариант 1 — Cloudflare Workers AI (`FLUX.1-schnell`, 10k Neurons/день бесплатно)**:
  ```powershell
  .venv\Scripts\python.exe -m pipeline.generate --niche b2b_cyber_podium --count 10 --provider cloudflare
  ```
- **Вариант 2 — Digen.ai (50 бесплатных поинтов/день) или внешний генератор**:
  Положить сырые картинки в `data/00_inbox/<niche_key>/` и выполнить:
  ```powershell
  .venv\Scripts\python.exe -m pipeline.ingest_inbox --niche b2b_cyber_podium --source-model "Digen AI"
  ```
  *(или сразу через `run_batch.py --niche b2b_cyber_podium --from-inbox --upscale lan_render --sftp-dry-run`)*

Результат: `data/01_raw/<batch>/` + `manifest.json` (промпты, seed, метаданные) + записи в `tracker.db`.

### Шаг B — Визуальный отбор человеком (2–3 минуты)
Открыть папку `data/01_raw/<niche>_<batch>/` в проводнике и **удалить очевидный брак** (артефакты, мусорный текст, кривую геометрию) **до апскейла**, чтобы не тратить время на плохие кадры.

### Шаг C — 4x Апскейл + Подготовка sRGB/JPEG + CSV + Авто-QA
- **Через LAN GPU-ПК (`lan-render`)**:
  ```powershell
  .venv\Scripts\python.exe -m pipeline.upscale --batch-dir data/01_raw/<batch> --backend lan_render
  ```
- **Или резерв через бесплатный Google Colab T4**: загрузить папку на Google Drive → запустить `notebooks/colab_upscale.ipynb` → скачать в `data/02_upscaled/<batch>`.

Далее одна команда готовит пакеты для обеих площадок, вшивает sRGB + EXIF/XPTitle/XPKeywords, проверяет комплаенс и строит UTF-8 CSV:
```powershell
.venv\Scripts\python.exe -m pipeline.prepare_image --upscaled-dir data/02_upscaled/<batch>
.venv\Scripts\python.exe -m pipeline.metadata_csv --dir data/03_ready_adobe/<batch> --platform adobe
.venv\Scripts\python.exe -m pipeline.metadata_csv --dir data/03_ready_freepik/<batch> --platform freepik
.venv\Scripts\python.exe -m pipeline.validate --dir data/03_ready_adobe/<batch> --platform adobe --quarantine
.venv\Scripts\python.exe -m pipeline.validate --dir data/03_ready_freepik/<batch> --platform freepik --quarantine
```
*(Либо весь цикл одной командой через `run_batch.py`.)*

### Шаг D — Загрузка на Adobe Stock (SFTP) + финальный Submit человеком
```powershell
# Сначала pre-flight проверка:
.venv\Scripts\python.exe -m pipeline.sftp_upload --dir data/03_ready_adobe/<batch> --dry-run
# Реальная выгрузка по SFTP:
.venv\Scripts\python.exe -m pipeline.sftp_upload --dir data/03_ready_adobe/<batch>
```
В кабинете Adobe Stock Contributor:
1. Открыть **Uploaded Files** → загрузить `adobe_metadata.csv`.
2. Визуально проверить превью, отметить **«Created using generative AI tools»** и нажать **Submit**.

### Шаг E — Загрузка проверенных победителей на Freepik (HITL)
> **Правило**: на Freepik отправляем только лучшие файлы после проверки качества на Adobe Stock (чтобы уверенно пройти квалификацию нового контрибьютора).
```powershell
.venv\Scripts\python.exe -m pipeline.freepik_helper --dir data/03_ready_freepik/<batch>
```
Логин, капчу (если появится), выбор файлов/CSV (`;` разделитель, тег `_ai_generated`) и финальный **Submit** выполняет человек.

## 3. Честная аналитика (еженедельное ревью)
Фиксируем реальные вердикты модерации и продажи:
```powershell
.venv\Scripts\python.exe -m pipeline.tracker update --file cyb_1229_01_obsid_cyl.jpg --platform adobe --status approved --downloads 2 --revenue 1.45
.venv\Scripts\python.exe -m pipeline.tracker review
```
Вывод всегда строго 5 строк и **ровно 1 конкретное изменение стратегии**.

## 4. Протокол 12x-оптимизации квоты (аудит после первых 3 файлов)
Заполняется и уточняется по итогам первого прогона (см. секцию аудита ниже):
- **Что вынесено из ИИ-агента в локальный Python**:
  1. Проверка стоп-листа IP/брендов и ИИ-слов до генерации и перед загрузкой (`config/compliance_stoplist.yaml` + `validate.py`).
  2. Подгон веса JPEG под порог Freepik `≥ 1.5 MB` (`prepare_image.py`: `subsampling=0`, `quality=96–98`, деликатное микро-зерно только для Freepik-копии при недоборе).
  3. Синхронная генерация двух разных форматов CSV (`,` для Adobe, `;` + `_ai_generated` + `Prompt` для Freepik) из единого `manifest.json`.
  4. Пакетная SFTP-выгрузка с проверкой размера на сервере и автозаписью в `tracker.db`.
  5. Распараллеливание независимых операций по файлам/чанкам везде, где это даёт реальный прирост скорости: `lan-render` (`pool.map_jobs` по воркерам), `ThreadPoolExecutor` в `prepare_image.py` и `validate.py` (Pillow/NumPy отпускают GIL, запись в `tracker.db` синхронизирована в главном потоке).
- **Где тратится квота ИИ-агента**: только на стратегию, новые серии промптов и анализ причин отказов модерации. Никакого кликанья агентом в браузере.
