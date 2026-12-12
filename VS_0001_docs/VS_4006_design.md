# Design — S4006 Hong Kong Mark Six Prediction Strategy

This document contains all S4006-specific design. Shared project conventions remain in `PRD.md`; S4006 does not add trading, order, broker, or futures-market requirements to that document.

Status: implemented with 27 passing offline tests under `.venv` and real MariaDB/CLI integration verification. The configured 300-draw walk-forward evaluation and shuffled negative control both return `NO_PREDICTIVE_EDGE`; this is not predictive or betting acceptance. Evidence is recorded at the end of this document.

## FR-4006-1 Objective, Identity, and Scope

- Strategy ID: `S4006`.
- Strategy folder: `VS_4000_strategy/VS_4006_20261128_MarkSix1`.
- Core strategy class: `strategyS4006` in `2 Strategy/S4006_strategy.py`.
- On-demand prediction program: `6 liveTrade/S4006_live.py`.
- Local configuration: `VS_4000_strategy/VS_4006_20261128_MarkSix1/config.yaml`.
- Source table: MariaDB `IBTradingDb.HKMarkSix`, populated by `VS_0006_dataFunc/VS_6007_GetMarkSixDataToDb/F6007_loadMarkSixCsvToDb.py`.
- Objective: use only draws completed before a requested draw to predict the six main balls, `ball_1` through `ball_6`, for that draw.
- Output: `n` distinct candidate rows, each containing `output_num` unique ball numbers. Ball positions are not predicted; the six main balls form an unordered set.
- The directory name `6 liveTrade` is retained for the requested command path, but S4006 is an offline, read-only prediction program. It does not connect to Interactive Brokers, place orders, buy tickets, or run continuously.
- No root `liveTrade.py --strategy S4006` mapping is introduced by the initial implementation. The supported entry point is the direct `S4006_live.py` command in FR-4006-8.

Mark Six draws are intended to be random. Historical patterns, machine-learning confidence, and ensemble agreement are not evidence of a reliable edge unless they beat a uniform-random baseline in leakage-safe out-of-sample testing. The program must never describe its output as guaranteed winning numbers.

## FR-4006-2 Game and Data Semantics

### Draw rules represented by the design

- Balls are drawn without replacement: the six main balls are distinct, and `extra_ball` is distinct from all six.
- The requested game description specifies 48 balls. The existing source history also contains ball 49 and defines a `range41_50` feature. S4006 therefore makes `poolSize` explicit rather than silently dropping or remapping observations.
- The configuration for the current `HKMarkSix` history uses `poolSize=49`, giving valid numbers 1 through 49. An operator selecting `poolSize=48` is asserting a 48-ball dataset; any observed ball outside that range is a validation error.
- The low/high split remains fixed at 24 as requested, even when `poolSize=49`.
- A selection contains at least six numbers and at most `poolSize` numbers.
- For a six-number selection, matching all six main balls is a first-prize line. Matching five main balls plus the extra ball is a second-prize line.
- A selection with more than six numbers represents all its six-number combinations. A seven-number selection contains seven such combinations and can contain both first- and second-prize-winning lines.
- When multiple winning tickets share a prize tier, the prize is divided among the winners. `HKMarkSix` does not contain prize allocations or winner counts, so S4006 cannot calculate actual HKD winnings from `total_sales` alone.

### Source columns

| Column | Meaning and permitted use |
| --- | --- |
| `draw_id` | Non-empty unique draw identifier. Used for target selection, audit metadata, and chronological cutoff; never treated as proof of a ball outcome. |
| `draw_year` | Draw year. Used for ordering and known calendar/regime features. |
| `draw_number_in_year` | Draw sequence within the year. Used for ordering and known seasonal/regime features. |
| `draw_date` | Draw date, stored as a SQL `DATE`. Used for chronological ordering, elapsed-time features, and cutoff checks. |
| `is_snowball_draw` | `1` for a special/snowball draw and `0` for a normal draw. Historical values are lagged context. The target value may be used only when independently known before the draw; it must never be copied from the target outcome row by default. |
| `ball_1` ... `ball_6` | Six main balls. They are historical predictors and multi-label training targets, never ordered prediction targets. |
| `extra_ball` | Seventh ball. It supplies historical context and second-prize evaluation, but is not one of the six main-ball targets. |
| `total_sales` | Total HKD sales for the draw, nullable for old draws. Only lagged values are predictors. It is not a prize amount or winner count. |

All source columns participate in the overall analysis. A particular mechanism may use a documented subset; `draw_id` remains an identifier/cutoff field rather than an arbitrary numeric predictor.

## FR-4006-3 Database Loading and Validation

### Loading

`loadMarkSixData()` loads the complete source history into a pandas DataFrame using one explicit MariaDB connection:

```sql
SELECT draw_id, draw_year, draw_number_in_year, draw_date,
       is_snowball_draw,
       ball_1, ball_2, ball_3, ball_4, ball_5, ball_6,
       extra_ball, total_sales
FROM HKMarkSix
ORDER BY draw_date, draw_year, draw_number_in_year, draw_id
```

- Load credentials with `python-dotenv` from `VS_0002_config/.env`, using `override=False` so existing process environment variables take precedence.
- Connection keys are `DB_HOST`, `DB_PORT`, `DB_USER`, `DB_PASSWORD`, and `DB_NAME`; expected defaults are host `localhost`, port `3306`, user `ibUser1`, and database `IBTradingDb`. Never hardcode a password.
- In MariaDB, database and schema are synonymous. `IBTradingDb` is the target schema/database; `IBDb` in the source prompt is not a second database.
- The query is read-only and has no arbitrary table-name interpolation or row limit.
- Close cursors and connections on success and failure. Importing either S4006 module must not open a database connection or train a model.
- Convert numeric fields with explicit pandas nullable types, convert `draw_date` to a date/datetime representation, and preserve missing `total_sales` as missing rather than zero.

### Validation

`validateMarkSixData(df, poolSize)` rejects invalid input with the offending `draw_id` and field:

1. Required columns are present, `draw_id` is non-empty and unique, and the table is non-empty.
2. Dates are valid; year and draw number are positive integers; snowball flags are exactly 0 or 1.
3. Every ball is an integer in `1..poolSize`.
4. The six main balls are pairwise distinct, and the extra ball differs from every main ball.
5. Non-missing sales are finite, non-negative integers. Missing sales are retained with a separate missingness feature.
6. Chronological ordering is stable and duplicate-free. A stable `draw_id` tie-break is used only if all other ordering keys tie.
7. The requested cutoff leaves enough completed draws for the configured warm-up and minimum training size.

Do not silently deduplicate draws, repair winning numbers, interpolate outcomes, fill missing sales with zero, or discard a row merely because its ball exceeds a misconfigured pool size.

## FR-4006-4 DataFrame Feature Engineering

`addDrawFeatures(df)` returns a copy with the following required columns. All counts cover only `ball_1` through `ball_6`, never `extra_ball`.

| Feature | Exact definition |
| --- | --- |
| `main_sum` | Sum of the six main balls; supporting feature for diagnostics and models. |
| `is_odd` | `main_sum % 2`; `1` means odd and `0` means even. |
| `num_low` | Count of main balls `<= 24`. |
| `num_high` | Count of main balls `> 24`; equals `6 - num_low`. |
| `range1_10` | Count of main balls in inclusive range 1 through 10. |
| `range11_20` | Count in inclusive range 11 through 20. |
| `range21_30` | Count in inclusive range 21 through 30. |
| `range31_40` | Count in inclusive range 31 through 40. |
| `range41_50` | Count in inclusive range 41 through 50, intersected with `1..poolSize`; with 49 balls this means 41 through 49. |

The five range counts sum to six for every valid row. Additional supporting features may include:

- main-ball mean, standard deviation, minimum, maximum, and span;
- odd-ball count, consecutive-number count, adjacent-gap statistics, and repeated numbers from the previous draw;
- pair/triple frequencies and time-decayed per-ball frequencies;
- per-ball rolling occurrence rates, exponential moving averages, current omission gap, mean interarrival time, and hazard estimates;
- lagged `extra_ball` one-hot state and whether a main-ball candidate appeared as the previous extra ball;
- lagged `is_snowball_draw`, rolling snowball frequency, draw year, draw number in year, day-of-week/cyclical calendar features, and days since the previous draw;
- `log1p(total_sales)` and `total_sales_missing`, plus rolling sales statistics, all shifted so sample `t` sees sales only through `t-1`;
- lagged versions and rolling distributions of every required engineered column.

A current draw's ball-derived features describe that draw after its result is known. They are valid labels/analysis fields for that row but valid predictors only for later samples. Every feature matrix entry for target draw `t` must be computed from history ending at `t-1`, plus target metadata independently known before the draw.

## FR-4006-5 Cutoff, Targets, and Leakage Prevention

### Requested-draw cutoff

`splitHistoryByDrawId(df, drawId)` applies these rules before feature construction or fitting:

1. Treat `draw_id` as an identifier, not a lexical date sort key.
2. If the target exists, locate it using the validated chronological order and return only earlier rows as history. The target row's `ball_1..ball_6`, `extra_ball`, `total_sales`, and observed engineered features are sealed and never passed to a predictor.
3. Target `draw_year`, `draw_number_in_year`, and `draw_date` may be used as scheduled metadata. Target snowball status is excluded unless the operator supplies it as independently known pre-draw metadata.
4. If the target does not exist, it must represent the next future draw. Parse its year/draw-number prefix when supported and require it to be later than the latest completed draw; otherwise fail with an ambiguous-cutoff error. All existing rows are then history.
5. The cutoff is applied before computing rolling statistics, scaling, imputation, feature selection, calibration, ensemble weights, or candidate generation.

For the avoidance of doubt, `--draw_id 2026125N` predicts draw `2026125N` using draws strictly before `2026125N`. It does not predict `2026124N`. To evaluate draw `2026124N`, pass `2026124N`; draw 124 and every later row are then excluded. Using all rows before 125 to predict 124 would leak draw 124 itself.

### Supervised representation

- For pool size `P`, target matrix `Y` has shape `(number_of_samples, P)`.
- `Y[t, b-1] = 1` when ball `b` is one of draw `t`'s six main balls, otherwise `0`.
- Every target row therefore contains exactly six ones. The extra ball is not included.
- `X[t]` contains only pre-draw metadata for `t` and lagged/rolling history through `t-1`.
- Mechanisms return one inclusion score/probability per ball, not six mutually exclusive class probabilities.
- After calibration, normalize scores so they are finite, non-negative, clipped to `[0,1]`, and sum to six where an inclusion-probability interpretation is required. Preserve unnormalized diagnostics separately.
- Never use a random train/test split. All validation is expanding or rolling forward in draw order, with any sequence/label horizon purged where necessary.

## FR-4006-6 Ten Prediction Mechanisms

Each mechanism implements a common interface: fit on a past-only training view and return `P` ball scores plus diagnostics. A failed optional mechanism must be reported explicitly; it must not silently disappear from the ensemble or receive a fictitious score.

### M1 — Dirichlet-smoothed frequency model

Estimate each ball's inclusion rate from historical main-ball counts with a symmetric Dirichlet prior centered on `6/P`. Support uniform and exponentially time-decayed counts. If `count_b` is the effective number of appearances, `N` the effective draw count, and `kappa` the prior strength, the posterior inclusion estimate is `(count_b + kappa * 6/P) / (N + kappa)`. This supplies a stable baseline and naturally shrinks sparse histories toward uniform probability.

### M2 — Renewal/interarrival hazard model

For each ball, measure completed intervals between appearances and its current omission gap. Estimate a smoothed discrete hazard `P(appearance at the next draw | elapsed gap)` using only intervals observable at the prediction cutoff. Blend sparse per-ball hazards with the pooled hazard and shrink both toward `6/P`. Right-censor unfinished intervals correctly; never use a later appearance to compute an earlier sample's current gap.

### M3 — Pair/co-occurrence graphical model

Estimate shrunken pair co-occurrence and pointwise mutual information from historical six-main-ball sets. Combine a ball's marginal score with its compatibility to other likely balls. Apply the same pair score when ranking complete candidate sets, penalizing only statistically supported pair patterns. Pair priors and decay are fitted within each training fold to control sparse pair overfitting.

### M4 — Regularized logistic regression

Train one binary logistic classifier per ball using lagged ball-specific history, draw-level engineered features, calendar/regime fields, and lagged sales/extra-ball context. Fit imputation and scaling on training rows only. Use class weighting and regularization selected by chronological validation. Return the sigmoid inclusion probability for each ball.

### M5 — Random Forest

Train a multi-output or one-classifier-per-ball Random Forest on the common tabular feature matrix. Fixed seeds, maximum depth, minimum leaf size, and class weighting control variance and rare-class behavior. Feature importance is diagnostic only, not proof of causation. Hyperparameters are selected using past-only folds rather than the requested target.

### M6 — Gradient-boosted trees

The current configuration explicitly selects scikit-learn `HistGradientBoostingClassifier` with `backend=hist`, so LightGBM is not required. An operator may explicitly select `lightgbm` only after installing that backend. There is no automatic silent fallback. Use chronological validation for tree count, learning rate, leaves, and regularization. Preserve feature ordering and class calibration between training and inference.

### M7 — Sequence neural model

The dependency-light reference implementation uses scikit-learn `MLPClassifier` over a flattened sequence of the last `W` draws. Each draw is encoded by main-ball and extra-ball multi-hot vectors plus its engineered/regime features; only sequences wholly before the target are used. Multi-label outputs estimate main-ball inclusion.

Optional LSTM, GRU, or Transformer adapters may replace the MLP only when a supported deep-learning backend is explicitly installed and configured. They use the same sequence windows, masking, cutoff, and output contract. A missing deep-learning backend is an actionable configuration error when such an adapter is selected. Neural early stopping uses a trailing validation segment inside the training history, never future draws.

### M8 — Bayesian state-space model with EKF

Maintain a latent log-odds state per ball that evolves by a random walk. Observe the six main-ball inclusions after each completed draw and update the state with an extended Kalman filter. Process noise and observation noise are selected on past-only validation. Prediction uses the latent state before the target draw, transformed through the logistic function and adjusted to the six-ball cardinality.

### M9 — Hierarchical Bayesian regime model

Estimate global ball inclusion rates with partial pooling across draw year, draw-number seasonality, and historical snowball context. Regime-level counts shrink toward global estimates, which shrink toward the uniform `6/P` prior. If target snowball status is not independently known, integrate over a target-regime probability estimated from prior draws or omit that target regime; never read its actual target-row value.

### M10 — Chi-square, mutual-information, and anomaly model

Compute rolling per-ball chi-square uniformity statistics, mutual information between past-only features and next-draw inclusion, and standardized anomalies in omission/frequency behavior. Select features and convert the resulting evidence into ball-score adjustments using training-fold calibration only. Multiple comparisons across balls and windows require a documented false-discovery correction. This mechanism measures deviations; its ensemble weight must still be justified out of sample because an anomaly does not itself imply predictive power.

## FR-4006-7 Ensemble and Candidate Generation

### Past-only ensemble

- Generate out-of-sample predictions for every enabled mechanism with an expanding or rolling walk-forward evaluation.
- Start with equal non-negative weights when evaluation history is insufficient. Otherwise learn non-negative weights summing to one by minimizing multi-label log loss or Brier score on earlier OOS predictions only.
- Refit each selected mechanism on all eligible pre-target history, then combine its target scores using weights known at the cutoff.
- Record each mechanism's version, weight, training range, OOS metric, and availability. Do not choose mechanisms or weights because they later match the requested draw.

### Producing `n` rows

`generatePredictions(scores, pairScores, outputNum, n, seed)` follows this contract:

1. Validate `6 <= outputNum <= poolSize`, `n >= 1`, and `n <= comb(poolSize, outputNum)` so `n` unique rows are possible.
2. Form complete selections without replacement. No row contains a duplicate or out-of-range number.
3. Rank candidates using the ensemble's marginal log scores plus M3 pair compatibility and softly weighted structural likelihoods for odd/even, low/high, range, span, and sum features.
4. Structural patterns are soft scoring terms, not hard filters that can silently exclude possible winning combinations.
5. Use a fixed configured seed for any weighted sampling without replacement. Generate a candidate pool larger than `n`, deduplicate complete sets, rank them deterministically, and return exactly `n` rows or fail clearly.
6. Sort numbers ascending within each row and sort rows by descending ensemble score with a lexical number tuple tie-break.
7. When `output_num=6`, rows are candidate six-main-ball sets. When it is larger, each row is an extended selection for covering more combinations; it is not a prediction of more than six actual main balls.

The same database history, target cutoff, configuration, dependency versions, and seed must reproduce the same rows and scores.

## FR-4006-8 Command-Line and Output Contract

Run from the requested directory:

```bash
cd "C:/Project/ProjectLife/VSCode Algo Workspace/VS_4000_strategy/VS_4006_20261128_MarkSix1/6 liveTrade"
python S4006_live.py --draw_id 2026125N --output_num 8 -n 10
```

Arguments:

- `--draw_id`: required non-empty target draw ID, for example `2026125N`.
- `--output_num`: required integer number of unique numbers per output row; minimum 6 and maximum `poolSize`.
- `-n`: required positive integer number of distinct rows to return.

The standard output table contains exactly `n` prediction rows with columns:

- `rank`: 1 through `n`;
- `numbers`: ascending comma-separated ball numbers;
- `ensemble_score`: finite comparison score, not presented as a guaranteed win probability.

Illustrative shape only, not actual model output:

```text
rank,numbers,ensemble_score
1,"1,5,12,19,24,31,40,48",0.000000
2,"2,5,11,19,25,31,39,48",0.000000
```

Print the target ID, last included draw ID/date, training row count, pool size, mechanism weights, seed, and warnings to a separate diagnostic stream or log so they cannot be confused with prediction rows. Invalid arguments, ambiguous cutoffs, insufficient history, unavailable selected backends, database errors, and model failures return a non-zero exit code with an actionable message.

## FR-4006-9 Configuration and Implementation Structure

All model-affecting settings live in the local `config.yaml`, including:

- `poolSize`, low/high cutoff 24, and the five fixed range definitions;
- minimum training draws, rolling/decay windows, and sequence length `W`;
- enabled mechanism names and backend selections;
- model hyperparameters, calibration method, ensemble metric, and minimum OOS samples;
- candidate-pool multiplier, structural-score weights, and random seed;
- optional diagnostic output folder and log level.

Credentials remain only in `.env`/environment variables. Validate the complete configuration before connecting or fitting; do not silently replace unknown mechanisms, invalid numeric values, or unavailable explicitly selected backends.

Suggested implementation boundaries:

- `strategyS4006`: orchestration and immutable feature/model configuration.
- `loadMarkSixData()`, `validateMarkSixData()`, `addDrawFeatures()`, and `splitHistoryByDrawId()`: data and cutoff layer.
- `buildTrainingSamples()`: lagged `X` and multi-label `Y` construction with feature-name metadata.
- A common prediction-mechanism interface and ten versioned implementations under M1–M10.
- `EnsemblePredictor`: OOS weight learning, final fitting, calibration, and diagnostics.
- `generatePredictions()`: deterministic unique candidate construction.
- `S4006_live.py`: argument parsing, explicit startup, calls to the strategy class, output formatting, and process exit status.

The reference dependency profile uses pandas, numpy, mysql-connector-python, python-dotenv, and scikit-learn. M6 defaults to scikit-learn `hist`; LightGBM is optional only when explicitly selected. Ensemble optimization and EKF/chi-square calculations use NumPy/math, with no direct SciPy import in S4006. Any optional deep-learning backend is an additional explicit dependency, not assumed to exist.

## FR-4006-10 Evaluation and Acceptance

### Walk-forward evaluation

Evaluate historical draws one at a time or in non-overlapping forward folds. For target draw `t`, rebuild every data-dependent component using only draws before `t`. Include a final full-history model only for the requested future prediction; it is not mixed into OOS metrics.

Report at least:

- multi-label log loss and Brier score per ball and pooled;
- calibration curves and expected versus observed inclusion rates;
- main-ball hit-count distribution for selection sizes 6 and the configured `output_num`;
- exact six-main-ball match rate and first-/second-prize-winning six-number line counts for retrospective evaluation;
- per-mechanism results, ensemble weights, runtime, training/OOS ranges, and sample counts;
- comparisons against uniform random selection, with confidence intervals and sensitivity to windows, seeds, and hyperparameters.

For pool size `P` and selection size `m`, a uniform selection has expected main-ball hits `6m/P`. The probability that one uniform `m`-number selection contains all six main balls is `comb(m,6) / comb(P,6)`. Use these formulas as the chance baseline rather than claiming that a high model score is itself a win probability.

### Prize-aware limitations

- Evaluate the extra ball separately when counting second-prize lines; it never counts as one of the six main targets.
- For `m > 6`, evaluate all `comb(m,6)` contained lines when reporting first- and second-prize coverage.
- Actual prize HKD, split amounts, profit, and return on investment remain unavailable unless official prize-tier allocations and winner counts are added as separate historical data.
- Multiple candidate rows in one run are correlated selections, so do not multiply single-row win probabilities as though rows were independent.

### Acceptance gates

Before any predictive-edge claim or betting use:

1. All data, cutoff, determinism, CLI, and mechanism contract tests pass.
2. Walk-forward evaluation beats the uniform baseline on predeclared metrics over a sufficiently large, unchanged OOS window.
3. Report uncertainty and multiple-testing effects; a lucky exact match alone is not acceptance.
4. Look-ahead truncation tests pass and no target/future row affects features, model selection, weights, or generated rows.
5. Results are reproducible from recorded configuration and versions.

Failure to beat chance produces a clear `NO_PREDICTIVE_EDGE` research verdict, not a hidden model fallback or a claim of success. Even after statistical acceptance, output remains probabilistic and no winnings are guaranteed.

## FR-4006-11 Verification Requirements

The implementation's automated tests cover:

1. Exact definitions of `is_odd`, `num_low`, `num_high`, and all five range columns, including boundaries 10/11, 20/21, 30/31, 40/41, 24/25, and the configured maximum ball.
2. Validation of duplicate draws, duplicate balls, extra-ball overlap, invalid flags/dates/sales, out-of-range balls, and missing sales.
3. Historical target cutoff: target and all later draws are excluded; future-target cutoff accepts only a genuinely later identity.
4. The concrete 124/125 example: predicting 124 cannot see row 124 or 125; predicting 125 can see 124 but not 125.
5. Full-history-versus-truncated-history parity: prediction for a historical target is identical when later rows are removed before invocation.
6. Lag correctness for sales, snowball, extra ball, and every engineered feature; no current-target outcome contributes to `X`.
7. Target shape and exactly six main-ball labels per training row; all mechanism outputs have length `poolSize`, finite values, and valid bounds.
8. Ensemble weights are finite, non-negative, sum to one, and are learned without target/OOS leakage.
9. Output row count, uniqueness within and across rows, valid range, ascending order, deterministic tie-breaking, and fixed-seed reproducibility.
10. CLI validation and non-zero failures for bad IDs, ambiguous cutoffs, invalid `output_num`/`n`, insufficient history, unavailable selected dependencies, and database failures.
11. Import side-effect checks: no DB connection, training, file writes, or prediction occurs on module import.
12. A real read-only MariaDB integration run compares loaded row count and sample values with `HKMarkSix`, then exercises the documented command without modifying the table.

A uniform/randomized negative control and shuffled-outcome experiment should accompany model evaluation. If S4006 still appears superior only before shuffling or only on training data, report overfitting or leakage rather than promoting the strategy.


## Initial S4006 Implementation Evidence — 2026-11-28 (global interpreter, superseded configuration)

- Implemented local `config.yaml`, `2 Strategy/S4006_strategy.py`, `2 Strategy/S4006_mechanisms.py`, and `6 liveTrade/S4006_live.py` with all M1-M10 mechanisms, causal cutoffs, ensemble weighting, deterministic candidates and walk-forward reporting.
- Offline verification: 26 S4006 pytest tests pass, covering feature definitions, validation, historical/future cutoffs, truncation parity, lagged samples, all mechanism contracts, backend errors, causal fold weights, candidate determinism, CLI behavior and evaluation baselines.
- Real integration loaded 4,412 `HKMarkSix` rows. The documented all-mechanism command for `2026125N --output_num 8 -n 10` returned exactly ten rows and used history only through `2026124N` dated 2026-11-24. Repeating it produced identical rows and scores. Historical target `2026124N` used history only through `2026123N`; database reads before/after were identical.
- OOS ensemble scoring is causal: the first 100-draw fold uses equal weights, fold 2 optimizes on only fold 1, and fold 3 optimizes on only folds 1-2. Final all-OOS weights are used only for the next requested target, not retroactively for OOS scoring.
- Actual 300-draw OOS result: ensemble log loss `0.3717942486` versus uniform `0.3717761799`; mean improvement `-0.0000180687`, 95% moving-block bootstrap interval `[-0.0005227072, 0.0004257482]`. Mean main hits were `0.7766667` versus uniform expectation `0.7346939`; no exact-six, first-prize or second-prize lines occurred. Verdict: `NO_PREDICTIVE_EDGE`.
- The fixed-seed shuffled-outcome control also returned `NO_PREDICTIVE_EDGE`: mean log-loss improvement `0.0003749393`, 95% interval `[-0.0002100095, 0.0010232969]`, with `0.8366667` mean hits versus the same uniform expectation. The positive point estimate is not statistically accepted.
- Report: `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4006_20261128_MarkSix1/otherTestResult/S4006_walkforward_report.json`.
- Verification dependency versions: Python 3.13, pandas 2.2.3, numpy 2.2.3, scikit-learn 1.7.1, SciPy 1.16.0, LightGBM 4.6.0, PyYAML 6.0.2 and mysql-connector 9.7.0. Verified config SHA-256: `7f1208bf8f4c053a64ad599408dac43bd34ccec1a29b455517939a83d02bb103`.


## .venv Dependency Hotfix Evidence — 2026-11-28

- Reported failures were a SciPy `_highspy` import initialization error and `M6 requires the selected 'lightgbm' backend`. The project `.venv` did not contain LightGBM. SciPy imports passed on the diagnostic retry, but S4006 no longer imports SciPy directly.
- Replaced SciPy SLSQP ensemble optimization with deterministic projected-gradient optimization in NumPy, logistic helpers with NumPy, and the one-degree-of-freedom chi-square survival calculation with `math.erfc`. Added a direct optimizer regression test.
- Changed `Strategy.gradientBoosting.backend` to `hist`, selecting scikit-learn `HistGradientBoostingClassifier` explicitly. LightGBM remains optional only when deliberately configured and installed; no silent fallback exists.
- Verified `.venv/Scripts/python.exe` module/config loading and the exact reported command with `--draw_id 2026125N --output_num 8 -n 15`: exit code 0, exactly 15 unique eight-number rows, all 4,412 draws through 2026124N, runtime 4m58s.
- Current `.venv` verification versions: Python 3.13.0, NumPy 2.4.6, pandas 3.0.3, scikit-learn 1.9.0, PyYAML 6.0.3, mysql-connector-python 9.7.0 and python-dotenv 1.2.2. LightGBM is absent and not required by the current config. Current config SHA-256: `e62d7ee23da15c3fa065b1c96271a1070fff282f99762fe7700215ffe6169d92`.
- Current `.venv` regression result: **27 passed** in 7m06s during concurrent evaluation. The fresh 300-draw evaluation completed successfully in 7m52s and overwrote the configured JSON report.
- Current evaluation: ensemble log loss `0.3719090488` versus uniform `0.3717761799`; mean improvement `-0.0001328688`, 95% interval `[-0.0006604863, 0.0003368072]`; mean main-ball hits `0.7733333` versus uniform `0.7346939`; zero exact-six/first-/second-prize lines. Verdict remains `NO_PREDICTIVE_EDGE`. Initial global-interpreter metrics above are historical only.
