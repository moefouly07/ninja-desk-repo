# Morning plan — addendum for the sentinel engine

Add these steps to the existing morning plan task (16:05 Cairo / 09:05 ET).
Everything else in the morning plan stays as Bob approved it.

1. Levels from the official closes:
   - Update `levels_state.json` from yesterday's official closes, for all 30 symbols
   - Per symbol: `pivot`, `support` (nearest first), `resistance` (nearest first),
     `close_date` = yesterday's date
   - Keep notes short (one or two lines). Levels are numbers, not prose
   - The engine warns «مستويات بعض الأسماء من قفل ...» whenever a `close_date` is older than the
     previous trading day
2. Plan block, one file for TradingView (DG9) and the engine:
   - Write `plans/dg9-plan-YYYY-MM-DD.txt` in the DG9 format:
     - first line `DATE YYYY-MM-DD`
     - then one line per symbol: `TICKER NAME=PRICE ...`
   - The same text is pasted into DG9's «Plan block» setting
3. Expected move (optional):
   - For focus names, compute `EM` from the Webull chain: the mid of the
     at-the-money call plus the mid of the at-the-money put, nearest expiry
     on or after today (`get_option_contracts` then `get_option_snapshot`)
   - Add `EM=x` to that symbol's line, labeled as an estimate in the plan text
4. Approved restrictions:
   - When Bob approves a restriction (for example «سكالب MU ممنوع لحد كسر سوينج»), add it under
     `plan_overrides` in `config.json` with `from` / `to` dates and the source file
   - The engine prints it under that symbol's alert as «الخطة: ...»
   - This is the only config edit the morning plan may make, and only for something Bob approved
5. Data refresh: delete yesterday's `data/*.json` so the first hourly run pulls fresh bars.
