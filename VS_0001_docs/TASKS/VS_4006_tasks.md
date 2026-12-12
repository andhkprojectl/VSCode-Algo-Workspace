# TASKS — Build Order of strategy in folder VS_4006_20261128_MarkSix1

This file owns S4006 implementation targets, concrete paths/commands, verification evidence and acceptance under `VS_0001_docs/VS_4006_design.md`. The shared `VS_0001_docs/TASKS.md` is intentionally unchanged; do not add S4006 trading-mode or Interactive Brokers requirements to it.

All 17 implementation, verification and research-review tasks are complete as of 2026-11-28. Research completion is not predictive acceptance: the actual and shuffled-control verdicts are both `NO_PREDICTIVE_EDGE`. Evidence is summarized below and in `VS_0001_docs/VS_4006_design.md`.

## Phase 0 — Foundation

- [x] T0.1 Create `VS_4000_strategy/VS_4006_20261128_MarkSix1/config.yaml` from design FR-4006-9. Include `poolSize=49` for the current `HKMarkSix` history, the fixed low/high and range definitions, training/warm-up limits, mechanism/backend selections, model hyperparameters, calibration/ensemble settings, candidate generation, random seed and diagnostics. Validate the complete configuration before DB access or fitting. Keep all credentials in `VS_0002_config/.env`; a selected `poolSize=48` must reject rows containing larger balls rather than discard them.

## Phase 1 — Strategy Data and Leakage-Safe Samples

- [x] T1.1 Implement `VS_4000_strategy/VS_4006_20261128_MarkSix1/2 Strategy/S4006_strategy.py` with one `strategyS4006` class and side-effect-free imports. Implement `loadMarkSixData()` and `validateMarkSixData()` under design FR-4006-3: read all required `IBTradingDb.HKMarkSix` columns in stable chronological order through the shared DB environment contract, close connections on every path, preserve nullable sales, and reject duplicate draws, invalid dates/flags, duplicate/out-of-range balls, extra-ball overlap and invalid sales with actionable row/field errors.
- [x] T1.2 Implement `addDrawFeatures()` under design FR-4006-4. Add `main_sum`, `is_odd`, `num_low`, `num_high`, `range1_10`, `range11_20`, `range21_30`, `range31_40` and `range41_50` using only the six main balls. Add the documented lagged ball, extra-ball, snowball, calendar, sales, omission, pair and rolling features needed by enabled mechanisms. Verify exact range boundaries, six-ball count totals and that current-draw outcome features are predictors only for later draws.
- [x] T1.3 Implement `splitHistoryByDrawId()` and `buildTrainingSamples()` under design FR-4006-5. Locate historical targets chronologically rather than lexically, seal target/future outcomes, accept only genuinely later unseen target identities, and apply the cutoff before every data-dependent operation. Build lagged `X` and pool-wide multi-label `Y` with exactly six main-ball positives per sample; exclude the extra ball from `Y`. Cover the concrete 2026124N/2026125N rule and full-history-versus-truncated-history parity.

## Phase 2 — Ten Prediction Mechanisms

- [x] T2.1 Implement the common fit/predict contract and diagnostics required by design FR-4006-6, then add M1 Dirichlet-smoothed frequency, M2 renewal/interarrival hazard and M3 pair/co-occurrence models. Each returns exactly `poolSize` finite ball scores, uses only history available at its cutoff, handles sparse data through documented shrinkage, and preserves M3 pair scores for complete-candidate ranking.
- [x] T2.2 Add M4 regularized logistic regression, M5 Random Forest and M6 gradient-boosted trees under design FR-4006-6. Use chronological validation and training-only imputation/scaling/calibration. Support the explicitly configured scikit-learn histogram backend (current default) or optional LightGBM backend for M6 without silent fallback; preserve feature names/order, fixed seeds, per-ball probabilities and model diagnostics.
- [x] T2.3 Add M7 sequence prediction under design FR-4006-6 using the scikit-learn multi-label MLP reference over flattened, past-only sequences of length `W`, including main/extra multi-hot and engineered/regime inputs. Use training-internal trailing validation for early stopping. Keep optional LSTM/GRU/Transformer adapters explicit and fail clearly when a selected deep-learning backend is unavailable.
- [x] T2.4 Add M8 Bayesian state-space/EKF, M9 hierarchical Bayesian regime and M10 chi-square/mutual-information/anomaly models under design FR-4006-6. Prevent later appearances, target snowball status and future feature-selection statistics from leaking into predictions. Record state/noise or shrinkage settings, M10 multiple-comparison handling and per-mechanism OOS evidence.

## Phase 3 — Ensemble, Candidate Generation and Evaluation

- [x] T3.1 Implement `EnsemblePredictor` under design FR-4006-7. Produce expanding/rolling past-only OOS predictions, learn finite non-negative weights summing to one on earlier OOS data only, use equal weights only for the documented insufficient-history case, refit selected mechanisms on eligible pre-target history and record mechanism versions, availability, training ranges, metrics and weights. Never select weights using the requested target.
- [x] T3.2 Implement `generatePredictions(scores, pairScores, outputNum, n, seed)` under design FR-4006-7. Validate all argument bounds and combinatorial feasibility; return exactly `n` unique rows with `output_num` unique in-range ascending numbers per row. Combine marginal, pair and soft structural scores without hard outcome filters, use deterministic sampling/ranking/tie-breaking, and reproduce identical output for identical inputs/configuration/versions.
- [x] T3.3 Implement the walk-forward research evaluation under design FR-4006-10. Report log loss, Brier score, calibration, hit distributions, exact-six matches, first-/second-prize line coverage, per-mechanism and ensemble results, runtime and exact train/OOS ranges. Include uniform chance formulas, uncertainty/multiple-testing analysis and window/seed sensitivity. For selections larger than six, inspect all contained six-number lines and evaluate the extra ball separately; do not infer HKD prizes or ROI from `total_sales`.

## Phase 4 — On-Demand Prediction CLI

- [x] T4.1 Implement `VS_4000_strategy/VS_4006_20261128_MarkSix1/6 liveTrade/S4006_live.py` under design FR-4006-8 as a thin, side-effect-free entry point to `strategyS4006`. Support the required direct command without adding a root `liveTrade.py` mapping or any IB/order behavior:

  ```bash
  cd "C:/Project/ProjectLife/VSCode Algo Workspace/VS_4000_strategy/VS_4006_20261128_MarkSix1/6 liveTrade"
  python S4006_live.py --draw_id 2026125N --output_num 8 -n 10
  ```

  Require `--draw_id`, `--output_num` and `-n`; emit exactly `n` CSV prediction rows with `rank,numbers,ensemble_score`; send cutoff/training/weight/seed diagnostics separately. Return non-zero with actionable errors for invalid arguments, ambiguous cutoffs, insufficient history, unavailable selected dependencies, DB failures and model failures. Never claim guaranteed winnings.

## Phase 5 — Automated and Integration Verification

- [x] T5.1 Add pytest coverage for design FR-4006-11 data contracts: every required feature and boundary, source validation, missing sales, historical/future cutoffs, the 124/125 example, truncation invariance, all lagged fields, target shape/cardinality and import side effects. Use synthetic data with independently calculated expected values.
- [x] T5.2 Add pytest coverage for all ten mechanism output contracts, backend failures, calibration/training isolation, ensemble weight constraints and OOS isolation, candidate uniqueness/order/bounds/reproducibility, and CLI validation/error exit paths. Include a fixed-seed independent replay rather than checking only that models can be imported.
- [x] T5.3 Run a real read-only MariaDB integration check and the documented T4.1 command. Compare loaded row count/sample values with `HKMarkSix`, verify that the table is unchanged, confirm exact output row counts and reproducibility, and test a completed historical draw plus a future draw. Record dependency versions, configuration hash/values, target/cutoff, runtime and output evidence without storing credentials.

## Phase 6 — Research Acceptance

- [x] T6.1 Run the predeclared S4006 walk-forward acceptance under design FR-4006-10 on a fixed, sufficiently large OOS window. Compare against uniform and randomized/shuffled-outcome negative controls, report confidence intervals and multiple-testing effects, and record either predictive-edge acceptance or `NO_PREDICTIVE_EDGE`. A training-only advantage, isolated lucky match or failed leakage test is not acceptance; no real-money/betting claim follows from code completion alone.
- [x] T6.2 After implementation and verification, update S4006 design status, the architecture reference and relevant run documentation to actual behavior and evidence. Keep this strategy task file's checkboxes, commands, test counts and acceptance verdict current. Do not modify shared `TASKS.md` merely to record S4006 progress.


## Initial Implementation and Verification Evidence — 2026-11-28 (global interpreter, superseded configuration)

- T0.1-T4.1: configuration, strategy/data pipeline, ten mechanisms, causal OOS ensemble, deterministic candidate generation, research evaluation and direct CLI are implemented. No root live wrapper or IB/order path was added.
- T5.1-T5.2: `python -m pytest "VS_4000_strategy/VS_4006_20261128_MarkSix1/test_S4006_strategy.py" "VS_4000_strategy/VS_4006_20261128_MarkSix1/6 liveTrade/test_S4006_live.py" -q` -> **26 passed**.
- T5.3: the documented all-M1-M10 future prediction command returned exactly ten unique eight-number rows using 4,412 draws through 2026124N; its repeated output was identical. Historical 2026124N stopped at 2026123N. Real reads before/after matched all 4,412 rows. Verified config SHA-256 `7f1208bf8f4c053a64ad599408dac43bd34ccec1a29b455517939a83d02bb103`; dependency versions and detailed evidence are in the design document.
- T6.1: the 300-draw actual evaluation returned **NO_PREDICTIVE_EDGE**. Ensemble/uniform log loss = `0.3717942486/0.3717761799`; mean improvement `-0.0000180687`; 95% interval `[-0.0005227072, 0.0004257482]`. Mean hits `0.7766667` versus uniform `0.7346939`; no exact-six or prize lines. The shuffled control also returned **NO_PREDICTIVE_EDGE**, with improvement `0.0003749393` and interval `[-0.0002100095, 0.0010232969]`. Fold weights are causal: training OOS counts 0, 100 and 200.
- Report: `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/VS_4006_20261128_MarkSix1/otherTestResult/S4006_walkforward_report.json`.
- T6.2: design, architecture, README, AGENTS and this task file reflect the implemented behavior and research verdict. Shared `TASKS.md` remains unchanged.


## .venv Dependency Hotfix Evidence — 2026-11-28

- T2.2/T3.1 regression fix: M6 now defaults to scikit-learn `hist`; LightGBM is optional and explicitly configured when used. Ensemble weights use a NumPy projected-gradient optimizer, and S4006 has no direct SciPy imports. The previous global-interpreter metrics/config hash above are historical, not current-runtime evidence.
- T5.2 adds an optimizer test for finite non-negative weights summing to one and selection of a clearly better synthetic mechanism.
- T5.3 rerun under `.venv`: the exact reported `--draw_id 2026125N --output_num 8 -n 15` command exited 0 and emitted all 15 rows in 4m58s using history through 2026124N. Current config SHA-256 is `e62d7ee23da15c3fa065b1c96271a1070fff282f99762fe7700215ffe6169d92`.
- Current `.venv` uses Python 3.13.0, NumPy 2.4.6, pandas 3.0.3, scikit-learn 1.9.0, PyYAML 6.0.3, mysql-connector-python 9.7.0 and python-dotenv 1.2.2; LightGBM is absent and unnecessary under the selected backend.

- T5.1/T5.2 current-runtime result: `.venv/Scripts/python.exe -m pytest` on the two S4006 suites completed with **27 passed** in 7m06s while the evaluation ran concurrently.
- T6.1 current-runtime rerun: **NO_PREDICTIVE_EDGE** under `.venv`, `hist` M6 and the NumPy optimizer. Ensemble/uniform log loss = `0.3719090488/0.3717761799`; mean improvement `-0.0001328688`; 95% interval `[-0.0006604863, 0.0003368072]`; mean hits `0.7733333` versus uniform `0.7346939`; no exact-six/prize lines. The report was regenerated successfully in 7m52s.
