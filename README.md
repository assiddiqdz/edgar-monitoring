# EDGAR Form 4 Insider Buy Monitor

Monitors the SEC EDGAR "latest filings" feed for **Form 4** filings and sends a **Telegram alert** whenever an insider makes a significant open-market purchase in a target sector (Tech or Biopharma / MedTech). Each alert can include a short AI-generated summary, produced with free-tier APIs (Groq first, Google Gemini as a fallback).

Runs entirely on **GitHub Actions**. No server required.

## How it works

1. Fetches the latest Form 4 filings from the SEC EDGAR Atom feed.
2. Skips filings that were already processed (state kept in the Actions cache).
3. Parses each Form 4 XML and keeps only **open-market purchases** (transaction code `P`) above a minimum dollar amount.
4. Looks up the issuer's **SIC code** and keeps only the target sectors:
   - Biopharma / MedTech: 2833–2836, 3841–3845, 8731
   - Tech: 3570–3579 (hardware), 3670–3679 (semiconductors), 7370–7379 (software / IT services)
5. Optionally generates a short summary (3 lines max, based only on the filing data).
6. Sends the alert to Telegram.

## Alert contents

- Company and ticker
- Sector and SIC code
- Insider name and role (Director / Officer and title)
- Purchase amount, number of shares and price per share
- Transaction date
- Link to the Form 4 on SEC EDGAR
- Optional AI summary (written in French)

## AI summary

The summary is optional and entirely free-tier. The script tries providers in this order and uses the first one that answers:

1. **Groq**: `openai/gpt-oss-120b`, then `openai/gpt-oss-20b`
2. **Google Gemini**: `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`

If a model is overloaded (`503`), rate limited (`429`) or unavailable (`404`), the next one is tried. If everything fails, or no key is configured, the alert is still sent, just without the summary.

The model lists are defined at the top of `monitor_form4.py` (`GROQ_MODELS`, `GEMINI_MODELS`). Free-tier model names and limits change often, so edit them there if a model is retired. The workflow logs show which model answered (`Analyse IA OK avec <model>`) or why one failed.

The summary is only a reading aid based on the filing data. It is not investment advice.

## Repository structure

```
.
├── monitor_form4.py                  # Main script
└── .github/workflows/
    └── insider-monitor.yml           # GitHub Actions workflow
```

## Setup

### 1. Create a Telegram bot

1. Talk to [@BotFather](https://t.me/BotFather) and create a bot to get its token.
2. Get your chat ID (for example by messaging your bot, then opening `https://api.telegram.org/bot<TOKEN>/getUpdates`).

### 2. Add GitHub secrets

In your repository: **Settings → Secrets and variables → Actions → New repository secret**.

| Secret | Required | Description |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | Yes | Token of your Telegram bot |
| `TELEGRAM_CHAT_ID` | Yes | Chat that receives the alerts |
| `SEC_USER_AGENT` | Yes | Identifies you to the SEC, format: `ProjectName your@email.com` |
| `GROQ_API_KEY` | No | Enables AI summaries via Groq. Free key from [console.groq.com](https://console.groq.com/keys) |
| `GEMINI_API_KEY` | No | Fallback for AI summaries. Free key from [Google AI Studio](https://aistudio.google.com) |

The SEC requires a descriptive `User-Agent` with a contact email. The script refuses to run without one. Never commit API keys or tokens to the repository: store them only as secrets.

### 3. Configure the workflow environment

The monitor step in the workflow passes the secrets to the script:

```yaml
env:
  GROQ_API_KEY: ${{ secrets.GROQ_API_KEY }}
  GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
  TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
  TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
  SEC_USER_AGENT: ${{ secrets.SEC_USER_AGENT }}
  MIN_BUY_USD: "10000"
```

| Variable | Default | Description |
| --- | --- | --- |
| `MIN_BUY_USD` | `10000` | Minimum purchase amount (USD) to trigger an alert |

## Running it every 5 minutes

GitHub's built-in `schedule` trigger is **not reliable** for short intervals: runs are often delayed or skipped. This project is triggered externally with [cron-job.org](https://cron-job.org) instead, using the `repository_dispatch` event.

The workflow listens for:

```yaml
on:
  workflow_dispatch:
  repository_dispatch:
    types: [run-monitor]
```

### cron-job.org configuration

- **URL:** `https://api.github.com/repos/<OWNER>/<REPO>/dispatches`
- **Method:** `POST`
- **Schedule:** every 5 minutes
- **Headers:**
  - `Accept: application/vnd.github+json`
  - `Authorization: Bearer <GITHUB_TOKEN>`
  - `Content-Type: application/json`
- **Body:** `{"event_type":"run-monitor"}`

A successful call returns **204 No Content**. A `404` usually means a wrong URL (check the owner and repository name) or a token without access to the repository.

The token should be a **fine-grained personal access token** limited to this repository with **Contents: Read and write**. Keep it private and note its expiration date: when it expires, the monitoring silently stops. Enabling failure notifications in cron-job.org is recommended.

You can also trigger a run manually from the **Actions** tab (**Run workflow**).

## State and concurrency

- Already-seen filings are stored in `.state/seen_accessions.json` (most recent 5,000 entries) and restored via `actions/cache`.
- The SIC lookup cache is stored in `.state/cik_sic_cache.json`.
- A `concurrency` group prevents two runs from overlapping and corrupting the state:

```yaml
concurrency:
  group: form4-monitor
  cancel-in-progress: false
```

## Testing

To test without waiting for a real insider purchase, temporarily lower `MIN_BUY_USD` (for example to `100`) and run the workflow manually. Alerts only fire for new filings that match **both** the purchase filter and the sector filter, so it can take a while before one appears. Restore the original value afterwards.

## Notes and limitations

- Only **open-market purchases** (code `P`) are reported. Sales, grants and option exercises are ignored.
- Sector filtering relies on the issuer's SIC code from the SEC submissions API.
- The script respects the SEC fair-access guidelines by spacing out its requests.
- Free-tier AI quotas apply per project or organization, not per key, and can change without notice.

## Disclaimer

This project is for informational purposes only and does not constitute financial advice. Insider purchases are one signal among many and do not guarantee any outcome. Do your own research.
