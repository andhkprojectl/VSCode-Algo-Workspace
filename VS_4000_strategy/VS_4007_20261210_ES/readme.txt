S4007 - ES futures 1-minute Kalman-RSI strategy
================================================

Folder : VS_4000_strategy/VS_4007_20261210_ES
Design : VS_0001_docs/VS_4007_design.md
Tasks  : VS_0001_docs/TASKS/VS_4007_task.md
Config : config.yaml (sections Strategy, Backtest Test, WalkForward Test, LookAhead Test, MonteCarlo Test)
Data   : MariaDB IBTradingDb.ticker1Min, ticker 'ES' (credentials from VS_0002_config/.env)

Logic summary
-------------
Entry  : Kalman RSI (Wilder RSI of a causal Kalman-filtered close) trigger:
         K1 oversold/overbought cross | K2 midline cross | K3 signal-line cross |
         K4 momentum breakout above krsiHigh (BUY) / below krsiLow (SHORT),
         optionally confirmed by MACD histogram (KM), ATR-normalized linear-
         regression slope (KL) or both (KML), plus a causal ATR15 volatility &
         extension regime filter (minAtr <= atr15 <= maxAtr,
         atr15 > volRatioMin * SMA(atr15), and |Close - kf_close| <= maxKfDistAtr * atr15).
         Signal on completed bar t, fill at Open of bar t+1, 1 contract.
Exit   : stop-loss entry -/+ stopAtrMult*atr15 (same bar allowed), optional
         profit-take entry +/- profitAtrMult*atr15 (<4, baseline 3.5), max hold
         nBars (<=60), RSI trailing exit from signal bar + xBars (E0 disabled |
         E1 rsi14 | E2 Kalman RSI | E3 buffered Kalman-RSI peak ratchet),
         reversal on opposite signal, Friday 17:00 ET week-close flatten.
Session: new entries Monday 18:00 -> Friday 17:00 ET; no Sat/Sun entries.
Capital: USD 40000, commission 14.50 per round trip.

Programs
--------
2 Strategy/S4007_strategy.py              strategyS4007 class + DB/config helpers
3 BackTest/S4007_backtest.py              reference_base + Phase A/B grid + RF/LR gate + S4007_rf_model.pkl
4 Walk Forward Test/S4007_walkforward.py  rolling IIS/OOS with OOS-day gate
5 OtherTest/S4007_lookAhead.py            4-check look-ahead bias verifier
5 OtherTest/S4007_monteCarlo.py           5000-run bootstrap & shuffle Monte Carlo
6 liveTrade/S4007_liveRF.py               mandatory RF-enhanced live trader (IB 1-min data + Futu OpenD orders)

Run (from workspace root, with .venv python)
--------------------------------------------
python backtest.py --strategy S4007
python walkforward.py --strategy S4007
python lookAhead.py --strategy S4007
python monteCarlo.py --strategy S4007
python liveTrade.py --strategy S4007
python -m pytest "VS_4000_strategy/VS_4007_20261210_ES" -q

Live Trade Safety:
Live Trade.liveTrade=false selects Futu SIMULATE (paper account);
Live Trade.liveTrade=true selects Futu REAL (live account);
Live Trade.observeOnly=true runs in zero-order OBSERVE dry-run mode.
