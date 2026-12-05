# AGENTS.md — college-homework-bot

- **Purpose:** Telegram bot (`@shaipalah_hw_bot`) tracking student homework (default `ТЭТ-22`, `rgkript.ru`) linked to class schedule and substitutions.
- **Stack:** Python 3.12 (`playwright` headless Chromium, `requests`, `beautifulsoup4`, `xlrd`, `pandas`, `pdfplumber`), runs in GitHub Actions without DB.
- **Entrypoint:** `bot.py --mode sync|summary`; modules: `schedule_parser.py` (Playwright `.xls` + `.pdf`), `storage.py`, `telegram_client.py`.
- **Output:** State, pending tasks, subject/schedule cache, and `last_update_id` persisted and committed to `data/homework.json`.
- **Dependencies & CI:** Secrets `TELEGRAM_TOKEN`, `TELEGRAM_USER_ID` (optional `GROUP_NAME`); `.github/workflows/bot.yml` (`workflow_dispatch`, external `cron-job.org`); Chromium installed only for `summary` runs.
- **Parsing Rules:** Fetch JS-rendered `rgkript.ru` page and download `.xls`/`.pdf` via shared Playwright context; parse short-year PDF dates and filter building tags.

## Recent Changes
- 2026-12-05: Added `/clear` (`/doneall`) command to complete all active homeworks and cleared existing homework history in `data/homework.json`.
- 2026-12-04: Migrated `rgkript.ru` scraping and `.xls`/`.pdf` downloads to Playwright headless Chromium; limited Chromium CI install to `summary` runs.
- 2026-12-01 (`c4cef3d`): Merged homework per subject, added `edited_message` handling, photo/document support, and `sync` isolation.
- 2026-11-30 (`4c6bd3c`): Shifted evening `summary` schedule to Sun–Fri (`45 15 * * 0-5` UTC / 18:45 MSK).
- 2026-11-29 (`ac517cf`): Added display-only week parity (`week_header`) and PDF date matching.
