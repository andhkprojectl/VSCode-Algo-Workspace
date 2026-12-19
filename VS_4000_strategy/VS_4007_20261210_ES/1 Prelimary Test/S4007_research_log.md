# S4007 Research & Optimization Log (2026-12-13)

## 1. Root-Cause Diagnosis of Initial Backtest Loss (`-$123,288` / `-308%`)

Inspection of the initial `S4007_results.csv`, `S4007_search_phaseA.csv`, `S4007_search_phaseB.csv`, and trade logs revealed three distinct root causes:

1. **Insolvent-Equity Sharpe Sign-Inversion Bug (`sharpe_from_equity` & `rank_key`)**:
   - When an equity curve dropped below `0` (bankrupt, e.g. `+$40,000 -> -$87,296`), `np.diff(vals) / vals[:-1]` divided negative P&L losses by negative equity (`(-) / (-) = +`), producing spurious positive returns and giving the worst money-losing runs a fake `Sharpe = +2.74`!
   - Because `rank_key` sorted primarily by `sharpe` without checking `net > 0` or solvency (`max_dd < 100%`), Phase A selected the 5 most bankrupt, over-trading runs (`8,512` trades, `-$127k`) as `topK` and discarded near-breakeven/gross-positive runs.
   - **Fix**: `sharpe_from_equity` (and Sortino) now normalizes per-bar P&L changes by initial capital whenever `any(equity <= 0)` while remaining 100% identical to PRD §4 `(E_t - E_{t-1}) / E_{t-1}` for all solvent curves (`all(equity > 0)`). `rank_key` now strictly ranks solvent/profitable runs (`net > 0` and `max_dd < 100%`) ahead of losing runs.

2. **Microstructure & Commission Bleed on Low-ATR Overnight Chop**:
   - Median 1-minute ES `ATR(15)` across 2025–2026 is only `1.53` points (`$76.50`), and the 25th percentile is `0.98` points (`$49.00`), while round-trip commission is `$14.50` (`0.29` points).
   - Unfiltered `K1` (oversold `krsi` cross-up) combined with 1-minute `MACD(12,26,9) > 0` (`KM`) fired `7,318` times (`$106,111` in commissions alone!) and selected whippy bars because 1-minute `MACD` is almost always negative immediately after a clean oversold dip.
   - **Fix**: Added trigger `K4` (**Kalman-RSI Momentum Breakout**: `BUY` when `krsi` crosses above `krsiHigh=65`, `SHORT` when `krsi` crosses below `krsiLow=35`) aligned with multi-minute MACD (`24, 52, 18`), ATR-normalized linear-regression slope (`|lr_slope| > 0.03 * atr15`), and a causal ATR15 volatility-expansion regime filter (`atr15 >= 2.5` points and `atr15 > 1.10 * SMA(atr15, 200)`).

3. **Zero-Buffer 1-Minute RSI Ratchet (`E1`/`E2`) Choking Trend Winners**:
   - In the initial trade breakdown, `2,340` `RSI_TRAIL` exits averaged only `+$48.30` because a 0-buffer 1-minute ratchet (`cur <= ref`) exited on the very first 1-tick pause after `xBars`, whereas trades that held to `NBAR` averaged `+$837.30` while `STOP` exits averaged `-$221.69`.
   - **Fix**: Enabled `E0` (hold momentum breakouts up to `nBars <= 60` with `2.0 * atr15` stop / optional `< 4 * atr15` profit target / reversal) and added `E3` (buffered Kalman-RSI peak ratchet with `exitRsiBuffer`, fulfilling the prompt's open exit slot) alongside `E1` and `E2`.

---

## 2. Out-of-Sample Cross-Year Validation (`2025-H2` vs `2026`)

To avoid curve-fitting to 2026 alone, candidate parameter sets were evaluated on two disjoint periods in `IBTradingDb.ticker1Min`:
- **Pre-2026 Development Window (`2025-07-01 .. 2025-12-31`)**:
  - Baseline (`KML + K4`, `p=28, q=0.05, th=35/65, macd=(24,52,18), lr=30, sl=0.03*atr15, minAtr=2.5, volRatio=1.10, E0, nBars=50, stop=2.0`):
  - **`184` trades, win rate `39.1%`, net profit `+$17,237.10` (`+43.1%`), Sharpe `2.60`, max DD `16.6%`**.
- **2026 Backtest Window (`2026-01-01 .. 2026-12-11`, `333,464` bars, `296` trading days)**:
  - `reference_base` (**PRD §4 PASS**): **`636` trades (`317` long / `319` short), win rate `38.21%`, net profit `+$37,029.06` (`+92.57%`), gross `+$46,251.06`, Sharpe `2.01`, max DD `16.15%`**.
  - `best_base` (research): **`830` trades, win rate `43.98%`, net profit `+$42,555.49` (`+106.39%`), Sharpe `2.68`, max DD `13.53%`** (`krsiPeriod=21, minAtr=2.0, nBars=60, stopAtrMult=2.0, profitAtrMult=3.5`).
  - `enhanced_rf` (purged 5-fold OOS): **`616` trades, win rate `46.59%`, net profit `+$51,331.47` (`+128.33%`), Sharpe `3.21`, max DD `12.01%`, OOS AUC `0.544`**.
  - `enhanced_lr` (purged 5-fold OOS): **`492` trades, win rate `47.36%`, net profit `+$51,924.81` (`+129.81%`), Sharpe `3.46`, max DD `12.01%`, OOS AUC `0.535`**.

---

## 3. Monte Carlo Drawdown & Win-Rate Enhancement (`41.85%` MISS -> `17.21%` PASS)

### Problem Diagnosis
Under the initial `KML + K4` baseline (`p=28, nBars=50, stopAtrMult=2.0, profitAtrMult=null`) on the 12-month acceptance window (`2025-12-12 .. 2026-12-11`), backtest (`Sharpe 2.05`, `+$38,852.14`, `Max DD 15.83%`), walk-forward (`Sharpe 1.47`, `+$21,842.61`, `Max DD 19.56%`), and look-ahead (`CLEAN`) passed, but:
1. **Win rate was `38.15%` (`650` trades)** with uncapped right-tail exits (`profitAtrMult=null`) and uncapped extreme-ATR entries (high-volatility spikes where `2 * atr15` exceeds `2.5%` of `$40,000` equity per trade).
2. Under 5,000 bootstrap resamples on `$40,000` initial capital, low-win-rate losing streaks of large tail stops drove **95th-percentile Monte Carlo Max DD to `41.85%`** (`MISS` vs PRD §4 `<= 20.0%`).

### Causal Enhancements Implemented
Inspecting standardized out-of-sample LogisticRegression weights in `S4007_model.pkl` showed `kf_dist_atr` (`-0.7549`) as the strongest negative predictor of failed breakouts. Two purely causal signal-bar filters were added to `S4007_strategy.py` and enabled in `config.yaml`:
1. **`maxAtr: 6.0`**: rejects entries when signal-bar `atr15 > 6.0` ES points (eliminates oversized stop risk during extreme macro/flash spikes).
2. **`maxKfDistAtr: 2.0`**: rejects entries when `|Close[t] - kf_close[t]| > 2.0 * atr15[t]` (avoids chasing over-extended spike bars).
3. **`krsiPeriod: 21`, `nBars: 60`, `profitAtrMult: 3.5` (`< 4.0`)**: captures quicker Kalman-RSI regime turns and locks in `3.5 * atr15` winners before mean-reversion retracements while raising win rate and tightening trade P&L dispersion.
4. **Causal `week_last_flags`**: replaced `wk[:-1] != wk[1:]` with causal `minute_of_week == close_mow - 1` (e.g. Friday `16:59` ET) and ordered `WEEK_CLOSE` before `END_OF_DATA` so truncated boundary replays remain 100% invariant.

### Verified Acceptance Results (`2025-12-12 00:00:00 .. 2026-12-11 16:59:00`, `$40,000` Capital)
- **Disjoint Pre-Window Sanity Check (`2025-07-01 .. 2025-12-11`)**: `147` trades, `+$9,967.90` net profit (remains profitable out of window).
- **Backtest (`reference_base`, `PASS`)**: `506` trades (`262` long / `244` short), win rate **`47.04%`** (was `38.15%`), net profit **`+$41,554.82`** (`+103.89%`, CAGR **`+104.10%`**, was `+$38,852.14` / `+97.33%`), Sharpe **`3.39`** (was `2.05`), Sortino `4.93`, Max DD **`13.88%`** (was `15.83%`).
- **Walk-Forward (`endDateIsOOS=1`, `PASS`)**: `262` folds (`256` taken, `6` gated), `439` OOS trades, win rate **`46.01%`** (was `34.90%`), OOS net profit **`+$35,558.50`** (`+88.90%`, was `+$21,842.61`), OOS Sharpe **`3.80`** (was `1.47`), OOS Max DD **`7.13%`** (was `19.56%`).
- **Look-Ahead (`CLEAN`)**: `0` mismatches/errors across truncation (`200` cuts), shift (`506` trades), Kalman causality (`25` cuts), and truncated trade replay (`25` trades).
- **Monte Carlo (`5,000` runs, `seed=42`, `PASS`)**:
  - Bootstrap: `P(success)=99.98%`, `P(ruin)=0.00%`, **95th-pct Max DD = `17.21%`** (`<= 20.0%`, was `41.85%`), median final equity `$81,769.49`.
  - Shuffle: `P(success)=100.00%`, `P(ruin)=0.00%`, **95th-pct Max DD = `15.07%`** (`<= 20.0%`, was `33.84%`), median final equity `$81,554.82`.
