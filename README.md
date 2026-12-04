# Flight Price Alert Bot

This bot runs on a schedule and checks cached fares from the Travelpayouts (Aviasales) Data API. When a fare is unusually low, it messages you on Telegram. It is plain Python with no LLM calls and no scraping, and all of it runs on free tiers: **$0/month**.

## How it works

Each run (2×/day, from GitHub Actions cron):

1. Loads `config.yaml` and `state/usage.json`. If `enabled: false`, it stops and makes no API calls.
2. Makes **one Travelpayouts call per route per departure month** (not per day), within a hard monthly cap. Responses are cached inside the run.
3. Keeps the cheapest fare per destination and records it in `state/history.csv` (pruned to 90 days).
4. Checks the alert rules (below) and dedupes them against `state/alerts.json`.
5. Sends one Telegram message listing up to 5 deals, each with Google Flights and Aviasales links.
6. If `serpapi.enabled: true` and budget remains, it also checks the top 1–3 deals live on Google Flights via SerpApi. This is **off by default**.
7. Sends a one-time warning at 80% of any provider cap, plus a monthly "bot is alive" heartbeat.
8. Commits `state/` back to the repo.

### Two price sources
| Source | Covers | How often | Cost |
|---|---|---|---|
| **Travelpayouts** (cached Aviasales searches) | Jakarta → **anywhere** | every run (2×/day) | free |
| **Google Travel Explore via SerpApi** (live Google prices) | Jakarta (CGK) → anywhere in **Japan, Kazakhstan, China** | 2 searches per run, rotating; each country × month re-checked about every 1.5 days | free plan, 250/month; bot caps at 200 (shared) |
| **Google Flights via SerpApi** (exact dates) | Jakarta (CGK) → **Seoul, Tashkent, Casablanca** | 1 search per run, cycling cities and date pairs (depart every 4 days, 7 nights); alerts also show Google's "typical price" range | same quota (~60/month) |

Why the split (tested Dec 2026): Explore returned nothing for South Korea, and for Uzbekistan and Morocco it listed cities but no prices 4+ months out. Exact-date Google Flights searches do return prices for them. Including Halim (HLP) as a departure airport made Google return nothing, so searches use CGK only.

Why two: in a Dec 2026 test, Travelpayouts' cache had almost no fares from Jakarta 4–6 months out (even Jakarta→Singapore returned 0). Its data is what other people searched recently. Travel Explore returns, per search, every destination in a country with Google's current cheapest 1-week round trip, plus its airline and stops. Countries are set in `providers.serpapi.explore.countries` as Google IDs (find others on Wikidata, property "Freebase ID").

Without the `SERPAPI_KEY` secret, the Explore part is skipped and logged. Everything else still runs.

### Current setup
Round trips from **Jakarta (JKT: CGK + HLP) to anywhere**, 5–8 nights, priced in **IDR**. Each destination the API returns (JKT-DPS, JKT-SIN, JKT-NRT, ...) is tracked as its own route with its own "usual" price.

**Rolling windows:** every run **watches** departures 3–6 months after the day of that check, and records them for "usual" prices. Only fares departing **at least 4 months** ahead can trigger an alert or appear in the digest. For example, a check on Dec 4 2026 watches Mar 4 – Jun 4 2027 and alerts only on Apr 4 – Jun 4 2027. Change these with `window.min_months_ahead` / `max_months_ahead` (watch) and `alerts.min_months_ahead` (alert). Watching from 3 months helps because regional Asian fares often bottom out 1–4 months before departure.

**Two result groups, by checked baggage.** The price data has no baggage field, so fares are grouped by airline as a rule of thumb (list in `config.yaml` → `baggage.lcc_airlines`):
1. **🎒 Low-cost, checked bag usually NOT included:** LCCs (AirAsia, Scoot, Jetstar, VietJet, Cebu Pacific, Lion group, Citilink, Super Air Jet) on **international** routes.
2. **🧳 Checked bag usually included:** full-service airlines, **plus LCCs on domestic Indonesian routes**, since LCC domestic fares in Indonesia usually include a checked bag. Toggle this with `domestic_lcc_includes_bag`.

Each group is tracked separately per destination (e.g. `JKT-SIN` vs `JKT-SIN (LCC)`), with its own usual price, dedupe, and up to 5 alerts per message. That way a cheap Scoot fare never hides a deal on Singapore Airlines, and vice versa. Country data for "domestic" comes from Travelpayouts' free `cities.json`, cached monthly in `state/cities.json`.

### What's in each alert
- **City names:** "Jakarta (JKT) → Denpasar (DPS)", from Travelpayouts' free city list.
- **Airline and stops**, plus a baggage note. LCC no-bag fares show an **estimated total with a bag**, e.g. "With bag ≈ 1,500,000 IDR (est. +600,000)". The estimate is per round trip and comes from `baggage.bag_fee_estimate` / `bag_fee_by_airline`. These are rough guesses, so set them to what you see when booking.
- **Other cheap dates:** up to 3 other date pairs for the same destination within 10% of the alerted price (`alerts.alternative_dates`, `alternative_within_pct`).

### Destination filters
"Anywhere" can be narrowed in `config.yaml` → `destinations`. Keep only some `include_regions` (southeast_asia, east_asia, south_asia, oceania, middle_east, europe, americas, africa) and/or `include_countries`, or drop `exclude_countries` / `exclude_cities`. `region_max_price` adds an alert whenever a fare in that region is under your cap, e.g. `{southeast_asia: 2000000}`, which also works before the 2-week learning period ends.

### Weekly digest
Every **Sunday** (the first run that day: 07:00 UTC = 14:00 WIB) you get:
- the 10 cheapest destinations in each baggage group, with dates, airline and how they compare to usual
- the destinations furthest below their usual price
- a **price chart** image of the daily cheapest fare over the last 60 days for the top destinations

To send one now, go to **Actions → Check flight prices → Run workflow** and tick **Send the weekly digest now**. The day and size are set in `digest`.

### Broken-source warning
If the price source returns nothing for **3 runs in a row** (errors or 0 fares), you get one 🚨 Telegram warning, then a ✅ message when it recovers. This tells "no deals" apart from "broken". Runs skipped because of the call cap don't count. The threshold is `health_alert_after_runs`.

Alerts show the **airline name** (e.g. "AirAsia Indonesia (QZ)") and the number of stops. Names come from Travelpayouts' free airline list, fetched at most once a month and cached in `state/airlines.json`. The airline shown is the carrier of the first flight.

### Alert rules
History stores **one row per destination per run**: that run's cheapest fare. Each run, only the cheapest fare per destination is judged.
- **Main rule:** alert when a destination's cheapest fare is **≥30% below its usual price**. "Usual" is the median of that destination's cheapest fares over the last 60 days. A destination is only judged once it has **≥14 days and ≥20 runs** of history, so expect the first alerts about 2 weeks after setup.
- Optional rules, off by default (set a number in `config.yaml` to enable): `max_price` (absolute ceiling, e.g. 3000000), `percentile`, `drop_pct` (drop vs previous run).

**Dedupe:** the same destination is not re-alerted within 7 days unless the price falls a further 5% or more, even if the cheapest dates moved.

## Verified free-tier limits (checked 2026-12-03)

| Service | What I found | Source |
|---|---|---|
| Travelpayouts Data API | Free with an affiliate account token. `GET /aviasales/v3/prices_for_dates` returns the cheapest fares **found by Aviasales users in the last ~48 hours**, so it is cached, not live. The token goes in the `X-Access-Token` header or a `token` param. The rate limit table lists **600** for `/v3/prices_for_dates` (per-minute window, shown in the `X-Rate-Limit-*` headers). | [Data API](https://support.travelpayouts.com/hc/en-us/articles/203956163), [Rate limits](https://support.travelpayouts.com/hc/en-us/articles/4402565416594) |
| SerpApi | Free plan: **250 searches/month**, 50/hour. No card needed, and unused searches don't roll over. This bot caps itself at **200** (80%). | [Pricing](https://serpapi.com/pricing) |
| GitHub Actions | **Public repos: free** on standard runners. Private repos on GitHub Free: **2,000 min/month** included per GitHub's billing docs. (Some third-party posts say late-2026 accounts get a dollar allowance instead of minutes. Check your billing page.) Scheduled workflows in **public** repos are auto-disabled after **60 days** of no repo activity. | [Billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions), [Disable/enable](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/disable-and-enable-workflows) |

**Caveats:** the Travelpayouts support pages blocked automated fetching (HTTP 403), so the endpoint details above come from search excerpts of those pages. Before you rely on them, open the two links in a browser and confirm three things: (a) the `prices_for_dates` params (`departure_at` as `YYYY-MM`, `one_way`, `currency`, `market`, `limit`), (b) whether the `link` field is still returned, and (c) any terms about personal or non-affiliate use. Travelpayouts is an affiliate program, so personal-only use may be against its terms. Check before relying on it long-term.

### Expected usage
- Travelpayouts: routes × months × 2 runs/day × 30 days. "Anywhere from JKT" counts as 1 route (one call per month returns up to 1,000 fares to all destinations), and the 4–6 month window spans 3 calendar months, so that is **~180 calls/month** (cap: 2,000).
- GitHub Actions: about 30–60 s per run × 60 runs, which is **≤ 60 min/month**. That fits easily in a private repo's free allowance, so **a private repo is fine**. A public repo also works, since no secrets live in code and price history is harmless.
- SerpApi (if enabled): ≤ 2 calls per run, and only on runs that produced an alert. Hard cap: 200/month.

## Setup

1. **Telegram bot:** message [@BotFather](https://t.me/BotFather), send `/newbot`, and copy the token. Then send any message to your new bot and open `https://api.telegram.org/bot<TOKEN>/getUpdates`. Your chat id is `result[0].message.chat.id`.
2. **Travelpayouts:** sign up at travelpayouts.com, then go to Profile → **API token** and copy it.
3. **SerpApi** (needed for the 6 countries): sign up at serpapi.com on the **Free** plan and copy the API key from the dashboard. **Do not add a card.** Save it as the `SERPAPI_KEY` secret.
4. **GitHub repo:** create a repo (private or public) and push this folder. Under Settings → Secrets and variables → Actions → *New repository secret*, add:
   `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TRAVELPAYOUTS_TOKEN`, and optionally `SERPAPI_KEY`.
   Then go to Settings → Actions → General → Workflow permissions and make sure "Read and write" is allowed, or rely on the `permissions:` block in the workflow.
5. **(Optional) edit `config.yaml`:** it's already set to Jakarta → anywhere, 5–8 nights, IDR, 30% below usual. Change routes, dates, or thresholds there.
6. **First run:** go to Actions → *Check flight prices* → **Run workflow** (leave "Send a Telegram test message" ticked). Check that you get a Telegram test message (and probably the monthly heartbeat), and that a commit adds `state/history.csv`.

## Local use

```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                              # fill in tokens; .env is gitignored
python main.py --dry-run                          # fetch read-only, print alerts, write nothing
python main.py --dry-run --digest                 # also print this week's digest
python -m unittest discover -s tests -v
```

`--dry-run` prints alerts instead of sending them, skips SerpApi entirely, and writes no state. Its only network activity is the read-only Travelpayouts fetch.

## Guardrails (staying at $0)

| Guardrail | Where |
|---|---|
| Hard monthly call cap per provider (skips the provider and logs it) | `providers.*.monthly_call_cap`, `state/usage.json` |
| 2 runs/day | `.github/workflows/check.yml` cron `0 7,19 * * *` |
| One call per route/month, plus an in-run cache | `main.fetch_all` |
| SerpApi off by default, max 1–3 calls/run, confirms top candidates only | `providers.serpapi` |
| Telegram warning at 80% of any cap (once/month) | `budget_warning_pct` |
| Kill switch | `enabled: false` |
| Keep-alive: state commits each run, plus a monthly API re-enable job, plus a heartbeat message | `keepalive.yml`, heartbeat in `main.py` |
| One retry on errors/timeouts, then log and exit 0. Never loops. | `providers.get_json`, `main.main` |
| 5-minute job timeout | workflows |
| No secrets in code; `.env` gitignored; tokens redacted from logs | `.gitignore`, `providers._redact` |

Never add a payment card to Travelpayouts, SerpApi, or GitHub. Without one, nothing can bill you: at worst a provider refuses calls past its quota.

## Notes and risks
- Fares 4+ months out are searched less often, so the Travelpayouts cache may have fewer of them than for near-term dates.
- Travelpayouts fares are a **cache** of recent user searches. Treat an alert as "worth checking", then confirm the price on the booking site. Fares can vanish fast.
- If your route returns few or no fares (check `state/history.csv` after a few runs), coverage is thin. The fallback is enabling SerpApi within its 250/month free quota. With 1 route, 2 runs/day, and checks only on alert runs, that stays well under the cap.
- "Skip dates already in alert state" saves no API calls here, because calls are already per month and not per date. Dedupe handles the repeat-alert side.
- `state/history.csv` holds one row per destination per run and is pruned to the last 90 days (`history_keep_days`), so it stays at a few MB at most.
- "Anywhere" relies on the API returning fares when `destination` is left out of the request. If the first runs log 0 fares, list specific destinations as separate routes instead (e.g. `DPS`, `SIN`, `KUL`, `BKK`, `NRT`). Each costs ~60 calls/month, still far under the cap.
