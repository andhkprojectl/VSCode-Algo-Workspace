# Design — Futu OpenD Trade Execution

## Status and scope

**Status: Phase 0–4 and Phase 6 documentation are complete. Phase 5 read-only validation passed; its open-session order lifecycle remains pending. REAL acceptance remains pending.** `VS_0008_liveTrade/futu/futuAutotrade.py` and 39 offline tests exist. A 2026-12-07 SIMULATE-only run attempted one-contract market/limit DAY requests, but OpenD rejected them during non-trading hours; no order was accepted and final positions/working test orders were zero. Order execution uses caller-supplied prices and configured tick size. `get_future_info` and `get_market_snapshot` are excluded.

The implemented module:

- create `VS_0008_liveTrade/futu/futuAutotrade.py`;
- port the active `doTrade0` behavior from `VS_0008_liveTrade/ibAutotrade.py` to Futu OpenAPI;
- connect to a running Futu OpenD instance and submit orders through it;
- leave `VS_0008_liveTrade/ibAutotrade.py` unchanged.

The initial module is an order-execution adapter, not a new trading strategy. Signal generation, market-data ingestion, walk-forward tests, and strategy configuration are outside this phase. No existing strategy or root live-trade wrapper is switched from IB to Futu implicitly. Strategy S4007 (`VS_4000_strategy/VS_4007_20261210_ES/6 liveTrade/S4007_liveRF.py`, `VS_0001_docs/VS_4007_design.md` FR-4007-7) is the first strategy explicitly integrated with `futuAutotrade.py` for `SIMULATE`/`REAL` order execution while keeping IB for 1-minute market-data streaming (`SIMULATE` paper verified 2026-12-14; `REAL` remains NO-GO).

## Sources and confirmed Futu constraints

The behavioral source is the current `VS_0008_liveTrade/ibAutotrade.py`, especially `doTrade0` at lines 298-600. The AFL remains the historical strategy-order reference, but this port must preserve the current Python behavior where it differs from older AFL documentation.

Futu references:

- [Place Order](https://openapi.futunn.com/futu-api-doc/en/trade/place-order.html)
- [Modify or Cancel Orders](https://openapi.futunn.com/futu-api-doc/en/trade/modify-order.html)
- [Transaction Related FAQ](https://openapi.futunn.com/futu-api-doc/en/qa/trade.html)
- [Official Python SDK](https://github.com/FutunnOpen/py-futu-api)

The design accounts for these confirmed API properties:

1. Futures use `OpenFutureTradeContext`; securities use `OpenSecTradeContext`. A securities context cannot submit futures orders.
2. `place_order` returns `(ret, data)`. `RET_OK` and an order ID mean that OpenD accepted the request, not that the order filled.
3. Outgoing orders use `TrdSide.BUY` or `TrdSide.SELL`; `SELL_SHORT` and `BUY_BACK` can appear in returned broker data but are not required outgoing directions.
4. Limit orders use `OrderType.NORMAL`; market orders use `OrderType.MARKET`; protective orders can use `STOP` or `STOP_LIMIT` with `aux_price` where the account and environment support them.
5. `modify_order(ModifyOrderOp.CANCEL, ...)` cancels an individual order. `cancel_all_order` is not a substitute: paper trading does not support it, and a strategy adapter must never cancel unrelated account orders.
6. Order callbacks can race the synchronous `place_order` response. Correlation must tolerate callback-before-response ordering.
7. Paper trading currently supports market and limit orders and DAY validity only. It does not provide the complete native stop/GTC bracket lifecycle needed for full parity testing.
8. Futu `place_order` has no IB-style `parentId`/`transmit` interface. An IB atomic bracket cannot be represented by simply making three consecutive `place_order` calls.

The installed SDK version and the selected account's capabilities must be verified before implementation. Documentation and SDK signatures can differ by version; unsupported parameters must not be passed speculatively.

## Functional requirements

### FR-FUTU-1 Files and dependency boundary

Implementation files:

```text
VS_0008_liveTrade/
└── futu/
    ├── futuAutotrade.py          # Phase 2–3 implementation
    └── test_futuAutotrade.py     # offline tests with fake Futu contexts

VS_0001_docs/
├── futu_design.md
└── TASKS/
    └── futu_tasks.md
```

- Python package: `futu-api`, imported as `futu` or `futu as ft`.
- Pin the verified package version in the project's normal dependency record when implementation begins. Do not install or upgrade it during this documentation phase.
- Keep imports and test collection safe when the SDK is absent. A real order attempt without the SDK must fail with an actionable installation/OpenD error.
- Do not import, subclass, or modify `ibAutotrade.py`. Shared behavior is ported explicitly and tested against documented parity cases.
- No automated test may instantiate a real OpenD context or submit an order. Integration tests are explicit, separately invoked paper-only procedures.

### FR-FUTU-2 Public interface

Preserve the IB function's positional signal/price/quantity arguments where practical:

```python
def doTrade0(auto_trade, contract, buy, sell, short, cover, limit_price,
             stop_loss_price, profit_take_price, num_contracts,
             ib_controller_tick_size, is_intra_day, is_mkt_order,
             max_num_tick_size4_buy_short_slippage,
             max_num_tick_size4_stp_lmt_order_slippage, symbol_type,
             *, port=11111, host="127.0.0.1",
             trd_env="SIMULATE", acc_id=0, acc_index=0,
             security_firm="FUTUSECURITIES", trd_market="US",
             connect_retries=3, connect_sleep_sec=2,
             orderTimeoutSec=300):
    ...
```

- `auto_trade`: a Futu `AutoTrade` instance or `None`. A raw IB object is not accepted.
- `contract`: a `FutuContract` or a validated Futu code string. `FutuContract` contains at least the exact full `code`; it does not reuse an `ib_insync` contract.
- `symbol_type`: `1` selects futures and `2` selects securities. It must agree with the `AutoTrade` context/account category.
- `ib_controller_tick_size`: retained for source compatibility; actual tick is `ib_controller_tick_size / 10000.0`.
- `is_intra_day`: reserved and ignored, matching current IB behavior. Per-leg validity is governed by FR-FUTU-8.
- `client_id` has no Futu equivalent and is intentionally absent. Callers must use a Futu-specific integration adapter rather than passing IB connection arguments unchanged.
- `do_trade_future0` and `do_trade_stock0` wrappers mirror the IB convenience wrappers after `doTrade0` is complete.

Return contract:

- Return `1` only when at least one order request was accepted by OpenD with a nonempty order ID, or a documented multi-leg operation made progress under the state-machine rules.
- Return `0` for no eligible action, invalid input, capability failure, connection/account/query failure, or a definitely rejected order.
- `1` never means filled, flat, protected, or reconciled. Detailed status is available from the last operation record and logs.
- A timeout/exception after a request may have reached OpenD is **submission unknown**. Do not retry blindly and do not return a success fill claim. Reconcile by order ID/remark before any further action.

### FR-FUTU-3 Configuration, credentials, and account selection

Defaults must be safe:

- `host=127.0.0.1`, `port=11111`;
- `trd_env=SIMULATE`;
- real trading requires both explicit `trd_env=REAL` and an `AutoTrade(enable_real_trading=True)` opt-in;
- no hardcoded account ID, unlock password, certificate, private key, or OpenD login credential.

The caller supplies non-secret configuration. A real-trading unlock secret, if needed, comes from the existing environment-file convention (for example `FUTU_UNLOCK_PASSWORD` in `VS_0002_config/.env`), never from committed YAML or source. Update `.env.example` only with a blank template when implementation begins. GUI OpenD users may unlock manually; the module must not prompt for or echo a password inside `doTrade0`.

Account resolution must:

1. call `get_acc_list()` after context creation;
2. match the requested `trd_env`, exact `acc_id` when supplied, security firm, instrument category, and market authorization;
3. require an active account and `sim_acc_type=FUTURES` for simulated futures;
4. fail if zero or multiple accounts remain ambiguous—never silently choose the first real account;
5. retain the resolved account identity for every subsequent query/order call;
6. mask account identifiers in routine logs and never log unlock material.

OpenD must already be running and logged in. Connection retry applies to context creation and read-only account discovery, not to repeated order submission.

### FR-FUTU-4 Context lifecycle and execution thread

`AutoTrade` owns:

- one trade context appropriate to its instrument category;
- no `OpenQuoteContext` and no market-data/quote subscription;
- resolved account configuration;
- order-group registry, monotonic deadline clock, callback queue, and a reentrancy/callback guard;
- `ibvar_qta` and `semaphore1` compatibility state, although neither is a substitute for locking or broker reconciliation.

Required methods are `ensure_connected`, `close`, `reconnect`, `write_line`, `get_rt_data`, `position_size`, `log_order_status`, `cancel_pending_order`, `process_callbacks`, `process_order_timeouts`, and `supervise_once`.

- `get_rt_data` is a no-op compatibility method returning non-finite `last`/`bid`/`ask` log values. It must not create a quote context or call `get_future_info`, `get_market_snapshot`, order-book, or quote-subscription APIs.
- Close old trade contexts before replacing them; avoid leaked OpenD connections.
- Futu callbacks enqueue immutable events and return. They must not call `doTrade0`, cancel orders, sleep waiting for another callback, or submit protective orders recursively.
- The caller's main loop uses `supervise_once()` to drain callbacks and process timeouts. No hidden worker thread is required by the base module.
- Concurrent `doTrade0` calls for the same account/code are rejected or serialized; two callers must not both observe flat and open duplicate positions.
- Reconnection first invalidates cached positions/orders and reconciles broker state. It never repeats an uncertain submission automatically.

### FR-FUTU-5 Contract and caller-supplied price/tick handling

- Require an exact full Futu code and normalize it once. Do not infer exchange, expiry, or continuous-contract mapping from an IB symbol.
- Verify the code and instrument category through `get_stock_basicinfo` when available; this read-only call succeeded without a quote card during Phase 1. Continuous symbols used for signals must be mapped explicitly to a tradable dated contract by the caller.
- Do not call `get_future_info` or `get_market_snapshot`. No order path depends on market-data subscription, last/bid/ask quotes, or quote-context creation.
- `get_rt_data` returns non-finite `last`, `bid`, and `ask` values for log compatibility and performs no API call. Logging those fields as unavailable is normal and never blocks an order.
- All entry, exit, stop, and profit prices come from the caller. Preserve the IB tick and slippage formulas and their documented rounding quirks initially. Do not silently repair nearest/on-tick behavior during the port.
- Treat `ib_controller_tick_size / 10000.0` as the authoritative configured tick. For the current ES fixture, `ib_controller_tick_size=2500` configures tick `0.25`.
- Validate that configured tick and prices are finite and positive and that calculated order prices align to the configured tick. No remote tick-metadata lookup is required. If OpenD rejects a price/tick, log the rejection and block that submission; do not respond by calling a quote API.
- Changing instruments requires the caller to review and supply the correct dated code, quantity units, and tick configuration.

### FR-FUTU-6 Order construction mapping

| IB behavior | Futu mapping |
|---|---|
| Entry/exit BUY | `trd_side=TrdSide.BUY` |
| Entry SHORT or exit SELL | `trd_side=TrdSide.SELL` |
| Limit parent/exit/profit | `OrderType.NORMAL`, calculated `price` |
| Market parent/exit | `OrderType.MARKET`, documented SDK price placeholder |
| Protective stop | `OrderType.STOP`, `aux_price=stop trigger` |
| Protective stop-limit | `OrderType.STOP_LIMIT`, `aux_price=trigger`, `price=stop limit` |
| Optional profit target | Independent limit order, grouped with the entry/protector |
| Cancel by IB order ID | `modify_order(CANCEL, exact Futu order_id, ...)` |
| Parent/child grouping | Internal unique group ID in `remark` plus persistent mapping; no fake `parentId` argument |

All calls pass the resolved `trd_env` and account identity explicitly. Order remarks contain only non-secret correlation data and respect the SDK's length limit.

The port retains these IB calculations:

- `tick = ib_controller_tick_size / 10000.0`;
- buy limit adds entry slippage ticks; sell/short limit subtracts them;
- buy stop rounds down and profit rounds up;
- short stop rounds up and profit rounds down;
- stop-limit offset uses the raw stop input and configured stop slippage ticks;
- stop slippage below one tick selects a plain stop, otherwise stop-limit;
- reversal protective stops follow the current IB reversal behavior (plain stop), not the initial-entry stop-limit branch;
- nonpositive profit target disables the profit order.

For market/stop orders whose SDK signature still requires `price`, use the value documented for the pinned SDK. The placeholder must not be logged as an actual expected fill price.

### FR-FUTU-7 `doTrade0` guards and six order paths

Input validation occurs before connection or submission:

- flags are boolean-like, prices/tick are finite, quantity is a positive whole contract/share quantity, and timeout is positive;
- only the supported single-action and reversal combinations are accepted. Ambiguous combinations that could open both directions are rejected and logged;
- preserve the IB conflict behavior for `buy+sell` and `short+cover` when classifying supported actions;
- a new entry requires a valid positive protective stop and all required protective-order capabilities;
- limit-entry stop validation uses the same raw reference-price comparisons as IB: buy stop below limit reference; short stop above limit reference;
- no entry is allowed when broker position/order state is unavailable or ambiguous.

Broker position calculation:

- query positions for the exact account and code with fresh broker data;
- map `PositionSide.LONG` to positive quantity and `PositionSide.SHORT` to negative quantity;
- if both long and short rows, multiple position IDs, or another hedge-mode state prevents an unambiguous single net position, block the action rather than netting away exposure silently;
- exits target the specific `position_id` when supported and appropriate;
- use closeable quantity only after stale pending orders are cancelled and confirmed. Never submit more than the confirmed closeable quantity or silently convert a full exit into an unrequested partial exit.

Pending-order cancellation:

- enumerate orders for the exact resolved account, environment, and full code;
- cancel only this adapter's eligible open orders for that code and operation, using exact order IDs;
- never use IB's symbol-prefix matching and never call global cancel-all;
- cancellation acknowledgement is not completion. Re-query until terminal cancellation or timeout; block the subsequent exit/reversal/entry if working quantity remains ambiguous.

Implement the six current IB paths:

| # | Condition | Futu behavior |
|---|---|---|
| 1 | SELL, not SHORT, confirmed long | Cancel adapter pending orders for the code, re-query, submit confirmed full long exit at market/limit with DAY validity. |
| 2 | COVER, not BUY, confirmed short | Mirrored short-covering BUY exit. |
| 3 | BUY while confirmed flat | Submit entry parent only; register its required protection group and deadline. Protection follows confirmed fills under FR-FUTU-9. |
| 4 | SHORT while confirmed flat | Mirrored SELL entry and BUY protection. |
| 5 | BUY+COVER while confirmed short | Cancel old working orders, cover first, reconcile flat, then create the new BUY entry. Never use a combined 2x parent. |
| 6 | SHORT+SELL while confirmed long | Mirrored SELL exit, flat reconciliation, then SHORT entry. |

The sequential reversal is a deliberate safety difference from submitting both legs without waiting. If the exit fails, remains partially filled, or becomes unknown, the new entry is blocked. This avoids an oversized reversal and unprotected residual exposure.

No branch may submit a parent and then report that its stop/profit children exist before they are accepted by OpenD.

### FR-FUTU-8 Validity and entry timeout

Target semantics match the current IB intent, subject to verified Futu support:

- entry parent expires at actual placement time plus `orderTimeoutSec`;
- protective stop/profit orders are GTC;
- plain exits are DAY;
- `is_intra_day` does not alter these choices.

Implementation rules:

1. Paper trading uses DAY because that is the documented supported validity. This is not evidence of GTC support.
2. The initial implementation does **not** call native GTD/`expire_time`. Every entry uses a monotonic application deadline equal to actual placement time plus `orderTimeoutSec`.
3. `process_order_timeouts()` cancels the unfilled remainder by exact order ID and reconciles fills before any replacement entry. This uses trade APIs only and needs no market-data subscription or broker-timezone conversion.
4. A persistent caller must pump callback and timeout processing. A one-shot caller without that loop cannot create a supervised `doTrade0` entry; it must use the persistent adapter or remain limited to explicitly requested low-level order placement.
5. Protective GTC orders are mandatory for real entries. If GTC or native stop support is absent, reject the new entry during preflight—do not silently downgrade protection to DAY or leave a real position unprotected. Broker-native stop triggering needs no client quote subscription.
6. Startup/restart must reconcile expired parents, residual fills, and working protectors before enabling new entries.
7. Native GTD and `future_trade_api_time_zone` support are deferred optional enhancements. Adding them requires a separate verified design and does not affect the initial application-managed timeout implementation.

### FR-FUTU-9 Non-native bracket and OCO state machine

Because Futu does not expose IB's bracket linkage in `place_order`, protection is an explicit state machine:

```text
IDLE
  -> PARENT_SUBMITTING
  -> PARENT_WORKING
  -> PROTECTING_PARTIAL (on any confirmed fill)
  -> PROTECTED_WORKING
  -> EXITING / CANCELLING
  -> FLAT_RECONCILED
  -> IDLE

Any uncertain state -> RECONCILIATION_REQUIRED (new entries blocked)
```

Requirements:

1. Create the internal group record before parent submission so an early callback can be correlated by remark.
2. Submit only the parent initially. Never send unlinked stop/profit orders that could execute without an entry fill.
3. On a confirmed full or partial parent fill, submit protection for the confirmed exposed quantity. Increase protection after later fills; never protect the unfilled parent quantity as though it were exposed.
4. Record accepted child order IDs and their group/role. A group is `PROTECTED_WORKING` only after the required stop is accepted and its quantity covers confirmed exposure.
5. If protection fails or exposure exceeds confirmed protected quantity, enter `RECONCILIATION_REQUIRED`, emit a prominent alert, and block new entries. Do not blindly resubmit an uncertain child.
6. Treat stop and profit as application-managed OCO unless a verified native Futu OCO facility is explicitly adopted later. After one fills, cancel the sibling and re-query actual position/order state. Neither callback arrival nor cancellation acknowledgement alone proves flat.
7. Parent expiry/cancellation with zero fills leaves no children. With partial fills, cancel the remaining parent and maintain protection for the actual exposure.
8. A plain strategy exit or reversal cancels the group protectors, confirms their terminal state, exits the confirmed position, and reconciles before another entry.
9. Persist enough group/order/event information to rebuild after restart. Use exact Futu order IDs and unique remarks; do not infer relationships from sequential IDs, prices, timestamps, or placement order.
10. The non-atomic interval between an entry fill and accepted protection is a known difference from IB native brackets and must be included in go-live risk acceptance.

A locally simulated stop based on quotes is not broker-native protection, is incompatible with the no-market-subscription scope, and is not part of the port. Adding such a mode requires a separate design, an explicit quote source, and operator choice.

### FR-FUTU-10 Reconciliation and failure handling

Read-only queries may use bounded retries. Order placement has no automatic retry after an unknown outcome.

- `SUBMITTING`, `WAITING_SUBMIT`, `SUBMITTED`, `FILLED_PART`, and cancelling states are not terminal.
- `FILLED_ALL`, cancelled terminal states, failed states, disabled/deleted states, and SDK `TIMEOUT` are handled according to broker history; `TIMEOUT` means unknown, not automatically failed/absent.
- Paper trading lacks the complete deal APIs available to real trading. Use order status/`dealt_qty`/`dealt_avg_price` for paper and deduplicated deal IDs where supported for real accounts. Never fabricate a fill from order acceptance.
- Reconcile account, environment, exact code, order ID, group ID, side, ordered quantity, dealt quantity, average price, status, and last error.
- Any disagreement between expected and broker-authoritative position blocks new entries but does not prevent a well-defined safety exit after reconciliation.
- A failed or uncertain operation releases local semaphore state but leaves `RECONCILIATION_REQUIRED` set until broker state is known.

### FR-FUTU-11 Logging and audit

Default text log:

```text
C:\Project\ProjectLife\VSCode Algo Workspace DataFile\trade_log\FutuTrade111.log
```

Format mirrors the existing adapter:

```text
<YYYY-MM-DD HH:MM:SS>;futuAutotrade.py;<message>
```

Also write structured order events to a configurable output folder. Records include event timestamp, environment, masked account, full code, action/path, group ID, parent/order ID, role, order type, side, requested/protected/dealt quantity, limit/stop/profit prices, validity/deadline, API return code, broker status, error, and whether reconciliation is required.

- Log the six-path decision and why ineligible paths did not fire.
- Log calculated raw and rounded prices and actual tick/slippage values.
- Log accepted order IDs separately from fills and terminal states.
- Never log unlock passwords, private keys, full credentials, or secret environment values.
- Log rotation must not delete the only persistent state needed to reconstruct open groups.

### FR-FUTU-12 Offline verification

Tests use fake contexts, fake clocks, and DataFrame-like API responses. They never require OpenD.

Cover at least:

1. SDK-missing actionable error and import-safe test collection.
2. Futures versus securities context selection and wrong-context rejection.
3. SIMULATE default, REAL double opt-in, exact account selection, ambiguous-account rejection, and credential redaction.
4. Connection retry for read-only setup and no blind placement retry.
5. Exact code/account cancellation; two symbols sharing a prefix remain independent; global cancel-all is never called.
6. Tick/rounding parity cases, including the existing nearest/on-tick quirks, buy/short slippage, stop-limit thresholds, and disabled profit.
7. Every six-path guard and order mapping, zero/wrong-side positions, ambiguous hedge positions, stale closeable quantity, and query failures.
8. Independent reversal legs with exit-first/flat confirmation and blocked entry after partial/unknown exit.
9. Parent callback before `place_order` response, partial fills, full fills, duplicate callbacks, and restart reconstruction.
10. Protection acceptance/failure/unknown outcome, quantity mismatches, OCO sibling cancellation, and reconciliation-required behavior.
11. Parent timeout with zero/partial fills, fake-clock expiry, GTC preflight, and no timeout downgrade.
12. No real order dispatch from a callback and no recursive/nested callback wait.
13. Return `1` versus `0` semantics and proof that `RET_OK` is not treated as a fill.
14. No `OpenQuoteContext` creation and no calls to `get_future_info`, `get_market_snapshot`, order-book, ticker, K-line, or quote-subscription APIs; no-op quote log fields remain non-finite.
15. `ibAutotrade.py` remains unchanged.

### FR-FUTU-13 Paper and go-live acceptance

Automated pytest success is not sufficient for live trading.

Paper validation must use a dedicated futures simulation account, an explicit dated test contract, minimal quantity, and full cleanup. It may verify account discovery, positions, market/limit DAY orders, individual cancellation, timeout reconciliation, logging, and restart behavior. Since paper lacks native stop/GTC support, full native bracket/OCO acceptance cannot be claimed from paper results. Any low-level parent-order smoke test must use a test-only harness; production `doTrade0` must not bypass its protective-order preflight.

Before real trading:

- document verified SDK/OpenD versions and real-account order/TIF capabilities;
- complete offline protection/recovery tests;
- obtain explicit approval for any controlled real-money smoke test and its cleanup plan;
- use minimum quantity and a dated contract, with a human monitoring OpenD and the broker UI;
- prove parent expiry, partial-fill protection, OCO behavior, restart recovery, and no residual position/orders;
- retain a clear GO / NO-GO record. No automatic promotion to REAL is allowed.

## Known differences and limitations

- Futu protection is sequential and application-managed, not an atomic IB bracket.
- Reversal entry waits for confirmed exit/flat state, so it can be later than the IB two-leg submission.
- Exact-code cancellation intentionally removes IB's unsafe common-prefix behavior.
- Paper-trading limitations restrict end-to-end protective-order validation.
- Initial entry expiry uses monotonic application time, not Futu order timestamps or `future_trade_api_time_zone`. Broker timestamps remain raw audit fields; native GTD/timezone conversion is a deferred optional enhancement.
- Futu positions can include position IDs/sides and closeable-quantity constraints; ambiguous hedge states are blocked rather than forced into IB's single scalar-position model.
- A one-shot process that exits cannot provide application-managed timeout/OCO monitoring. Persistent live supervision or verified native broker functionality is required.
- The module does not make an IB strategy broker-independent by itself. A later explicit integration layer must map dated contracts, logs, fills, reconciliation, and configuration without changing the IB path.

## Implementation completion criteria

The future implementation is complete only when:

- `futuAutotrade.py` and offline tests implement this design;
- all offline tests pass and `ibAutotrade.py` is unchanged;
- no credentials or real order calls appear in tests;
- paper results state exactly which capabilities were and were not verified;
- documentation distinguishes implemented behavior, paper evidence, and pending real-account acceptance;
- real trading remains disabled until its separate acceptance is signed off.

## Phase 0/1 verification evidence — 2026-12-06

This section records actual read-only verification, not implementation or order acceptance. No order placement, modification, cancellation, global cancellation, or trade unlock was called during Phase 1. `VS_0008_liveTrade/ibAutotrade.py` remains unchanged. The later Phase 2–3 implementation added `futuAutotrade.py` and offline tests without submitting real or paper orders.

### Environment and installed SDK (T1.1)

| Item | Verified value |
|---|---|
| OS | Windows 11, build `10.0.26300` |
| Python | `3.13.0` in the project `.venv` |
| Python executable | `C:\Project\ProjectLife\VSCode Algo Workspace\.venv\Scripts\python.exe` |
| Initial Futu state | `futu` was not installed |
| Installed package | `futu-api==10.12.7208`, installed only into `.venv` during the approved Phase 1 work |
| Additional installed dependencies | `protobuf==7.36.2`, `simplejson==4.3.0`, `PyCryptodome==4.7.0` |
| Dependency manifest | None exists in the repository; no new manifest/scaffold was created |
| OpenD process | `Futu_OpenD.exe` was already running |
| OpenD endpoint | Listening on `127.0.0.1:11111` |
| OpenD API server version | `get_global_state()["server_ver"] == 1012` (10.12) |
| OpenD executable file version | Not available from the accessible process metadata; API version is recorded instead |

Installed signatures were inspected with `inspect.signature`, not inferred from online examples:

- `OpenFutureTradeContext(host='127.0.0.1', port=11111, is_encrypt=None, security_firm='N/A', ai_type=0)`.
- `OpenSecTradeContext(filter_trdmarket='HK', host='127.0.0.1', port=11111, is_encrypt=None, security_firm='N/A', ai_type=0)`.
- `place_order` exposes `position_id`, `expire_time`, `amount`, and `pred_side` in addition to the design's core price/quantity/code/side/type/account/TIF/`aux_price` arguments.
- `modify_order` supports exact-ID operations and `aux_price`.
- `position_list_query`, `order_list_query`, `history_order_list_query`, `deal_list_query`, and `history_deal_list_query` are present.
- `get_global_state`, `get_stock_basicinfo`, and `request_trading_days` are present and permitted. `get_future_info` and `get_market_snapshot` are also installed but are explicitly excluded and must not be called.
- Installed `TimeInForce` values are `DAY`, `GTC`, `IOC`, and `GTD`.
- Installed `TrdSide` includes `BUY`, `SELL`, `SELL_SHORT`, and `BUY_BACK`; outgoing BUY/SELL mapping remains the design rule.
- Installed `PositionSide` includes `LONG` and `SHORT`.
- Installed `OrderType` includes `NORMAL`, `MARKET`, `STOP`, and `STOP_LIMIT`.

An enum or function argument proves SDK exposure only. It does not prove that the selected broker, account, market, or paper environment accepts the corresponding order.

### Read-only account discovery (T1.2)

`OpenFutureTradeContext.get_acc_list()` returned four active paper futures accounts, one each for HK, US, SG, and JP. No real account was selected or queried.

The exact US selection rule is:

```text
trd_env == SIMULATE
AND sim_acc_type == FUTURES
AND acc_status == ACTIVE
AND trdmarket_auth contains FUTURES_SIMULATE_US
AND exactly one account remains
```

The unique selected account is recorded only in masked form as `********0742`. Read-only `position_list_query(refresh_cache=True)` and `order_list_query(refresh_cache=True)` showed:

- zero position rows;
- zero orders today;
- zero working orders;
- clean paper-test baseline: **yes**.

The returned position schema includes `code`, `qty`, `can_sell_qty`, `position_side`, and `position_id`. The returned order schema includes `order_id`, `order_status`, `qty`, `dealt_qty`, `dealt_avg_price`, `remark`, `time_in_force`, `aux_price`, and `expire_time`. Field presence was verified with empty tables; nonzero position behavior remains for later offline/paper verification.

### Dated contract and metadata (T1.3, complete without quote subscription)

Read-only US futures basic-info discovery returned 14,695 rows. Exact dated-contract filtering confirmed:

| Field | Verified value |
|---|---|
| Futu code | `US.ES2612` |
| Name | `E-mini S&P 500 DEC6` |
| Instrument type | `FUTURE` |
| Exchange | `US_CME` |
| Last trade date | `2026-12-18` |
| Delisted flag | `False` |
| Main-continuous flag | `False` |
| Raw basic-info `lot_size` | `50`; retained as contract metadata and not assumed to mean a 50-contract order quantity |

Caller-owned fixture mapping for this test cycle:

```text
IB dated reference ESZ6 / December 2026 ES -> Futu US.ES2612
Continuous signal symbol ES               -> caller must explicitly select/roll a dated contract
Futu US.ESmain / US.EScurrent / US.ESnext -> discovery aids, not this dated test fixture
```

This mapping expires with the December 2026 contract and must not become a permanent hardcoded roll rule.

`request_trading_days(market=US, code=US.ES2612, start=2026-12-03, end=2026-12-07)` returned WHOLE trading days for December 3, 4, and 7. It returned a list of dictionaries, not a DataFrame. This verifies calendar-day availability, not intraday session open/close timestamps. Both `get_stock_basicinfo` and `request_trading_days` succeeded without a quote card.

Historical note: the initial Phase 1 investigation called `get_future_info([US.ES2612])` and `get_market_snapshot([US.ES2612])` once each; both returned `Insufficient quote permission`. These calls are now explicitly excluded and must not be repeated by implementation or future tasks. Their failure is not an order-placement blocker.

Subscription-free conventions:

- ES tick is supplied by the caller as `ib_controller_tick_size=2500`, meaning `0.25`. Validate configured prices/tick locally; no remote tick lookup is performed.
- Futures order `qty` is a number of contracts under the official futures API conventions, with minimum quantity one for the later paper test.
- Entry/stop/profit/exit prices are caller inputs. No last/bid/ask values are fetched or used.
- Application deadlines use a monotonic clock and exact-ID cancellation, with no broker timezone assumption.
- Persistent logs use timezone-aware local timestamps.
- Native GTD/`expire_time` and `future_trade_api_time_zone` are deferred optional features and are not needed for the initial implementation.

T1.3 is complete under this explicit no-market-subscription scope.

### Capability matrix and preflight decisions (T1.4)

| Capability | Installed SDK evidence | Official REAL support | Official SIMULATE support | Phase 1 decision/evidence |
|---|---|---|---|---|
| Futures context/account | `OpenFutureTradeContext`, `get_acc_list` | Yes | Yes | US paper account discovered and selected read-only |
| Securities context | `OpenSecTradeContext` | Yes | Yes | Signature verified; no securities account selected |
| Normal limit | `OrderType.NORMAL`, `price` | Yes, subject to market rules | Market/limit supported | SDK documented; no order submitted |
| Market | `OrderType.MARKET` | Yes, subject to market rules | Market/limit supported | SDK documented; no order submitted |
| Stop / stop-limit | `STOP`, `STOP_LIMIT`, `aux_price` | Listed for US/HK/SG/JP futures and supported securities | Not supported by paper trading | Required real-entry preflight; no paper native-protection claim |
| DAY | `TimeInForce.DAY` | Supported | Supported | Default portable validity |
| GTC | `TimeInForce.GTC` | SDK exposed; account/market verification required | Paper supports DAY only | Real entry blocked until verified; never downgrade protection silently |
| GTD / `expire_time` | Both exposed by installed `place_order` | Deferred optional feature | Not used | Initial implementation uses application-managed monotonic expiry only |
| Individual cancel | `modify_order(ModifyOrderOp.CANCEL, exact order_id)` | Futures support cancellation | Paper supports cancellation | Exact-ID only; no order cancelled in Phase 1 |
| Order push | SDK trade context/callback framework | Order and deal push documented | Order push documented | Later fake-callback tests required; no push-based fill assumed |
| Deal queries | `deal_list_query`, `history_deal_list_query` | Available subject to account | Paper deal operations unsupported | Paper uses order dealt fields; real uses deduplicated deal IDs |
| Position ID targeting | `position_id` in positions and `place_order` | Account/position-mode verification required | Empty position schema exposes field | Use when unambiguous; block dual-side/multiple-position ambiguity |
| Futures detailed info/snapshot | Methods installed but explicitly excluded | Not required for caller-priced orders | Not required | Do not call `get_future_info` or `get_market_snapshot`; configured tick/prices are authoritative |
| Native IB parent/transmit bracket | Not present in `place_order` signature | Not exposed by this interface | Not exposed | Application-managed parent/protection/OCO state machine required |
| Global cancel-all | SDK method exists | Unsupported in some environments and unsafe for adapter scope | Officially unsupported | Prohibited; never use for strategy cleanup |

Entry supervision decision: the initial implementation uses persistent callback/timeout supervision and application-managed monotonic expiry. Native GTD is not called. Every required attribute has a fail-closed preflight state: invalid configured tick/prices or unavailable stop, GTC, account, or position state blocks new entries rather than producing an unprotected order.

### Market-data subscription audit (T1.5)

**No current design or task requires a paid market-data/quote subscription.** The user does not need to purchase a quote card for this order-execution module.

| Task/API area | Calls used | Paid quote subscription needed? | Notes |
|---|---|---:|---|
| Environment/OpenD discovery | `get_global_state` | No | Verified locally |
| Contract discovery | `get_stock_basicinfo` | No | Verified locally for 14,695 US futures rows |
| Trading calendar | `request_trading_days` | No | Verified locally for `US.ES2612` |
| Account selection | `get_acc_list` | No | Requires OpenD trade login/account access, verified locally |
| Position/order baseline | `position_list_query`, `order_list_query` | No | Verified locally on the US paper futures account |
| History/fill reconciliation | history order/deal queries, order dealt fields | No | Requires appropriate trade-account permission; paper deal limitations remain |
| Place market/limit/stop orders | `place_order` with caller-supplied prices | No | Trade permission and, for REAL, unlock/account approval are separate requirements |
| Cancel/timeout processing | `modify_order(CANCEL)` and order queries | No | Exact order IDs and monotonic deadlines; no quote feed |
| Trade notifications | Trade-context order/deal callbacks | No paid market-data subscription | This is trade-account notification handling, not a quote subscription |
| Broker-native stop triggering | `STOP`/`STOP_LIMIT`, `aux_price` | No | Broker triggers the order; client quotes are not used |
| Log-only IB quote compatibility | No-op `get_rt_data` | No | Returns non-finite fields and creates no quote context |
| Detailed futures info | `get_future_info` | Excluded | Do not call; prior permission error is historical only |
| Market snapshots | `get_market_snapshot` | Excluded | Do not call; no order decision uses snapshots |
| Order book/K-line/ticker subscriptions | Not used | Excluded | No current task may add them |
| Quote-based local stop emulation | Not used | Excluded | Would require a separate user-approved design and quote source |

Trade-account permission, paper/real account availability, OpenD login, REAL unlock, and broker support for specific order types/TIF are separate from market-data subscriptions. Paper's market/limit-DAY-only restriction remains a trading-capability limitation, not a quote-subscription blocker.

Phase 1 is complete under the subscription-free scope. REAL order/TIF capabilities remain unverified because Phase 1 intentionally performed no real-account trading.

## Phase 4–6 implementation and validation evidence — 2026-12-07

- Phase 4 combined regression passed: **39 Futu offline tests + 13 existing IB order-TIF tests = 52 passed**. `pip check` and compilation passed; the only warning was an existing event-loop deprecation from `eventkit`.
- `ibAutotrade.py` remains unchanged. No Futu source imports IB, quote contexts, snapshot/future-info APIs, native GTD, or global cancel-all.
- Read-only OpenD smoke passed using SIMULATE US futures account `********0742`: context reconnect, exact account selection, masked logs, zero positions, and zero working orders.
- `phase5_paper_validation.py` is a repeatable SIMULATE-only harness. It uses one-contract market/limit DAY requests for `US.ES2612`, de-duplicates request keys, restricts cleanup to exact test order IDs/remarks, and writes JSON evidence.
- The 2026-12-07 paper run occurred outside trading hours. OpenD rejected both order types with `Can't place orders during non-trading hours`; no order was accepted. Duplicate suppression worked after the definite rejection. Final positions and working test orders were zero. This is safety evidence only, not order-lifecycle acceptance.
- Evidence path: `C:/Project/ProjectLife/VSCode Algo Workspace DataFile/trade_log/futu_phase5/paper_validation_20261207.json`.
- T5.2 stays open for an open-session acceptance/fill/cancel/application-timeout run. Paper market/limit DAY tests cannot validate native stop/GTC protection.
- T6.1 documentation is synchronized across this design, tasks, README, AGENTS, and ARCHITECTURE. `.env.example` has only blank `FUTU_UNLOCK_PASSWORD=`.
- T6.2 stays open with REAL at **NO-GO / acceptance pending**. No real account or REAL order was used. A separate explicit real-money test approval and all paper/protection/recovery acceptance are required before go-live.
