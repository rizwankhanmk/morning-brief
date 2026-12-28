# morning-brief

A Claude scheduled task that emails me a morning brief every day and archives each issue in this repo.

Each issue has: the weather for Singapore and Navi Mumbai, a one-line "today" of what to watch, a "still developing" strip for running stories, AAPL, GOOGL and DBS closes with Coca-Cola and On Holding on a second row, Apple news, four stories each from Singapore, India and the world, a daily explainer that teaches one idea from the news, a paragraph on AI in Singapore, and eight AI stories from around the world. Weekends are lighter. Mondays add a startups roundup, Fridays open with the week in five, Sundays with the week ahead. Up to three items a day carry a "for you" line drawn from `profile.json`; shaky items carry a confidence tag.

Every issue names one person behind one story, the "You could" lines open doors rather than explain relevance, the day's most surprising story leads its section, Monday opens with a note about what the week is for, every fourth Saturday sets a weekend build with a deadline and the next Saturday asks how it went, and the first of each month shows your own arc: explainers read, builds shipped, quiz and call records. Weekday issues carry three India and three World stories, not four, to make room. The subject line is the date plus the sharpest fragment of the day, never the same twice. Each issue also carries a quote of the day, seven-day sparklines under the prices and a line of how the holdings have moved since the oldest issue in the archive, a Monday prediction ("Call it", scored on Sunday against your own reply), the odd one on Wednesdays, corrections when yesterday got something wrong, and a lighter shape during exam weeks you list in `profile.json`. Each issue also carries one number of the day with a small bar, a sign-off line, closure on stories that have ended ("Whatever happened to"), a Friday quiz with Sunday answers and a running score, "one thing to try this weekend" on Saturdays, an issue number in the footer and a milestone line every 25 issues. Reply `ask <question>` and the next issue opens with a two-paragraph answer.

You steer it by replying to any issue: "more India business", "follow Zhipu", "stop the Apple rumours", "less World". The next run reads replies and applies them.

Every issue is also written as a six-line chat digest and a two-minute spoken script, and the `briefs` branch carries `docs/index.html`, a searchable archive with thread timelines and price charts.

The design never changes between issues: it lives in `template.html`, and `build.py` only fills in the content.

## Set-up (about 15 minutes, once)

### 1. Put these files on GitHub

Create a new repository called `morning-brief` (private, because `sources.json` holds the recipient address), then from this folder:

```
git init
git add .
git commit -m "morning brief: template, builder, prompt"
git branch -M main
git remote add origin https://github.com/rizwankhanmk/morning-brief.git
git push -u origin main
```

Put your address in `recipient` in `sources.json`.

### 2. Create the scheduled task

1. Go to https://claude.ai/code/routines and click **New task**, then **Set up manually**.
2. Name it `Morning brief`.
3. Prompt: the single line `Read PROMPT.md in this repository and do the job it describes.` The real instructions live in `PROMPT.md`, so later edits on `main` take effect without touching the task.
4. Model: Opus gives the best writing. Sonnet is the cost-saving option now that the builder enforces the length rules; try it for a week and compare.
5. Trigger: **Schedule**, daily, **7:15 am** Singapore time. Keep it on a minute no other task of yours uses; two tasks on the same minute have coincided with missed runs.
6. **Advanced settings > General > Repository**: select `rizwankhanmk/morning-brief`.
7. **Cloud environment**: click the environment name, open its settings, set **Network access** to **Full**. (The default only allows package registries, so the news sites would be blocked. You can tighten this to a custom list later; the hosts are in `sources.json` plus `query1.finance.yahoo.com`, `api.met.no` and `api.open-meteo.com`.)
8. **Connectors** tab: keep **Gmail**, remove everything else.
9. **Notifications**: turn on both push and email, so a run that could not send still reaches you.
10. Click **Create**, then **Run now** on the task page.

### 3. Check the first run

Open the run from the task page and read the transcript. A green tick only means the session finished; the last message says whether the brief was pushed and the email went out. If a feed was blocked you will see it there.

Then check your inbox, and look for the `briefs` branch on GitHub.

## How a run works

`fetch.py` pulls the weather, the five quotes and every feed in one call and prints a digest. The run reads your replies and the memory files from the `briefs` branch, picks the stories from the digest, reads only those article pages (`fetch.py article`), writes the day's JSON plus `threads.json` and `preferences.json`, builds, prunes, rebuilds the archive page, pushes and sends. About 15 to 20 tool calls.

## The archive page

`docs/index.html` on the `briefs` branch is a single file with every issue of the last month, full-text search, the running threads and price charts. Open it from a local clone, or turn on GitHub Pages for the `briefs` branch with `/docs` as the folder (GitHub Pages on a private repository needs a paid GitHub plan; the file works fine opened locally).

## How a run protects itself

- It stops before doing anything if `briefs/DATE.json` already exists on the `briefs` branch, so a manual "Run now" and the schedule cannot both send.
- It pushes the archive before it sends the email, so a missing Gmail connector costs you the email but never the issue.
- The builder prints warnings for wrong counts, short or long summaries, homepage links, misspelled outlet names and stories repeated from the previous day, and the prompt tells the run to fix them before sending.

## Price alerts

`sources.json` lists a watch list (Apple, Alphabet, Coca-Cola, On Holding, Microsoft, Johnson & Johnson, Procter & Gamble, Visa, Berkshire Hathaway, DBS). Each run checks every close against its 52-week low. A new low, a close within 3 percent of the low, or a 5 percent fall in a day puts a red alert block at the top of that morning's issue, prefixes the subject with "Alert AAPL |", and sends a push notification. The lows are cached in `briefs/watch.json` and refreshed weekly from a year of history; edit the list or the thresholds in `sources.json`.

## Prices

`fetch.py` asks Yahoo first. Cloud addresses are rate-limited there, so it falls back to a keyed provider. Any one of these free keys works; set it as an environment variable on the task's cloud environment (open the task, click the environment name, add the variable):

| Provider | Variable | Where to get the key | Covers |
| --- | --- | --- | --- |
| Alpha Vantage | `ALPHAVANTAGE_API_KEY` | alphavantage.co/support/#api-key, one form, key shown instantly, 25 calls a day | AAPL, GOOGL, probably DBS; not the indices |
| EODHD | `EODHD_API_KEY` | eodhd.com, sign up, 20 calls a day | all five, symbols to confirm on the first run |
| Twelve Data | `TWELVEDATA_API_KEY` | twelvedata.com, sign up, 800 calls a day | all five, symbols to confirm on the first run |

Quotes a provider cannot serve show under FAILURES in the run's transcript and fall back to the run's WebFetch tool on the Yahoo page, then web search, which works but costs a few turns and gives a less precise STI figure.

## Weather

The top line shows today's high and low for Singapore and Navi Mumbai with a weather emoji, fetched from Open-Meteo (free, no key). met.no is the primary source and Open-Meteo the fallback, because Open-Meteo rate-limits the shared cloud address most mornings; both are in `sources.json`.

## Changing the design or the rules

Edit `profile.json` to change what the "for you" lines and the Today line pay attention to. Edit `template.html` (and the few colour tokens at the top of `build.py` if you change colours), run `python3 build.py briefs/2026-10-21.json`, open the HTML, and commit to `main`. The next run picks it up. The content rules are in `PROMPT.md` and `CLAUDE.md`; the expected counts and word ranges are near the top of `build.py`.

## Where things land

- `briefs/YYYY-MM-DD.json` — the day's content
- `briefs/YYYY-MM-DD.html` — the email as sent
- `briefs/YYYY-MM-DD.txt` — plain-text version

Daily runs push to the `briefs` branch, so `main` only ever contains changes I made myself. Each run also removes issues older than 30 days from that branch (`prune.py`), so the branch holds about a month of briefs; older ones remain in git history. The `briefs` branch also carries an old copy of the builder and template; that is harmless, because each run builds on a fresh checkout of `main` before switching branches to commit.
