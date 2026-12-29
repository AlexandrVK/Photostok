# Photostok — Handoff & Operator Runbook (для нового диалога)

Этот файл — точка входа для следующего диалога. Проект полностью собран и готов к пошаговому операционному запуску.

## 1. Контекст и жёсткие ограничения
- **Площадки**: Adobe Stock (основная, SFTP + CSV) → Freepik (вторая, HITL Playwright + CSV; подаём только проверенных победителей после Adobe Stock, чтобы пройти квалификацию нового контрибьютора).
- **Бюджет**: `\$0`. Вывод: физлицо Украина (без ФОП), личный Payoneer + W-8BEN на Adobe Stock.
- **Квоты**: подписка Google AI Pro заканчивается в середине февраля 2027. Конвейер полностью автономен локально:
  - **Генерация (`\$0`)**:
    1. **Cloudflare Workers AI** (`@cf/black-forest-labs/flux-1-schnell`, Apache 2.0, 10 000 Neurons/день бесплатно) — через `pipeline/generate.py`.
    2. **Digen.ai** (50 бесплатных поинтов/день) или любой другой бесплатный генератор — класть сырые картинки в `data/00_inbox/<niche_key>/` и прогонять через `--from-inbox` (`pipeline/ingest_inbox.py`). *(Если запускать через `digen-agent` MCP, всегда спрашивать подтверждение перед списанием поинтов!)*
    3. **Встроенный бесплатный LLM/Vision каскад** ([pipeline/free_llm.py](file:///d:/MyProjects/Photostok/pipeline/free_llm.py) + [pipeline/ai_assist.py](file:///d:/MyProjects/Photostok/pipeline/ai_assist.py), `strict_free_only=True`):
       - `AnyModel` (`am/free`) → `Groq` (`/models`) → `NVIDIA_NIM` (`/models` + Vision VL) → `OpenRouter` (`openrouter/free` / `*:free`) → `Requesty` (опционально, по умолчанию выключен).
       - Ключи подхватываются автоматически из `.env` или общего `C:\Tools\mcp\.env`.
       - **Спящий режим (строгое правило, продублировано в `AGENTS.md`)**: НЕ запускается автоматически; включать цепочку бесплатных нейросетей **только по явной просьбе пользователя**, когда закончится подписка Google AI Pro (середина февраля 2027) и придётся жёстко экономить токены агента (`vision-qa` для автоотсева артефактов/текста до апскейла и `seo` для уникальных Title/Keywords).
       - При использовании MCP `ai-providers` (`llm_cascade`) в строго бесплатном режиме всегда передавать `"order": ["groq", "nvidia", "openrouter", "anymodel"]` (и спрашивать подтверждение перед вызовом).
  - **Апскейл 4x (`\$0`)**:
    1. **Основной**: `lan-render` (`AlexandrVK/lan-render`) — **уже установлен в `.venv`**, автоматически находит LAN GPU-воркеры по UDP (zero-config, без настроек в `.env`).
    2. **Резерв**: [notebooks/colab_upscale.ipynb](file:///d:/MyProjects/Photostok/notebooks/colab_upscale.ipynb) на бесплатном Google Colab T4 GPU.
- **Локальный ПК**: Windows, `c:\python\python.exe` (`Python 3.11.4`), `.venv` готов, `GTS 250` (1 GB VRAM) — тяжёлые вычисления на локальный GPU не пускать.

## 2. Утверждённые 3 ниши (`config/niches.yaml`)
1. `b2b_cyber_podium` — B2B Кибербезопасность & SaaS тёмные подиумы с copy space (Adobe Cat `19`).
2. `spring_eco_podium` — Весенние эко-подиумы для e-commerce/косметики: травертин, мох, матовое стекло (Adobe Cat `8`).
3. `tactile_all_feels` — Тактильные 3D-фоны «All the Feels»: жидкое стекло, матовая керамика, пастельные градиенты (Adobe Cat `8`).

## 3. Пошаговый сценарий для следующего диалога (агент ведёт пользователя и запускает команды)
1. **Шаг 1 — Проверить `.env`**: если `.env` ещё нет, помочь пользователю скопировать `.env.example` → `.env` и заполнить `CF_ACCOUNT_ID`, `CF_API_TOKEN`, `ADOBE_SFTP_USER`, `ADOBE_SFTP_PASSWORD`. Никогда не печатать значения секретов.
2. **Шаг 2 — Проверить LAN-воркер (`lan-render`)**:
   ```powershell
   .venv\Scripts\python.exe -m lan_render.client discover
   ```
   Если воркер виден — используем `--upscale lan_render`; если выключен — `--upscale colab_manual`.
3. **Шаг 3 — Пилот на 3 реальных файлах (правило 12x-аудита)**:
   - Вариант A (Cloudflare API):
     ```powershell
     .venv\Scripts\python.exe run_batch.py --niche b2b_cyber_podium --count 3 --provider cloudflare --upscale lan_render --sftp-dry-run
     ```
   - Вариант B (Digen.ai 50 pts/day): пользователь кладёт 3 картинки в `data/00_inbox/b2b_cyber_podium/`, агент запускает:
     ```powershell
     .venv\Scripts\python.exe run_batch.py --niche b2b_cyber_podium --from-inbox --upscale lan_render --sftp-dry-run
     ```
4. **Шаг 4 — Визуальная ревизия 3 файлов + аудит 12x-оптимизации**:
   - Откалибровать промпты/резкость, обновить `docs/SOP.md` по итогам реального прогона.
5. **Шаг 5 — Тестовый батч (правило первых 10–15)**:
   - По 10–15 идеальных файлов на каждую из 3 ниш → SFTP-выгрузка на Adobe Stock (`--sftp-upload`) → пользователь импортирует `adobe_metadata.csv`, ставит галочку **«Created using generative AI tools»** и жмёт **Submit**.
6. **Шаг 6 — Честное ревью (5 строк + 1 изменение стратегии)**:
   ```powershell
   .venv\Scripts\python.exe -m pipeline.tracker review
   ```
   Масштабируем только ниши с высоким acceptance rate и первыми скачиваниями; их победителей отправляем на Freepik через `pipeline/freepik_helper.py`.
