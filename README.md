# Solana Memecoin Paper-Trading Bot

make.fun entry for "$2 Sprint: 6-Hour Solana Memecoin Paper-Trading Bot"
(10 SOL paper capital, 6-hour pump.fun replay, net PnL in SOL).

## Strategy

Buy almost every new coin early and small, let winners run to the
bonding-curve completion price (a fixed 14.7x the create price), and
cut losers fast so the 5 open-position slots recycle:

- Entry: once a coin's real SOL reserve reaches 0.3 SOL and within
  300 slots of its CreateEvent, buy at most 0.05 SOL (capped by the
  harness's 1%-of-real-reserve rule). One buy per coin, no pyramiding.
- Exits (sell the whole position): 20% stop loss, 40% fall from peak
  once the peak is 200% above cost, 1000 slots held, or 200 slots
  with no trade on the coin. No take-profit: winners are left to
  run toward the 14.7x completion price.

Grade-local on the kit's dev window (official harness, process
driver): net -0.71 SOL, 217 round trips over 217 coins, win rate
11%, max drawdown 10.8%, guardrails met. Five parameter variants
were tested on the same engine and this was the least-negative
(strict early entry, high-reserve entry, take-profit, and wider
trailing all tested worse). The dev window is not the final
window, so this is a robustness choice (small stakes, slow exits
for winners, completer upside), not a dev-overfit.

## Run

Python 3.13, standard library only. The grader runs
`python3 -P -s main.py` with `PYTHONHASHSEED=0`; `vendor/makefun_bot.py`
is the kit's own replay-v2 shim, copied unchanged.
