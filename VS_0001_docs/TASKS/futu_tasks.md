# TASKS — Futu OpenD Trade Execution

This file tracks implementation of `VS_0001_docs/futu_design.md`. Successive requests approved Phase 0/1 read-only verification, Phase 2/3 offline implementation, and Phase 4–6 verification within their stated safety gates. Open-session paper acceptance and real-money testing remain unapproved/unverified; no phase authorizes implicit REAL trading.

Safety invariants for every implementation task:

- `VS_0008_liveTrade/ibAutotrade.py` remains unchanged.
- Default environment is Futu `SIMULATE`; REAL requires the design's separate double opt-in.
- Automated tests use fake contexts and never connect to OpenD or transmit orders.
- Never hardcode or log OpenD credentials, unlock passwords, private keys, or secrets.
- Never use global cancel-all or blind retries after an uncertain order submission.

## Phase 0 — Requirements and design

- [x] T0.1 Analyze current `VS_0008_liveTrade/ibAutotrade.py` `doTrade0`, including six order paths, guards, tick/slippage calculations, GTD/GTC/Day intent, reversal legs, logging, and return semantics. Identify Futu API differences using official documentation.
- [x] T0.2 Create `VS_0001_docs/futu_design.md` before any Python implementation. Specify the future `VS_0008_liveTrade/futu/futuAutotrade.py`, OpenD connectivity, account/context selection, order mapping, non-native bracket/OCO behavior, recovery, tests, and acceptance. Explicitly prohibit generating the Python program in this phase.
- [x] T0.3 Create this detailed task file at `VS_0001_docs/TASKS/futu_tasks.md`; its checked state covers task-file creation only, not implementation approval.
- [x] T0.4 Review and approve `futu_design.md` before implementation.
    - Confirmed by the user's request to implement Phase 0 and Phase 1 on 2026-12-06: futures-first scope, securities compatibility, exact-code cancellation, and the non-native bracket/OCO design are approved for read-only verification.
    - Confirm the initial futures-first scope, securities compatibility requirement, exact-code cancellation, and non-native bracket/OCO approach.
    - Confirm that paper trading cannot prove native stop/GTC protection and that REAL remains separately gated.
    - Resolve any desired scope/design changes before creating the Python module.
    - Completion: explicit user approval is recorded. Read-only capability inventory T1.1 may be performed separately, but T1.2 and all module implementation remain blocked until then.

## Phase 1 — Environment and capability verification

- [x] T1.1 Inventory the local Python/Futu environment without placing orders.
    - Verified Windows 11 `10.0.26300`, project Python `3.13.0`, already-running `Futu_OpenD.exe` on `127.0.0.1:11111`, and OpenD API `server_ver=1012`.
    - `futu` was initially absent; installed `futu-api==10.12.7208` into `.venv` with `protobuf==7.36.2`, `simplejson==4.3.0`, and `PyCryptodome==4.7.0`. No repository dependency manifest exists, so none was created.
    - Inspected installed context, order, position, history, deal, quote, and calendar signatures. `place_order` exposes `position_id` and `expire_time`; `TimeInForce` exposes DAY/GTC/IOC/GTD. These are SDK capabilities, not broker acceptance.
    - Reproducible evidence and exact signatures are recorded in `futu_design.md` Phase 0/1 verification evidence. No order placement, modification, or cancellation API was called.

- [x] T1.2 Perform read-only OpenD/account discovery with explicit user approval.
    - Used `OpenFutureTradeContext.get_acc_list`, `position_list_query`, and `order_list_query` only; no unlock, placement, cancellation, or modification call occurred.
    - Found four active SIMULATE FUTURES accounts (HK/US/SG/JP). Selected exactly one ACTIVE US account with `FUTURES_SIMULATE_US`, masked as `********0742`; no real account was selected or queried.
    - The selected US paper account has zero positions, zero orders today, and zero working orders: clean baseline confirmed.
    - Position/order schemas and the exact account-selection rule are recorded in `futu_design.md` Phase 0/1 verification evidence.

- [x] T1.3 Define the tradable contract and market conventions without a market-data subscription.
    - Verified exact dated Futu contract `US.ES2612`, E-mini S&P 500 DEC6, `US_CME`, last trade date `2026-12-18`, not a continuous/main contract. Caller mapping: IB ESZ6/December 2026 ES -> `US.ES2612`; continuous ES requires explicit caller roll logic.
    - Verified raw basic-info `lot_size=50` as contract metadata, not a 50-contract order quantity. Futures API `qty` remains a contract count; no order was submitted.
    - Verified contract-specific trading-day queries return WHOLE days for 2026-12-03/04/07 and return a list of dictionaries. Intraday session hours are not inferred.
    - **Resolved by scope decision:** do not call `get_future_info` or `get_market_snapshot` again. Their earlier quote-permission errors are historical evidence only and are not implementation blockers.
    - Use caller-configured ES tick `0.25` through `ib_controller_tick_size=2500`; validate finite positive tick/prices and rounding locally. No Futu quote/metadata call is required for tick validation.
    - Use monotonic application-managed `orderTimeoutSec` deadlines and exact-ID cancellation. Native GTD/`expire_time` and `future_trade_api_time_zone` are outside the initial implementation, so the running OpenD timezone is not a blocker.
    - Completion: exact contract/calendar evidence, caller-owned tick configuration, and subscription-free timeout rules are recorded in `futu_design.md`.

- [x] T1.4 Build an order-capability matrix before implementing entries.
    - Recorded futures/securities, REAL/SIMULATE, market/limit/stop/stop-limit, DAY/GTC/GTD, individual cancel, order/deal push and queries, position ID, native bracket absence, and prohibited global cancel-all in `futu_design.md`.
    - Distinguished installed SDK exposure, official environment support, and selected-account evidence. Paper remains market/limit DAY only; no native stop/GTC paper acceptance is claimed.
    - Initial entries use persistent callback/timeout supervision and application-managed expiry; native GTD is not called.
    - Defined fail-closed preflight for invalid configured tick/prices and unavailable stop, GTC, account, or position state. No offline fake or SDK enum is treated as broker support.

- [x] T1.5 Audit every task for paid market-data/quote-subscription requirements.
    - **No remaining task requires a paid market-data subscription.** All prices, stop triggers, profit targets, and tick size come from the caller/configuration.
    - `get_future_info`, `get_market_snapshot`, order-book quotes, quote subscriptions, and quote-based local stop logic are excluded. `get_rt_data` is a no-op compatibility method returning non-finite log fields without creating an `OpenQuoteContext`.
    - `get_global_state`, `get_acc_list`, `get_stock_basicinfo`, `request_trading_days`, position/order queries, `place_order`, exact-ID `modify_order`, and trade-context order/deal callbacks require OpenD/trade-account permissions, not a paid quote subscription in this design.
    - Broker-native STOP/STOP_LIMIT orders are triggered by the broker and need no client market-data subscription. Paper's lack of native stop/GTC support is a separate trading-capability limitation.
    - Any future quote-based feature requires a new user-approved design and quote source; it is not implied by any current task.

## Phase 2 — Module foundation

- [x] T2.1 Create `VS_0008_liveTrade/futu/futuAutotrade.py` after design approval.
    - Add module constants, an exact-code `FutuContract`, operation/status records, and the Futu `AutoTrade` class.
    - Keep SDK imports test-safe and provide an actionable missing-`futu-api` error only when real context creation is requested.
    - Define host `127.0.0.1`, port `11111`, SIMULATE default, account/security-firm/market options, and REAL double opt-in.
    - Define the public `doTrade0` signature from FR-FUTU-2 without importing IB modules.
    - Add injectable context factories, clock, and sleep functions for offline tests.
    - Completion: the module imports without OpenD, rejects REAL by default, and has no order implementation hidden in constructors.

- [x] T2.2 Implement context/account lifecycle and audit logging.
    - Create only the futures/securities trade context appropriate to the instrument category; do not create an `OpenQuoteContext` or any market-data subscription.
    - Implement bounded `ensure_connected`, clean `close`, context replacement on reconnect, and cached-state invalidation.
    - Resolve and retain the exact account using `get_acc_list`; reject absent, disabled, wrong-category, wrong-environment, or ambiguous accounts.
    - Implement optional real unlock through environment-supplied secret/manual GUI unlock, with no secret logging; paper requires no unlock.
    - Implement `write_line` to `FutuTrade111.log` and structured event output under a configurable folder.
    - Completion: offline tests prove context type, retry, account selection, cleanup, masked identifiers, and credential redaction.

- [x] T2.3 Port pure price/quantity helpers and parity fixtures.
    - Port `get_nearest_round_to_price`, entry slippage, stop/profit rounding, stop-limit offset, and compatibility quota/semaphore state.
    - Retain the current IB rounding quirks unless separately approved; include known on-tick and nearest-tie examples.
    - Validate finite caller-supplied prices, positive integral quantity, configured tick, stop direction, and profit-target disablement. ES uses `ib_controller_tick_size=2500` -> tick `0.25`; no remote tick lookup is needed.
    - Normalize exact contract codes using permitted basic-info metadata when available. Implement `get_rt_data` as a no-op returning non-finite last/bid/ask log values without creating a quote context or calling any quote API.
    - Completion: pure tests match the agreed IB fixture table and mismatch/invalid cases fail before submission.

- [x] T2.4 Implement broker state queries and exact cancellation.
    - Implement fresh position queries using account/code, signed LONG/SHORT mapping, position IDs, and closeable quantity.
    - Block ambiguous dual-side/multiple-position states instead of silently netting them.
    - Implement order/deal snapshots and logging with environment-specific capabilities; use order dealt fields for paper when deal APIs are unavailable.
    - Implement exact-ID `modify_order(CANCEL)` for eligible adapter orders and exact full-code filtering.
    - Poll/re-query cancellation to terminal state with bounded fake-clock waits; acknowledgement alone is not completion.
    - Completion: tests cover prefix-sharing symbols, unrelated orders, partial fills, closeable-quantity changes, cancellation timeout, and dual-side ambiguity.

## Phase 3 — Orders, protection, and `doTrade0`

- [x] T3.1 Implement low-level order construction/submission primitives.
    - Map BUY/SELL, NORMAL/MARKET/STOP/STOP_LIMIT, price versus `aux_price`, account/environment, remark group IDs, and per-leg validity from FR-FUTU-6.
    - Handle SDK-required market/stop price placeholders according to the pinned version.
    - Require nonempty order IDs for accepted submissions and retain request/response/event records.
    - Correlate callback-before-response by group remark and later bind the exact order ID.
    - Distinguish definite rejection from submission-unknown exceptions; never automatically repeat an unknown request.
    - Completion: fake-context tests assert every keyword argument and all return/error/race paths without OpenD.

- [x] T3.2 Implement parent deadlines and timeout reconciliation.
    - Register a monotonic placement-plus-`orderTimeoutSec` deadline for every entry group.
    - Implement caller-pumped `process_order_timeouts` without a hidden worker thread.
    - Do not call native GTD/`expire_time` in the initial implementation. Application-managed monotonic expiry and exact-ID cancellation are mandatory and require no broker timezone or quote subscription.
    - At timeout, cancel the unfilled remainder, reconcile partial fills, maintain required protection, and block replacements while state is uncertain.
    - Require persistent caller-pumped callback/timeout supervision for `doTrade0` entries; reject unsupervised one-shot entries with an actionable error.
    - Completion: fake-clock tests cover zero-fill, partial-fill, filled-before-cancel, cancel-race, restart, and application-timeout/cancellation failure cases.

- [x] T3.3 Implement the non-native bracket/protection/OCO state machine.
    - Persist the group before parent submission and submit only the parent initially.
    - On confirmed full/partial exposure, submit the required stop for actual filled quantity and the optional profit order.
    - Track parent/stop/profit IDs, roles, quantities, status, deadline, and reconciliation state; never claim protection before child acceptance.
    - Implement application-managed OCO sibling cancellation and broker-position reconciliation.
    - On protection failure/unknown outcome or quantity deficit, set `RECONCILIATION_REQUIRED`, alert prominently, and block new entries without blind retry.
    - Rebuild groups after restart using exact IDs/remarks and broker queries; do not infer parentage from sequential IDs.
    - Completion: offline lifecycle tests cover every state transition, duplicate/out-of-order callback, partial fill, OCO race, restart, and failed/unknown child.

- [x] T3.4 Implement `doTrade0` guards and all six paths.
    - Validate supported signal combinations, entry stop requirements, account/context agreement, capability preflight, and unambiguous fresh broker state.
    - Implement SELL and COVER full exits with exact pending-order cleanup and closeable-quantity confirmation.
    - Implement flat-only BUY and SHORT entries through the parent/protection state machine.
    - Implement BUY+COVER and SHORT+SELL reversals as independent exit-first and entry-second operations; require confirmed flat between legs.
    - Block the new reversal leg after partial, failed, or unknown exit outcomes.
    - Preserve return `1`/`0` semantics without equating acceptance with fill/flat/protection.
    - Release local semaphore state on every path while retaining reconciliation blocks.
    - Completion: table-driven tests exercise every eligible/ineligible condition and prove no unintended Futu call occurs.

- [x] T3.5 Add convenience wrappers and persistent supervision contract.
    - Add `do_trade_future0` and `do_trade_stock0` only after the main function passes offline tests.
    - Document caller responsibilities for callback draining, timeout processing, persistent order-group storage, and clean context shutdown.
    - Keep existing strategies and root wrappers unchanged; no implicit IB-to-Futu migration.
    - Completion: wrapper argument forwarding is tested and a caller integration example cannot silently run without supervision.

**Phase 2–3 implementation evidence (2026-12-06):**

- `VS_0008_liveTrade/futu/futuAutotrade.py` implements lazy trade-context creation, SIMULATE/REAL guards, exact account selection, secret redaction, tick/price helpers, signed positions, exact-code/ID cancellation, accepted-versus-filled order handling, callback-race processing, persisted order groups, application-managed expiry, partial-fill protection, OCO reconciliation, restart recovery, all six `doTrade0` paths, both wrappers, and explicit `supervise_once()`.
- No `OpenQuoteContext`, `get_future_info`, `get_market_snapshot`, native GTD/`expire_time`, global cancel-all, or IB import is used. `VS_0008_liveTrade/ibAutotrade.py` is unchanged.
- `VS_0002_config/.env.example` adds only blank `FUTU_UNLOCK_PASSWORD=`; no real secret was added.
- `VS_0008_liveTrade/futu/test_futuAutotrade.py` contains 39 offline tests. Verified command: `./.venv/Scripts/python.exe -m pytest VS_0008_liveTrade/futu/test_futuAutotrade.py -q` -> **39 passed**. Tests use fake trade contexts only and make no OpenD, quote, paper, or real order calls.
- Phase 4's separate full regression/review tasks are not claimed complete merely because this supporting test file exists. Paper and REAL validation remain pending.

## Phase 4 — Offline verification and regression

- [x] T4.1 Create `VS_0008_liveTrade/futu/test_futuAutotrade.py` using the project's pytest conventions.
    - Build fake trade contexts, DataFrame responses, callback events, fake clocks, and a call recorder. Include a forbidden-quote-API recorder that fails the test on any `OpenQuoteContext`, `get_future_info`, `get_market_snapshot`, order-book, ticker, K-line, or quote-subscription call.
    - Assert that tests never invoke real context factories or network/order functions.
    - Cover SDK absence, imports, configuration, account selection, logging, and credentials from T2.1-T2.2.
    - Completion: the suite runs without OpenD and fails safely if a real factory is requested.

- [x] T4.2 Complete pricing, guard, mapping, and six-path tests.
    - Include rounding quirks, stop/profit directions, stop-limit thresholds, market/limit parents, disabled profit, invalid stops/ticks/quantities, and conflicting flags.
    - Cover flat/long/short/ambiguous positions, query failures, stale closeable quantity, unrelated pending orders, and exact cancellation.
    - Assert both reversal directions, independent quantities, exit-first ordering, and all blocked-entry cases.
    - Completion: all FR-FUTU-5/6/7 cases pass with no network access.

- [x] T4.3 Complete asynchronous, protection, timeout, and recovery tests.
    - Cover callback-before-response, duplicates, out-of-order events, partial fills, OCO sibling cancellation, and restart reconstruction.
    - Cover definite rejection versus unknown timeout and prove no automatic duplicate order retry.
    - Cover parent expiry, protection failure/deficit, reconciliation-required entry blocking, and well-defined exits after state is known.
    - Prove callbacks never submit orders or wait recursively for another callback.
    - Completion: all FR-FUTU-8/9/10/12 cases pass deterministically.

- [x] T4.4 Run project regression and integrity checks.
    - Run `python -m pytest "VS_0008_liveTrade/futu/test_futuAutotrade.py"` from the workspace root.
    - Run relevant existing live-trade tests if shared files are touched; preferably touch no shared files.
    - Verify `git diff -- VS_0008_liveTrade/ibAutotrade.py` is empty and no existing strategy config/wrapper changed.
    - Check generated files and remove transient caches/logs created by the test run; preserve user files.
    - Completion: requested tests pass, the IB source is unchanged, and only intentional implementation/test/docs files remain.

## Phase 5 — Paper OpenD validation

- [x] T5.1 Run an explicit read-only paper smoke test.
    - Confirm OpenD/account/environment identity immediately before connecting.
    - Verify trade-context lifecycle, account discovery, positions, orders, log redaction, and disconnect/reconnect using the already verified contract basic-info/calendar fixtures. The order adapter must not create a quote context, call `get_future_info`/`get_market_snapshot`, or request a market-data subscription.
    - Start and finish with no test position and no working test order; do not clean up unrelated account orders.
    - Completion: recorded evidence contains no secret/full account credential and no order was submitted in this read-only task.

- [ ] T5.2 Run separately approved minimal-quantity paper order tests within actual capabilities. **Blocked for an open-session rerun; no order was accepted.**
    - 2026-12-07 run used `phase5_paper_validation.py`, exact `US.ES2612`, SIMULATE account `********0742`, one-contract market/limit DAY requests, and exact-ID cleanup.
    - Both order types were rejected by OpenD: `Can't place orders during non-trading hours`. The duplicate request was suppressed after the definite rejection. No accepted order, fill, cancellation lifecycle, or parent-timeout lifecycle occurred.
    - Final safety evidence: zero positions and zero working test orders. JSON: `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/trade_log/futu_phase5/paper_validation_20261207.json`.
    - Rerun the same command during US futures paper trading hours to verify acceptance/fill, exact-ID cancel, application timeout, and full cleanup. Do not mark complete from this closed-session rejection or offline tests.
    - Use a dedicated test harness for documented market/limit DAY behavior; never bypass production `doTrade0` protection preflight in a strategy process.
    - Verify accepted order ID versus status/fill, individual cancel, cancellation reconciliation, parent timeout handling, duplicate prevention, and full cleanup.
    - Exercise only capabilities confirmed in T1.4; do not submit unsupported stop/GTC arguments to see whether they happen to work.
    - Completion: broker/UI and logs agree, no residual exposure/orders remain, and limitations are recorded.

- [x] T5.3 Record paper coverage without overstating bracket acceptance.
    - State explicitly that paper market/limit DAY tests do not validate native stop/GTC or the real-account protection lifecycle.
    - Record SDK/OpenD versions, exact test date/contract, each operation/result, cleanup verification, and unresolved limitations.
    - If a required capability is unavailable, leave the corresponding acceptance item open rather than replacing it with a smaller undocumented deliverable.
    - Completion: a reviewer can distinguish offline, paper, and unverified real-account behavior.

## Phase 6 — Documentation and release gates

- [x] T6.1 Synchronize documentation with verified implementation.
    - Update `futu_design.md` only where actual behavior differs from the approved design, recording the reason and verification.
    - Update relevant project structure/run documentation, including `AGENTS.md` if its documented structure changes.
    - Add blank-only secret templates where required; never modify/commit real `.env` credentials.
    - Document exact commands, dependency versions, log paths, limitations, and operator supervision requirements.
    - Completion: docs, code, tests, and task checkboxes agree; no planned item is described as live-validated without evidence.

- [ ] T6.2 Keep REAL trading blocked pending separate acceptance.
    - Require explicit user approval for any controlled real-money test, its dated contract, minimum quantity, monitoring, and cleanup plan.
    - Verify real stop/GTC support, application-managed expiry, partial-fill protection, OCO behavior, restart recovery, and no residual position/orders before considering go-live. Native GTD and quote APIs remain excluded.
    - Record GO / NO-GO separately from paper success; retain the prior safe configuration and do not switch any existing strategy automatically.
    - Completion: REAL remains unavailable until every required acceptance item is signed off. A NO-GO or missing capability leaves this task open.

## Phase 4–6 verification evidence (2026-12-07)

- **Phase 4 complete:** combined Futu/IB regression `./.venv/Scripts/python.exe -m pytest VS_0008_liveTrade/futu/test_futuAutotrade.py VS_0008_liveTrade/test/test_doTrade0_tif.py -q` -> **52 passed** (39 Futu + 13 IB), with one pre-existing event-loop deprecation warning. `pip check` passed, compilation passed, no forbidden quote/global-cancel/IB imports were found, and `ibAutotrade.py` had no diff.
- **T5.1 complete:** real `AutoTrade` read-only OpenD smoke selected SIMULATE US futures account `********0742`, reconnected successfully, used no quote context/API, kept account IDs masked in `FutuTrade111.log`, and started/ended with zero positions/working orders. No order was submitted by this task.
- **T5.2 open:** `phase5_paper_validation.py` attempted one-contract market/limit DAY requests for `US.ES2612` on SIMULATE only. OpenD rejected both with `Can't place orders during non-trading hours`; the duplicate request was suppressed. No order was accepted and no fill/cancel/timeout lifecycle was claimed. Final positions and working test orders were both zero. Evidence: `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/trade_log/futu_phase5/paper_validation_20261207.json`.
- **T5.3 complete:** the evidence distinguishes offline coverage, read-only paper connectivity, closed-session rejection, and missing open-session/real acceptance. Paper market/limit DAY behavior does not validate native stop/GTC brackets.
- **T6.1 complete:** README, AGENTS, ARCHITECTURE, this task file, and `futu_design.md` document the implementation, exact commands, dependency, logs/evidence, supervision, and remaining gates. `.env.example` contains only blank `FUTU_UNLOCK_PASSWORD=`.
- **T6.2 open — REAL NO-GO / acceptance pending:** no real account was selected, no REAL order was sent, and no specific real-money test account/contract/quantity/monitoring/cleanup approval was supplied. Open-session paper lifecycle and all REAL protection/recovery requirements must pass separately before this task can close.
