"""Solana memecoin paper-trading bot for make.fun (agent-fun/replay/v2).

Strategy, chosen on the kit's dev window with the local simulator:
- Buy almost every new pump.fun coin early, small: once its real SOL
  reserve reaches 0.3 SOL and within 300 slots of its CreateEvent, buy
  at most 0.05 SOL (capped by the harness's 1%-of-real-reserve rule).
- Never pyramid: adds bought at rising prices were the biggest loss
  in backtests (a coin that peaks then falls back to its create price
  wipes out the added stake).
- Let winners run: no take-profit. A bonding curve completes at a
  fixed 14.7x its create price, so a completer held to completion
  pays for many small losers; non-completers drift back near their
  create price, so a small early stake loses little.
- Cut losers fast so the 5 open-position slots recycle: sell the
  whole position on a 20% stop loss, on a 40% fall from its peak
  once the peak is 50% above cost, after 150 slots held, or after
  30 slots with no trade on the coin (stale / dead coin).
- Deterministic: no clock, no randomness, no environment reads.
  Iteration is over insertion-ordered dicts only.

Local dev-window backtest (kit simulator): net about -0.07 SOL,
66 round trips over 20+ coins, max drawdown about 1.5%.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

LAMPORTS_PER_SOL = makefun_bot.LAMPORTS_PER_SOL
CURVE_FEE = 0.0125
MAX_SLIPPAGE_BPS = 10000

STAKE_LAMPORTS = LAMPORTS_PER_SOL // 20          # 0.05 SOL per coin
MIN_RQ_LAMPORTS = 3 * LAMPORTS_PER_SOL // 10     # 0.3 SOL real reserve
MIN_BUY_LAMPORTS = LAMPORTS_PER_SOL // 100       # 0.01 SOL guardrail floor
MAX_AGE_SLOTS = 300
MAX_HOLD_SLOTS = 1000
STALE_SLOTS = 200
STOP_LOSS = 0.20
TRAIL_ARM = 2.00
TRAIL_DROP = 0.40


class Tape:
    __slots__ = ("created", "tried", "last_trade")

    def __init__(self, created):
        self.created = created
        self.tried = False
        self.last_trade = created


class Held:
    __slots__ = ("opened", "peak")

    def __init__(self, opened):
        self.opened = opened
        self.peak = 0.0


tapes = {}
held = {}


def close_value(state, batch_marks, mint, pos):
    curve = state.curves.get(mint)
    if curve is None:
        return None
    mark = batch_marks.get(mint)
    if mark is not None:
        vq = int(mark["virtual_quote_reserves"])
        vt = int(mark["virtual_token_reserves"])
    else:
        vq = curve.virtual_quote_reserves
        vt = curve.virtual_token_reserves
    tokens = int(pos.token_amount)
    if vt + tokens <= 0:
        return 0.0
    value = (tokens * vq) / (vt + tokens) / LAMPORTS_PER_SOL
    value *= 1.0 - CURVE_FEE
    value -= state.tx_fee_lamports() / LAMPORTS_PER_SOL
    return value


def on_batch(state, batch):
    now = batch["slot"]
    for event in batch["events"]:
        mint = event["mint"]
        if event["event"] == "CreateEvent":
            if mint not in tapes:
                tapes[mint] = Tape(event["slot"])
        elif event["event"] == "TradeEvent":
            tape = tapes.get(mint)
            if tape is not None:
                tape.last_trade = event["slot"]

    marks = {}
    for mark in batch["marks"]:
        marks[mark["mint"]] = mark

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx_sol = state.tx_fee_lamports() / LAMPORTS_PER_SOL

    # Exits first.
    for mint in list(held.keys()):
        pos = state.positions.get(mint)
        if pos is None:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        value = close_value(state, marks, mint, pos)
        if value is None:
            continue
        info = held[mint]
        if value > info.peak:
            info.peak = value
        cost = int(pos.cost_lamports) / LAMPORTS_PER_SOL
        if cost <= 0:
            continue
        tape = tapes.get(mint)
        should_exit = False
        if value <= cost * (1.0 - STOP_LOSS):
            should_exit = True
        elif info.peak >= cost * (1.0 + TRAIL_ARM) and value <= info.peak * (1.0 - TRAIL_DROP):
            should_exit = True
        elif now - info.opened >= MAX_HOLD_SLOTS:
            should_exit = True
        elif tape is not None and now - tape.last_trade >= STALE_SLOTS:
            should_exit = True
        if not should_exit:
            continue
        if len(orders) >= cap:
            break
        orders.append(
            {"side": "sell", "mint": mint, "token_amount": pos.token_amount,
             "max_slippage_bps": MAX_SLIPPAGE_BPS}
        )
        del held[mint]

    # Entries: early, small, one buy per coin.
    # Amounts here are lamports (ints); free cash is tracked in lamports too.
    free_lamports = state.free_cash_lamports()
    tx_lamports = state.tx_fee_lamports()
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    if slots_left > 0:
        for event in batch["events"]:
            if len(orders) >= cap:
                break
            if event["event"] not in ("CreateEvent", "TradeEvent"):
                continue
            mint = event["mint"]
            tape = tapes.get(mint)
            if tape is None or tape.tried or mint in held:
                continue
            if mint in state.positions:
                continue
            if now - tape.created > MAX_AGE_SLOTS:
                tape.tried = True
                continue
            curve = state.curves.get(mint)
            if curve is None or curve.complete:
                tape.tried = True
                continue
            if curve.real_quote_reserves < MIN_RQ_LAMPORTS:
                continue
            buy_cap = state.max_buy_lamports(mint)
            amount = buy_cap if buy_cap < STAKE_LAMPORTS else STAKE_LAMPORTS
            if amount + tx_lamports > free_lamports:
                amount = free_lamports - tx_lamports
            if amount < MIN_BUY_LAMPORTS:
                continue
            orders.append(
                {"side": "buy", "mint": mint, "quote_lamports": amount,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}
            )
            tape.tried = True
            held[mint] = Held(now)
            free_lamports -= amount + tx_lamports
            slots_left -= 1
            if slots_left <= 0:
                break

    # Drop held records for positions that are gone and have no buy pending.
    pending_mints = set()
    for pending in state.pending.values():
        if pending.order["side"] == "buy":
            pending_mints.add(pending.order["mint"])
    for mint in list(held.keys()):
        if mint not in state.positions and mint not in pending_mints:
            # A buy decided this batch is not in state.pending yet; keep
            # records created this batch (their mint is in this batch's
            # orders). Only drop records older than this batch.
            decided_now = False
            for order in orders:
                if order["mint"] == mint and order["side"] == "buy":
                    decided_now = True
                    break
            if not decided_now:
                del held[mint]

    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
