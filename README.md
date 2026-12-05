# EDGAR Insider & Filing Monitor

Monitors the SEC EDGAR "latest filings" feeds and sends **Telegram alerts** for signals that can precede a price move in **Tech** and **Biopharma / MedTech** companies. Alerts can include a short AI-generated summary, produced with free-tier APIs (Groq first, Google Gemini as a fallback).

Runs entirely on **GitHub Actions**. No server required.

## Alerts

| Alert | Source | Trigger | Direction |
| --- | --- | --- | --- |
| **Insider Buy** | Form 4 | Open-market purchase (code `P`) ≥ `MIN_BUY_USD` | Bullish |
| **Clustered buys** | Form 4 | A different insider buys the same company within `CLUSTER_DAYS` | Bullish (stronger) |
| **Insider Sell** | Form 4 | Open-market sale (code `S`) ≥ `MIN_SELL_USD` | Bearish (weak signal) |
| **Form 144** | Form 144 | Notice of a planned insider sale ≥ `MIN_SELL_USD` | Bearish (weak signal) |
| **8-K watch** | 8-K | Selected items filed (see below) | Mostly bearish |
| **Late filing** | NT 10-K / NT 10-Q | Company announces it will miss its reporting deadline | Bearish |

Every alert is filtered by sector using the issuer's **SIC code**:

- Biopharma / MedTech: 2833–2836, 3841–3845, 8731
- Tech: 3570–3579 (hardware), 3670–3679 (semiconductors), 7370–7379 (software / IT services)

### Alert details

- **Insider Buy**: company and ticker, sector, insider name and role, amount, shares and price, transaction date, link to the Form 4, optional AI summary.
- **Clustered buys**: the list of insiders involved, the amount each bought, and the total. Sent in addition to the regular Insider Buy alert.
- **Insider Sell**: same fields as a buy, plus the share of the insider's holdings that was sold and whether the Form 4 indicates a **Rule 10b5-1 plan** (a sale scheduled in advance, which is a weaker signal).
- **Form 144**: seller, relationship to the issuer, estimated value, planned sale date. It is a notice: the sale has not happened yet.
- **8-K watch**: company, the matched items and their meaning, filing date. Default items:
  - `5.02`: departure or appointment of a director or officer
  - `4.02`: previously issued financials should no longer be relied upon
  - `3.01`: delisting notice or listing rule non-compliance
  - `4.01`: change of auditor
- **Late filing**: company and form type. The reason is detailed in the filing itself.

### How the clustered-buy detection works

Each alertable purchase is stored in `.state/buys_history.json` (kept for 30 days). When an insider who is not yet in the recent history buys a company that already has a purchase within `CLUSTER_DAYS`, a clustered-buy alert is sent. The same purchase is never counted twice.

## AI summary

The summary is optional, free, and only attached to purchase and clustered-buy alerts. The script tries providers in this order and uses the first one that answers:

1. **Groq**: `openai/gpt-oss-120b`, then `openai/gpt-oss-20b`
2. **Google Gemini**: `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`

If a model is overloaded (`503`), rate limited (`429`) or unavailable (`404`), the next one is tried. If everything fails, or no key is configured, the alert is still sent without the summary.

The model lists are defined at the top of `monitor_form4.py` (`GROQ_MODELS`, `GEMINI_MODELS`). Free-tier model names and limits change often, so edit them there if a model is retired. The workflow logs show which model answered (`Analyse IA OK avec <model>`) or why one failed. The summary is a reading aid based on the filing data, not investment advice.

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
| `GROQ_API_KEY` | No | AI summaries via Groq. Free key from [console.groq.com](https://console.groq.com/keys) |
| `GEMINI_API_KEY` | No | Fallback for AI summaries. Free key from [Google AI Studio](https://aistudio.google.com) |

The SEC requires a descriptive `User-Agent` with a contact email. The script refuses to run without one. Never commit API keys or tokens to the repository: store them only as secrets.

### 3. Configure the workflow environment

The monitor step in the workflow passes the secrets and settings to the script:

```yaml
env:
  GROQ_API_KEY: ${{ secrets.GROQ_API_KEY }}
  GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
  TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
  TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
  SEC_USER_AGENT: ${{ secrets.SEC_USER_AGENT }}
  MIN_BUY_USD: "10000"
```

Optional settings (defaults shown). Only add the ones you want to change:

| Variable | Default | Description |
| --- | --- | --- |
| `MIN_BUY_USD` | `10000` | Minimum purchase amount (USD) for a buy alert |
| `MIN_SELL_USD` | `500000` | Minimum amount (USD) for Form 4 sales and Form 144 notices |
| `IGNORE_10B5_1_SELLS` | `false` | Set to `true` to skip sales flagged as Rule 10b5-1 plans |
| `CLUSTER_DAYS` | `7` | Window used to detect clustered buys |
| `CLUSTER_MIN_INSIDERS` | `2` | Number of distinct insiders needed for a clustered-buy alert |
| `WATCH_8K_ITEMS` | `5.02,4.02,3.01,4.01` | 8-K items that trigger an alert. Item `5.02` is noisy: remove it to cut alerts |
| `ENABLED_FEEDS` | `4,8-K,144,NT 10-K,NT 10-Q` | Feeds to monitor. Remove one to disable that alert type |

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

State files are stored in `.state/` and restored between runs with `actions/cache`:

| File | Content |
| --- | --- |
| `seen_accessions.json` | Filings already processed (most recent 10,000) |
| `cik_sic_cache.json` | SIC code lookup cache |
| `buys_history.json` | Recent purchases, used for clustered-buy detection |
| `meta.json` | Feeds already initialized |

The first time a feed is seen (for example after an update that adds a new alert type), its existing entries are marked as seen **without sending alerts**, so you do not get a burst of old filings.

A `concurrency` group prevents two runs from overlapping and corrupting the state:

```yaml
concurrency:
  group: form4-monitor
  cancel-in-progress: false
```

If one SEC feed is unavailable, the others keep working. The workflow only fails if all feeds fail.

## Testing

To test without waiting for a real signal, temporarily lower `MIN_BUY_USD` (for example to `100`) and run the workflow manually. Alerts only fire for **new** filings that match both the amount filter and the sector filter, so it can take a while before one appears. Restore the original value afterwards.

## Notes and limitations

- Purchases and sales only cover **open-market transactions** (codes `P` and `S`) on non-derivative securities (shares). Grants, option exercises, tax withholdings and gifts are ignored.
- Insider sales are a weak signal: many are scheduled in advance (Rule 10b5-1) or motivated by taxes and diversification.
- Sector filtering relies on the issuer's SIC code from the SEC submissions API.
- The script respects the SEC fair-access guidelines by spacing out its requests.
- Free-tier AI quotas apply per project or organization, not per key, and can change without notice.

## Disclaimer

This project is for informational purposes only and does not constitute financial advice. Insider activity and filings are signals among many and do not guarantee any outcome. Do your own research.
