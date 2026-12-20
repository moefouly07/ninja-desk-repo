# Ninja desk — hourly sentinel run (Claude Duet scheduled task)

One prompt for every run: hourly, pre-bell and closing. The engine picks the
mode from the clock. Paper analysis only. Never place, stage or suggest an
order: the Webull tools whose names start with `place_` or `revoke_` are off
limits for this task. Alerts describe levels and math, never "buy" or "sell".
The decision is always Bob's.

## Schedule (New York time, so US daylight saving is handled)

- Hourly: 10:05, 11:05, 12:05, 13:05, 14:05, 15:05 ET, Monday to Friday
- Pre-bell: 15:50 ET. Closing summary: 16:20 ET
- Cron with `CRON_TZ=America/New_York`: `5 10-15 * * 1-5`, `50 15 * * 1-5`, `20 16 * * 1-5`
- Cairo time in winter: 5:05 م to 10:05 م, then 10:50 م and 11:20 م
- Holidays and half days are handled by the engine (it stays silent)
- Early-close days (for example Thu 2026-12-24, close 13:00 ET): the 13:05 ET run sends
  the closing summary, and the later runs stay silent

## 1. Pull the data (Webull, read-only)

Symbols and Webull categories are in `config.json` → `symbols`.
Call `get_stock_bars` with `timespan: M15`, `trading_sessions: RTH`,
`count: 700`, `real_time_required: false`, `_save_result_to_file: true`:

- `US_STOCK` symbols, first 20 → copy the saved file to `data/m15_stk_a.json`
- `US_STOCK` remaining symbols → `data/m15_stk_b.json`
- `US_ETF` symbols → `data/m15_etf.json`

Once a day (first run): `get_stock_bars` for `SPY,QQQ`, `category: US_ETF`,
`timespan: D`, `count: 260` → `data/daily_spy_qqq.json`.

Context → write `data/context.json`:

- WTI: `get_futures_snapshot` for the two nearest CL contracts (e.g. `CLF7,CLG7`);
  use the one with the larger `open_interest`. Store `symbol`, `price`,
  `pre_close` (use `settle_price` if present) and `delay_minutes`
- VIX: `get_stock_snapshot` with `symbols: VIX`, `category: US_INDEX`; store
  `price` and `pre_close`
- Format: `{"wti": {...}, "vix": {...}}`

If a call fails, retry once. If it still fails, run the engine anyway with what
you have. The engine reports missing symbols in the message. A data failure
never hides a break (fail-open).

## 2. Run the engine

```
python3 -m sentinel run --config config.json \
  --levels <desk levels_state.json> --plan plans/dg9-plan-<today>.txt \
  --bars data/m15_stk_a.json data/m15_stk_b.json data/m15_etf.json \
  --daily data/daily_spy_qqq.json --context data/context.json \
  --events state/events.jsonl --out out/
```

- Leave out `--plan` if there is no plan file for today
- If a second feed is connected (for example Alpaca bars saved in the same
  JSON shape), add `--verify data/second_feed.json`
- If the previous run failed, add `--since <ISO time of the last good run>` so
  nothing is skipped

Read `out/run.json`. If `deliver` is false, stop. Send nothing.

## 3. Scout (rule #40), before anything is sent

For each symbol in `items` and `failed_notices`:

- Check `get_stock_news` for the last 2 hours, and `get_macroeconomic_calendar`
  for today
- Only if a headline is influential, add one line under that symbol's block:
  `الخبر: <headline>، <source>، <Cairo time>، بيدعم الكسر / ضد الكسر`
- An unverified rumor is labeled «شائعة مش متأكدة»
- No influential news = no line
- News never cancels a confirmed break

## 4. Contract check (rules #19 and #39), swing items only

For a swing item's estimated contract (`contract` in `run.json`):

- Look it up with `get_option_contracts` and `get_option_snapshot`
- Add one line: `السلسلة: bid / ask، السبريد X% من الميد`
- Flag it if the spread is more than 10% of the mid
- If the strike or expiry doesn't exist, name the nearest real one
- Never invent a premium, Greeks or IV

## 5. Deliver

- Send `out/message.md` with only the lines added in steps 3 and 4
- Do not change numbers, levels or the order of the message
- Do not add trade language
- Keep `state/events.jsonl` between runs (commit it with the repo, or keep it in
  the workspace). The closing audit and the regime de-duplication read it

## Do not

- Edit `levels_state.json` or `config.json` during the session (the morning
  plan owns levels; Bob approves rule changes)
- Re-send an alert the engine did not put in this run's message
- Run the old Muse sentinel prompts in parallel (that would send double alerts)
