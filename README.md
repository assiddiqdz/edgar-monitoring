# EDGAR Insider & Filing Monitor

Monitors the SEC EDGAR "latest filings" feeds and sends **Telegram alerts** for signals that can precede a price move in the sectors you enable (Tech, Biopharma / MedTech, Regional banks, Energy). Alerts are written to be readable by beginners: each one explains what it means, rates the strength of the signal, and suggests what to check next. Purchase alerts also include a short AI analysis, produced with free-tier APIs (Groq first, Google Gemini as a fallback).

Runs entirely on **GitHub Actions**. No server required. Alert messages are in French.

## Alerts

| Alert | Source | Trigger | Direction |
| --- | --- | --- | --- |
| **Insider Buy** | Form 4 | Purchase declared with SEC code `P` (open market or private) above the sector's buy threshold | Bullish |
| **Clustered buys** | Form 4 | A different insider buys the same company within `CLUSTER_DAYS` | Bullish (stronger) |
| **Insider Sell** | Form 4 | Open-market sale (code `S`) above the sector's sell threshold | Bearish (weak signal) |
| **Form 144** | Form 144 | Notice of a planned insider sale above the sector's sell threshold | Bearish (weak signal) |
| **8-K watch** | 8-K | Selected items filed (see below) | Mixed: read the item |
| **Late filing** | NT 10-K / NT 10-Q | Company announces it will miss its reporting deadline | Bearish |

## Sectors

Every alert is filtered by sector using the issuer's **SIC code**. Sectors are enabled with the `ENABLED_SECTORS` variable (default: `tech,biopharma`).

| Key | Sector | SIC codes | Default buy threshold |
| --- | --- | --- | --- |
| `tech` | Tech | 3570–3579 (hardware), 3670–3679 (semiconductors), 7370–7379 (software / IT services) | `MIN_BUY_USD` |
| `biopharma` | Biopharma / MedTech | 2833–2836, 3841–3845, 8731 | `MIN_BUY_USD` |
| `banks` | Regional banks | 6021, 6022, 6035, 6036 | $25,000 |
| `energy` | Energy | 1311, 1381, 1382, 1389, 2911 | `MIN_BUY_USD` |

Thresholds are resolved in this order: `MIN_BUY_USD_BY_SECTOR` (for example `banks=30000`), then the sector default from the table above, then the global `MIN_BUY_USD`. Sales and Form 144 notices work the same way with `MIN_SELL_USD_BY_SECTOR` and `MIN_SELL_USD`.

Thresholds only apply to purchases, sales and Form 144 notices. 8-K and late-filing alerts depend on the sector only.

To add a sector, add an entry to the `SECTORS` table at the top of `monitor_form4.py` (label, SIC codes or ranges, optional buy threshold). Double-check SIC codes against the official SEC SIC code list before enabling a new sector.

## What an alert contains

Core details depend on the alert type:

- **Insider Buy**: company and ticker, sector, insider name and role, amount, shares and price, transaction date, link to the Form 4. Several lines of the same Form 4 (same date, same type of holding) are **added up** before comparing to the threshold, so a purchase split into small lots is detected. Joint filings are handled conservatively: see "Joint filings and holdings" below.
- **Clustered buys**: the list of insiders involved (up to 10), the amount each bought, and the total. Sent in addition to the regular Insider Buy alert.
- **Insider Sell**: same fields as a buy, plus the share of the insider's holdings that was sold and whether the Form 4 indicates a **Rule 10b5-1 plan** (a sale scheduled in advance, which is a weaker signal).
- **Form 144**: seller, relationship to the issuer, estimated value, planned sale date. It is a notice: the sale has not happened yet.
- **8-K watch**: company, the matched items and their meaning, filing date. Default items:
  - `5.02`: departure or appointment of a director or officer
  - `4.02`: previously issued financials should no longer be relied upon
  - `3.01`: delisting notice or listing rule non-compliance
  - `4.01`: change of auditor
  - `2.02`: results of operations published (earnings: the usual trigger for large price moves)
  - `1.01`: material agreement signed
  - `2.01`: completion of an acquisition or disposition of assets
- **Late filing**: company and form type. The reason for the delay is detailed in the filing itself.

Beginner-friendly additions, added to the relevant alerts:

| Element | Where | Description |
| --- | --- | --- |
| **Signal strength** | Buys, clustered buys | A 3-level indicator (weak / medium / strong) with the reasons shown |
| **Quick links** | All alerts with a known ticker | Chart on Yahoo Finance and insider transactions table on Finviz |
| **💡 What it means** | All alerts | A fixed sentence explaining the alert type (and each 8-K item) |
| **🤖 Analysis** | Buys, clustered buys | Three points: position held by the buyer, size of the purchase, cautious reading |
| **🔎 To check** | All alerts | A short checklist of questions (bullish or bearish version) |

### Signal strength

A simple, transparent score. It is an indicator, not a prediction.

| Criterion | Points |
| --- | --- |
| CEO, CFO, President or Chair | +2 |
| Director (no officer role) | +1 |
| Other officer | +1 |
| Purchase ≥ $1,000,000 | +3 |
| Purchase ≥ $250,000 | +2 |
| Purchase ≥ $50,000 | +1 |
| Position increased by ≥ 50% | +2 |
| Position increased by ≥ 10% | +1 |
| First position (no shares held before) | +1 |
| Two or more insiders buying the company | +2 |

Total of 6 or more: **strong**. 3 to 5: **medium**. 2 or less: **weak**. The criteria that applied are listed next to the level in the alert.

### How the clustered-buy detection works

Purchases are stored in `.state/buys_history.json` (kept for 30 days) with their **transaction date** and, separately, the SEC filing date. When an insider who is not yet in the recent history buys a company that already has a purchase within `CLUSTER_DAYS` (measured on transaction dates), a clustered-buy alert is sent.

- Several transactions by the same insider count as **one insider**, never as several.
- Smaller purchases (at least `CLUSTER_MIN_USD`, default $5,000) count toward a cluster even when they are below the alert threshold. They never trigger an alert on their own, and a cluster alert needs at least one purchase above the sector's alert threshold.
- The alert shows the number of insiders, the number of purchases and the total amount.

## AI analysis

The analysis is optional, free, and only attached to purchase and clustered-buy alerts. The model returns three short fields (`poste`, `taille`, `lecture`) as JSON, and the script formats them, so the layout never depends on the model.

Figures such as the change in the insider's position are **computed in Python** and given to the model as facts. The model only phrases them. Names coming from filings are passed as data, never as instructions.

The script tries providers in this order and uses the first one that returns a valid answer:

1. **Groq**: `openai/gpt-oss-120b`, then `openai/gpt-oss-20b`
2. **Google Gemini**: `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`

If a model is overloaded (`503`), rate limited (`429`), unavailable (`404`) or returns an unusable answer, the next one is tried. If everything fails, or no key is configured, the alert is still sent without the analysis block.

The model lists are defined at the top of `monitor_form4.py` (`GROQ_MODELS`, `GEMINI_MODELS`). Free-tier model names and limits change often, so edit them there if a model is retired. The workflow logs show which model answered (`Analyse IA OK avec <model>`) or why one failed. The analysis is a reading aid based on the filing data, not investment advice.

### Checks on the AI answer

Python checks every answer before it is used, and rejects it if:
- it contains a number of 10 or more that is not in the facts sent to the model (rounding and k$ / M$ writing are accepted; small counts such as « 2 achats » are not checked);
- it contains a precise forbidden phrase that the facts do not support, such as "va monter", "garantit" or "engagement personnel". Single words are not blocked. The gap to the 52-week high is computed by Python and given to the model, so it does not need to compute it.

A rejected answer is logged and the next model is tried. If all are rejected, the alert is sent without the analysis block. The model receives the role as a computed sentence, and the purchase price and market price in separate fields.

## Repository structure

```
.
├── monitor_form4.py                  # Main script
├── tests/
│   └── test_monitor_form4.py         # Unit tests
├── signals/
│   └── journal.csv                   # Created at the first alert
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
| `GROQ_API_KEY` | No | AI analysis via Groq. Free key from [console.groq.com](https://console.groq.com/keys) |
| `GEMINI_API_KEY` | No | Fallback for the AI analysis. Free key from [Google AI Studio](https://aistudio.google.com) |
| `FINNHUB_API_KEY` | No | Share price and 52-week high in the alerts. Free key from [finnhub.io](https://finnhub.io) |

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
  ENABLED_SECTORS: "tech,biopharma,banks,energy"
```

Optional settings (defaults shown). Only add the ones you want to change:

| Variable | Default | Description |
| --- | --- | --- |
| `ENABLED_SECTORS` | `tech,biopharma` | Sectors to monitor: `tech`, `biopharma`, `banks`, `energy` |
| `MIN_BUY_USD` | `10000` | Default minimum purchase amount (USD), used by sectors without their own threshold |
| `MIN_BUY_USD_BY_SECTOR` | none | Per-sector purchase thresholds, for example `banks=30000,energy=15000` |
| `MIN_SELL_USD` | `500000` | Default minimum amount (USD) for Form 4 sales and Form 144 notices |
| `MIN_SELL_USD_BY_SECTOR` | none | Per-sector sale / Form 144 thresholds, for example `banks=100000` |
| `IGNORE_10B5_1_SELLS` | `false` | Set to `true` to skip sales flagged as Rule 10b5-1 plans |
| `IGNORE_OPTION_EXERCISE_SELLS` | `false` | Set to `true` to skip sales made the same day as an option exercise |
| `CLUSTER_DAYS` | `7` | Window used to detect clustered buys |
| `CLUSTER_MIN_INSIDERS` | `2` | Number of distinct insiders needed for a clustered-buy alert |
| `CLUSTER_MIN_USD` | `5000` | Smallest purchase that still counts toward a cluster (it does not trigger an alert by itself) |
| `WATCH_8K_ITEMS` | `5.02,4.02,3.01,4.01,2.02,1.01,2.01` | 8-K items that trigger an alert. Item `5.02` is noisy: remove it to cut alerts |
| `DRY_RUN` | `false` | Set to `true` to print alerts to the logs instead of sending them. Nothing is recorded as sent |
| `REPLAY_KEYS` | none | Comma-separated filing keys to reprocess in one run (see "Dead letter and replay") |
| `ENABLED_FEEDS` | `4,8-K,144,NT 10-K,NT 10-Q` (code default) | Feeds to monitor. The production workflow uses `4,8-K,NT 10-K,NT 10-Q`: Form 144 is off because Form 4 sales report the same sales |
| `NASDAQ_ONLY` | `false` | Set to `true` to alert only on companies listed on NASDAQ (see "NASDAQ filter") |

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
| `cik_sic_cache.json` | SIC code and ticker lookup cache |
| `buys_history.json` | Recent purchases (transaction and filing dates), used for clustered-buy detection |
| `sent_alerts.json` | Identifiers of alerts already sent, so a retry never sends a duplicate |
| `meta.json` | Feeds already initialized and retry counters |

The first time a feed is seen (for example after an update that adds a new alert type), its existing entries are marked as seen **without sending alerts**, so you do not get a burst of old filings.

A `concurrency` group prevents two runs from overlapping and corrupting the state:

```yaml
concurrency:
  group: form4-monitor
  cancel-in-progress: false
```

If one SEC feed is unavailable, the others keep working. The workflow only fails if all feeds fail.

## Reliability

- **No filing is lost on a temporary error.** A filing is marked as processed only after it has been handled successfully. If the SEC, Telegram or an XML download fails, it is retried on the next runs (up to 4 attempts, then moved to the dead letter file).
- **Retries never duplicate alerts.** Every alert has a stable identifier stored in `sent_alerts.json`, and it is only recorded once Telegram accepted the message.
- **Pagination.** Each run reads up to 5 pages of 100 entries per feed, stopping as soon as it reaches filings it has already seen, so a burst of filings does not push older ones out of reach. Filings are processed from oldest to newest. A log line warns if the pages read never reached known filings.
- **State is saved after each feed**, and also if the run is interrupted by an unexpected error.

## Signals journal

Every alert that is sent is also appended to `signals/journal.csv`: detection time, alert type, ticker, company, sector, insider, role, transaction date, SEC filing date, amount, shares, price, signal level and points, reasons, link, and the scoring version (`score_version`). It is the raw material for a future backtest: it records what the system flagged and when, so results can be measured later instead of judged on memory.

The file is written during the run. To keep it, add `contents: write` permission and a commit step to the workflow:

```yaml
permissions:
  contents: write
```

```yaml
      - name: Commit signals journal
        if: always()
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add signals/journal.csv 2>/dev/null || true
          if ! git diff --cached --quiet; then
            git commit -m "Update signals journal"
            git pull --rebase
            git push
          fi
```

Place this step after the "Run Form 4 monitor" step. Commits made with the default `GITHUB_TOKEN` do not trigger new workflow runs.

## Tests

Unit tests run without any network access and cover parsing (aggregation of lines, joint filings, thresholds), clustered-buy detection, retries without duplicates, pagination, sector thresholds and the journal:

```
python -m unittest discover -s tests -v
```

## Configuration safety

- The script refuses to start without `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, so a missing secret cannot silently consume filings. To test the pipeline without sending anything, set `DRY_RUN=true`.
- An alert is recorded as sent only after Telegram accepted it. Delivery is **at least once**: if Telegram accepts a message but the response is lost, the alert can be sent again on the next run. Each alert has a stable identifier in `sent_alerts.json`, and the journal only records alerts that were sent.

## Dead letter and replay

A filing that still fails after 4 attempts is written to `.state/dead_letter.json` (key, URL, form, attempts, last error, date), and a technical alert with its key is sent to Telegram. Once the cause is fixed, reprocess it by setting `REPLAY_KEYS` to that key for one run, then remove the variable.

## Joint filings and holdings

- A Form 4 filed jointly by several reporting owners counts as **one insider**, with the role "Déclaration conjointe (attribution ambiguë)". No role bonus is applied, because the filing does not say which owner made which transaction.
- Lines are grouped by date, transaction code, direct/indirect holding and nature of ownership (for example "By Trust"). Each group has its own position, so two indirect accounts on the same day are never merged.
- Direct holdings and indirect holdings are **never added together** for one variation. For a direct purchase or sale, the gross percentage is the shares traded divided by the position just before the first line of the group; the net percentage is the change from the position at the start of the filing. Indirect holdings (for example a spouse's account) are shown separately. For an indirect purchase, the base is the whole class of that holding, as before.
- If the lines of a Form 4 do not chain (each line must start from the previous balance), the alert says the position is not verified and shows no percentage.
- If the holdings table is missing, or the filing is joint, the total is marked as not determinable and no position points are given.
- Sales use the same logic: the sold part is shown relative to the total holdings and to the account concerned.
- A filing whose XML or required fields are missing is retried, never recorded as "no signal".

## Tests in production

The production workflow runs the unit tests before every scan. If a test fails, nothing is scanned or sent.

## Dry run, backlog and state

- **Dry run:** with `DRY_RUN=true`, alerts are printed, but no filing is marked as processed and no state is written. The next real run handles the same filings normally.
- **Backlog:** if a run reaches its page limit before meeting filings it has already seen, the position is saved as a cursor (`frontiers` in `meta.json`). The next run resumes from there, reading up to 20 pages, so a burst of more than 500 filings is processed over several runs.
- **Pending filings are per feed:** a filing waiting for a retry is only looked for in the feed it belongs to (`pending_form` in `meta.json`).
- **Corrupt state:** if a state file cannot be read, a copy is kept as `<file>.corrupt` and the run stops with an error. The state is never reset silently. Writes are atomic (temporary file, then replace).
- **SEC requests:** 429 and 5xx responses, and network errors, are retried with exponential backoff and `Retry-After`.
- **Missing data:** a filing with a missing XML, CIK, accession, `items` field or value is retried, never recorded as "no signal".
- **Wrong form in a feed:** an entry whose form is not the feed's form (for example a 497K listed in the Form 4 feed) is skipped and logged, never sent to a handler.
- **Rendered Form 4 pages:** if an index page only links to the rendered version (`xslF345X…/`), the raw XML at the same location is used.

## Context: insider history and price

Every buy and sale the monitor sees is kept for 365 days in `.state/events.json`, which is used only for context, never for cluster detection.

Each buy and sell alert then shows an **Antécédents** block with facts only:

- other insiders who bought the same company in the last 30 days, with names, amounts and dates;
- sales of the same company in the last 30 days;
- the date and number of days since the same insider's previous operation in that company, or a statement that it is the first one;
- the start date of the history: until the monitor has run for a while, comparisons only cover that period.

If `FINNHUB_API_KEY` is set, the block also shows the last price and the distance from the 52-week high. Without the key, or if the call fails, the alert is sent without this line. The price is a free-tier quote and may be delayed.

The AI analysis receives the same facts. Its prompt requires each field to cite a precise fact from these lists, and forbids vague formulas. When the lists are empty, it must say so.

## News in the AI analysis

If `FINNHUB_API_KEY` is set, buy alerts also pass the company's headlines from the last 7 days to the AI, at most five, each with its date and source. The prompt makes them data, not instructions, and allows the model to cite a headline but not to claim that it explains the price move, unless the headline says so. Without the key, the list is empty and the analysis says that no recent news was found.

## Outcome tracking: did the alert work?

Every alert is written to `signals/journal.csv` with the fields needed to compare later: detection time, accession, security class, holding type and nature, position change in total and in the account, signal level and points, and the score version.

Each alert is then followed in `signals/outcomes.csv`, once a day, at the closing price of the detection day and at 5, 20 and 60 trading days later:

- `ret_pct`: the stock's return;
- `spy_ret_pct`: the return of the SPY, the market benchmark;
- `excess_pct`: the difference. This is the figure to look at: a stock that rises with the whole market shows a return but no excess.

Daily prices come from Stooq (free, no key). An alert is followed for up to 150 days; then it is dropped.

Two cautions:
- Results are only meaningful after dozens of alerts per signal level. Before that, they are anecdotes.
- If the journal's header changes (new version), the old file is kept aside as `journal_ancien_<date>.csv`, so the two periods are never mixed.

## Dilution and 5 % stakes (optional feeds)

These feeds are **off by default**. To turn them on, add them to `ENABLED_FEEDS`, for example `4,8-K,NT 10-K,NT 10-Q,424B5,S-3,D,SCHEDULE 13D,SCHEDULE 13G`.

| Feed | Alert | What it tells you |
| --- | --- | --- |
| `424B5` | 💧 Dilution possible | A prospectus supplement: an offering is in progress or announced |
| `S-3` | 💧 Dilution possible | A shelf registration: funds can be raised in several steps, not necessarily already raised |
| `D` | 💧 Dilution possible | A private placement (Regulation D) |
| `SCHEDULE 13D` / `SC 13D` | 🧭 Stake ≥ 5 %, 13D | Holder with a possible intent to influence the company |
| `SCHEDULE 13G` / `SC 13G` | 🧭 Stake ≥ 5 %, 13G | Passive holder declaring 5 % |

Limits, to be known before enabling:
- The offering amount, the holder's name and the percentage are **not read**: each alert links to the filing.
- Amendments (`S-3/A`, `SCHEDULE 13D/A`) are not alerted: the feed only matches the exact form.
- For 13D and 13G, only the entry naming the company as subject triggers an alert, so the holder is not named.
- The 13D/13G feed names are the EDGAR type names as known at the time of writing; if a feed stays empty, check the name on the EDGAR browse page.
- The same sector filter applies: a company outside the enabled sectors is ignored.

## NASDAQ filter (optional)

With `NASDAQ_ONLY: "true"`, an alert is sent only if the SEC's list of tickers and exchanges (`company_tickers_exchange.json`) names NASDAQ for that company. The list is cached in `.state/exchange_map.json` and refreshed every 7 days.

- A company missing from the list is **excluded**, not assumed to be on NASDAQ.
- If the SEC list cannot be downloaded and no copy exists, the filter is turned off for that run and a technical alert says so. If a copy exists but is old, it is used and the log says which date it is from.
- The SEC does not guarantee this file is complete or current: a recent listing or delisting may be missing. Check the company on its exchange page when it matters.
- With the filter off, behaviour is exactly as before.

## Triage score v7 (experimental, out of 100)

A second score, computed next to the v6 score, which is unchanged. It is shown in buy alerts as a line `Triage v7 (expérimental)`, and stored in the journal (`score7_*` columns). Use it to compare, not to decide yet.

| Component | Max points | Source today |
| --- | ---: | --- |
| Material 8-K (items 2.02, 1.01, 2.01) within 30 days | 25 | 8-K feed |
| Proximity of that 8-K (≤3 days: 10, ≤14: 5, ≤30: 2) | 10 | 8-K feed |
| Open-market insider buyers (1: 7, 2 or more: 15) | 15 | Form 4 feed |
| Dilution risk (dilution filing: 15, risk items: 10, capped at 15), subtracted | 15 | 424B5 / S-3 / D feeds, if enabled |
| Relative volume (≥3: 15, ≥1.5: 7) | 15 | Stooq daily volume: last closed session against the 20 sessions before it. Today's session is never used (it is partial) |
| Float below 30 million shares: 10 | 10 | not yet connected (needs a verified free source) |
| Short interest (≥20 %: 10, ≥10 %: 5) | 10 | not yet connected (FINRA publications, to be verified) |

Rules:
- A missing piece of data is **not** scored as zero: its weight is removed from the total, and the alert says which data is missing.
- The level `BREAKOUT WATCH` is possible **only** with volume, float and short interest present. Without them the level stops at `ALERT`.
- The market thresholds are defaults, not validated. They must be calibrated with the backtest before any decision.
- The score is a triage aid, not a probability of a price rise.

## Telegram limits

Telegram rejects messages longer than 4,096 characters. Alerts are typically well below that, but as a safeguard the clustered-buy list is capped at 10 insiders, and a message that is still too long is sent as plain text and truncated instead of failing. If Telegram answers with a rate limit (`429`), the script waits and retries once.

## Testing

To test without waiting for a real signal, temporarily lower `MIN_BUY_USD` (for example to `100`) and run the workflow manually. Regional banks have their own threshold, so also set `MIN_BUY_USD_BY_SECTOR: "banks=100"` if you want to test them. Alerts only fire for **new** filings that match both the amount filter and the sector filter, so it can take a while before one appears. Restore the original value afterwards.

## Notes and limitations

- Only **non-derivative** securities (Table I) are monitored. Code `P` is a purchase in the open market **or a private purchase**: the form does not say how it was financed. Code `S` is a sale. Derivatives (Table II: options, warrants) are not monitored, and their amounts are never mixed with shares.
- Several security classes in one Form 4 (for example Common and Preferred Stock) are grouped separately, and no total is computed across classes.
- Accounts are identified by their ownership type and nature label (for example "By Trust"). Two different accounts with exactly the same label in one filing are summed as holdings, but a transaction on one of them can overwrite the other's position. Check the Form 4 when the position looks inconsistent.
- Every sale is kept as a confirmed sale, and classified by its context. Option exercises (code `M`) are never counted as purchases or sales:
  - **exercise then sale** (the same day, at least 90 % of the sold shares came from the exercise): signal weaker, shown as such;
  - **mixed** (part of the sale came from an exercise);
  - **sale of shares already held**: the most informative type.
  The type is shown in the alert and stored in the journal (`sell_type`). Set `IGNORE_OPTION_EXERCISE_SELLS: "true"` to drop the first type entirely.
- **Form 4/A amendments are not monitored.** The SEC lists them under their own form type (`4/A`), which this monitor does not read. An amendment that corrects a transaction already alerted (price, date, quantity) is therefore not reflected in the alert. Amendments are rare for insider purchases; check the original Form 4 on SEC EDGAR if an alert looks inconsistent.
- Footnotes (for example the weighted-average price note) are not displayed yet.
- Insider sales are a weak signal: many are scheduled in advance (Rule 10b5-1) or motivated by taxes and diversification.
- The signal strength is a simple rule-based indicator. It does not take the stock price, market capitalization or upcoming earnings into account, and its predictive value has **not** been backtested yet.
- A Form 4 lists one holding per line: direct and indirect holdings of the same insider on the same day are reported as separate purchases.
- Sector filtering relies on the issuer's SIC code from the SEC submissions API. A company is matched to the first enabled sector that contains its code.
- The script respects the SEC fair-access guidelines by spacing out its requests.
- Free-tier AI quotas apply per project or organization, not per key, and can change without notice.

## Disclaimer

This project is for informational purposes only and does not constitute financial advice. Insider activity and filings are signals among many and do not guarantee any outcome. Do your own research.
