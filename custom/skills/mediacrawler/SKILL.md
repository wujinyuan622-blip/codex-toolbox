---
name: mediacrawler
description: Use when the user asks to use, install, configure, run, or troubleshoot NanmiCoder/MediaCrawler for supported media-platform crawling tasks, including 小红书, 抖音, 快手, B站, 微博, 贴吧, and 知乎.
---

# MediaCrawler

## Overview

MediaCrawler is a third-party Python crawler project for learning and research workflows around supported media platforms. Use this skill to help the user set it up, inspect its configuration, plan compliant crawl parameters, and troubleshoot local runs.

## Guardrails

- Treat platform terms, privacy rules, login/session handling, copyright, and local law as hard constraints.
- Do not help bypass access controls, anti-bot protections, paywalls, rate limits, account restrictions, CAPTCHAs, or bans.
- Prefer small, user-authorized, research-oriented runs. Do not design mass harvesting, credential sharing, stealth scraping, or commercial data extraction.
- Ask the user to confirm they have rights or permission to collect the target data when the request is ambiguous.

## Workflow

1. Clarify the platform, collection type, and intended output.
2. Check whether MediaCrawler is already present locally before cloning or installing anything.
3. If setup is needed, use the upstream repository: `https://github.com/NanmiCoder/MediaCrawler`.
4. Read the current upstream README or local `README.md` before giving version-sensitive commands.
5. Run project-native help first: `uv run main.py --help`.
6. Propose the smallest command that satisfies the user's task, then verify outputs.

## Local Setup

Prefer the upstream `uv` flow when available:

```bash
git clone https://github.com/NanmiCoder/MediaCrawler.git
cd MediaCrawler
uv sync
uv run main.py --help
```

If the user chooses standard Playwright mode, follow upstream browser-driver instructions. If the project is in CDP mode, help the user verify their own browser and local debugging setup without weakening security settings.

## Running Tasks

Use upstream-supported values and verify with `--help` in the local checkout. Common examples from the upstream docs include:

```bash
uv run main.py --platform xhs --lt qrcode --type search
uv run main.py --platform xhs --lt qrcode --type detail
```

Before running, inspect `config/base_config.py` and any `.env` files for target keywords, storage settings, comments, proxies, and credentials. Never print secrets in the final answer.

## References

Read `references/usage.md` when the user asks for setup details, platform coverage, WebUI startup, data storage, or troubleshooting.
