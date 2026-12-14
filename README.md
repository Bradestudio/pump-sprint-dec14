# Pump.fun 6H Paper Sprint (Dec 14) — Strict, Fee-Aware Bot

[![make.fun · u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/Bradestudio/pump-sprint-dec14/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2/Bradestudio/pump-sprint-dec14/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-sprint-dec-14-0391a3c2)

A deterministic paper-trading bot for make.fun's "Pump.fun 6H
Paper Sprint (Dec 14): Free Entry, Top 10 Paid" bounty on the
house pumpfun-replay/v2 harness. Places go by net PnL over the
final 6-hour window; a prize needs net PnL above 0 SOL after
every fee, plus a round trip of at least 0.01 SOL on at least
20 coins and maximum drawdown of 50% or less.

## Strategy

Our Dec-13 entry on this harness scored -0.0098 SOL dev net
PnL over 35 round trips: gross PnL was near zero and costs did
the damage. A 0.01 SOL round trip pays about 1.25% curve fee
per side plus two fixed transaction fees, a hurdle near 4.6%
before profit, and entering after an 8-16% rise chased spent
moves. This revision trades far less and stricter: at most 24
entries (after 20 distinct coins, only exceptional inflow may
add one), one 0.03 SOL stake per coin with no adds, entry only
on a 5-12% rise near the window high with at least 6 SOL net
inflow from at least 15 distinct buyers, no buyer over 25% of
buy volume, sells at most 20%, second-half inflow at least
triple the first half, and at least 6 SOL real reserves.
Exits bank +12%, cut -5%, trail 4% under a peak after +7%,
time out after 200 slots, or leave when inflow turns clearly
negative. A pacing probe exists only to defend the
20-distinct-coin guardrail in a quiet window.

## Files

- `main.py` — the whole bot, self-contained Python 3 standard
  library only, speaking the replay wire protocol itself.
  Deterministic: integer lamports, no clock, no randomness,
  no network.
- `LICENSE` — MIT.

## Run

The grader runs `python3 -P -s main.py` with
`PYTHONHASHSEED=0` in a sandbox with no network. Two runs
produce byte-identical replies.
