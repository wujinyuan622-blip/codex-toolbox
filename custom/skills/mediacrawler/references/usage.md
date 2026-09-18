# MediaCrawler Usage Notes

## Source

- Upstream repository: https://github.com/NanmiCoder/MediaCrawler
- Default branch checked during skill creation: `main`
- This skill does not bundle the upstream project source. Clone or update the repository only when the user asks to run or modify it.

## Supported Platforms

The upstream project documents support for 小红书, 抖音, 快手, B站, 微博, 百度贴吧, and 知乎. Always verify the current `README.md` and `uv run main.py --help` because platform flags and setup details can change.

## Setup Checklist

1. Confirm the user's purpose is lawful, authorized, and research/learning oriented.
2. Locate an existing checkout with `rg --files -g 'main.py' -g 'pyproject.toml'` or ask where the checkout lives.
3. If cloning is needed, use `git clone https://github.com/NanmiCoder/MediaCrawler.git`.
4. In the checkout, prefer `uv sync`.
5. Verify command flags with `uv run main.py --help`.
6. Inspect `config/base_config.py` and `.env.example` for current configuration knobs.
7. Keep crawl size small unless the user has explicit permission and a clear rate-limit plan.

## Common Commands

```bash
uv sync
uv run main.py --help
uv run main.py --platform xhs --lt qrcode --type search
uv run main.py --platform xhs --lt qrcode --type detail
```

For the WebUI, upstream docs describe running the API service and frontend dev server separately:

```bash
uv run uvicorn api.main:app --port 8080 --reload
cd webui
npm install
npm run dev
```

## Safety Checks

- Do not automate CAPTCHA solving, ban evasion, stealth fingerprints, account rotation, or proxy abuse.
- Do not request or expose cookies, passwords, tokens, or session files in chat.
- Redact secrets when showing config, logs, stack traces, or command output.
- Prefer platform APIs or export tools when they satisfy the user's need.
- Stop and explain the boundary if the requested collection looks like mass scraping, credential abuse, or privacy-invasive profiling.
