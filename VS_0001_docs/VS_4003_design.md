### FR-4003-6 Live Trading
1. Variable definition
    - atr14 means ATR of last 14 bars
    - atr14_1 means previous bar atr14
    - max14_3 means maximum value atr14 of last 3 bars
    - max14_3_1 means previous bar of max14_3
    - w1 and n1 are configurable parameters in config file
2. trade price (parameter limit_price of function doTrade0)
    - for buy signal, trade price is next bar's open - atr14_1/4
    - for sell signal, trade price is next bar's open
    - for short signal, trade price is next bar's open + atr14_1/4
    - for cover signal, trade price is next bar's open
3. stop loss price (parameter stop_loss_price of function doTrade0)
    - for buy signal, stop loss price is next bar's open - max14_3_1
    - for short signal, stop loss price is next bar's open + max14_3_1
4. profit take price (parameter profit_take_price of function doTrade0)
    - for buy signal, profit take price is next bar's open + w1*max14_3_1
    - for short signal, profit take price is next bar's open - w1*max14_3_1
5. e1 is unused, entry offset is permanently `atr14_1 / 4
6. Yes, stop-loss and profit-take orders placed as broker-side brackets, suppose no need our program to handle. After either stop-loss or profit-take order is filled, program simulate stop loss and profit take event 
7. sell / cover generated for 3 cases
    - stop loss price reach (done by broker side, no need program handle)
    - profit take price reach (done by broker side, no need program handle)
    - n1 bars after buy or short signal, force sell or cover
    - `n1` is the maximum number of completed 1-minute bars that a filled position may remain open. Let `F` be the 1-minute bar containing the confirmed entry fill; `F` counts as bar 0. An unfilled pending entry has no `n1`. If the position is still open at the open of bar `F + n1`, generate SELL for a long or COVER for a short at that bar’s open. For example, `n1=15` and a fill in the 10:00 bar produce an exit at the 10:15 bar open.  
> Repeated same-direction signals do not reset, extend, or defer `n1`. A reversal closes the old trade and starts a new `n1` timer from the new confirmed fill bar. The active `n1` is snapshotted at entry; config reloads do not modify an open trade.
8. After sell or cover, must not enter buy and short in same bar
9. The broker position should always equal the strategy position (fixed 1-contract size, no partial fills per rule 13, no position at startup per rule 10). Tracked engine-only "ghost" positions are NOT mismatches: ghost-adopted trades at startup, suppressed entries under gateTake=false / the session gate, and the stale engine trade left after the Friday flatten are intentional, logged, and dispatch no orders; their later exits are suppressed too. Fatal mismatches (external error: write to log and stop program, same as rule 10) are: an unexpected position or pending order at the broker (including manual/external fills), a broker position that disagrees with a live (non-ghost) strategy position, or a live strategy position that cannot be found at the broker.
10. if live trade program start and there is already an open position or pending order (ES only), write to log and stop program
11. Debug log content: one record per qualifying new-bar event and the minimum fields: bar timestamp/timezone, OHLCV, all four signal values, event/action, position before/after, every `doTrade0` argument, result/error, and order IDs
12. some cases handle
    - BUY occurs while short (same-bar reversal, allowed): one doTrade0 call with two legs — COVER positionSize (closes the short) + BUY positionSize (opens the long, new stop/profit bracket attached to this leg). Net effect equals a single 2x buy order. The old short's bracket is cancelled first (cancel_pending_order).
    - SHORT occurs while long (same-bar reversal, allowed): one doTrade0 call with two legs — SELL positionSize (closes the long) + SHORT positionSize (opens the short, new stop/profit bracket attached to this leg). Net effect equals a single 2x sell order. The old long's bracket is cancelled first (cancel_pending_order).
   - A bracket exit and a new entry signal occur on the same bar. Not allow
13. Since position size is small, ignore parital filled order, assume place order do not happen partial fill
14. reqHistoricalData
    - durationStr. set to 5 minutes
    - whatToShow. set to TRADES
    - useRTH. set to false since trade CME future
    - formatDate. set to 1 (live stream only; ingestion uses formatDate=2 and
      normalizes UTC -> naive US/Eastern; all DB datetime1 values are ET-naive,
      and a trading day is the ET calendar date of the bar timestamp)
15. signal log field refer to C:\Project\ProjectLife\VSCode Algo Workspace DataFile\VS_4003_20260827_ES\liveTrade\S4003_live_signals.log as reference
16. for CME exchange close time, suppose weekly open on Monday and close on Fri. Tue, Wed, Thu trade available 24 hours. Sat, Sun  cannot trade. Mon CME open time and Fri close time set in config file cmeOpenTime, cmeCloseTime. ignore daily maintenance break (17:00–18:00 ET) from Mon to Fri


    