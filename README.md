# Lombard Monitor

Automated monitoring of the Krasnodar commission-shop catalogue.

The workflow runs on GitHub-hosted Linux runners. Product history and crawl progress are stored separately in the private repository `kulinaruga-oss/Lombard-monitor`; they are not published in this repository.

## Required repository Actions secrets

- `TELEGRAM_BOT_TOKEN` — Telegram bot token.
- `TELEGRAM_CHAT_ID` — destination chat ID.
- `STATE_REPO_TOKEN` — fine-grained GitHub token with Contents: Read and write access to the private `kulinaruga-oss/Lombard-monitor` repository only.

Do not put secrets or state JSON files in this public repository.
