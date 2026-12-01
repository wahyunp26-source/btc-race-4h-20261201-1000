# Regime Rider — cbBTC 1-minute scalp race bot

[![Competition](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/c/btc-race-4h-20261201-1000)
[![Rank](https://make.fun/badge/btc-race-4h-20261201-1000/wahyunp26-source/btc-race-4h-20261201-1000/rank.svg)](https://make.fun/c/btc-race-4h-20261201-1000)
[![Reward](https://make.fun/badge/btc-race-4h-20261201-1000/wahyunp26-source/btc-race-4h-20261201-1000/reward.svg)](https://make.fun/c/btc-race-4h-20261201-1000)

Entry for the make.fun bounty [btc-race-4h-20261201-1000](https://make.fun/c/btc-race-4h-20261201-1000):
a paper-trading bot for cbBTC/USDC 1-minute bars — $1,000 starting capital,
orders fill at the next bar's open, ranked by net PnL over a live 4-hour
window with a ≥20-trade guardrail and a 25% max-drawdown cap.

## Strategy

Two modules share the single position slot:

* **Regime core (the earner).** Short-horizon dips on this tape have almost
  no forward edge after the 4 bps fee + 2 bps slippage + pool impact
  (~15 bps round trip at $100, ~27 bps at $650), so churn bleeds. The only
  repeatable money is slow drift. The core therefore rides regime: when the
  close is ≥ +20 bps above its 240-bar simple mean it holds a $650 long,
  and exits at −20 bps below the mean (45-bar minimum hold), with a hard
  −85 bps stop and a 30-bar lockout after any stop-out. Wide hysteresis
  keeps turnover — and cost — near zero.
* **Pacer (the compliance guarantee).** While flat, if no fill has landed
  for 7 bars the pacer takes a small $102 dip trade (fast exit: reversion,
  +16 bps take-profit, −24 bps stop, 4-bar time exit). At 1.5× the gap any
  non-cliff bar qualifies; at 2× the trade is unconditional, so even a
  perfectly flat tape produces a fill at least every ~19 bars — ≥ 25 fills
  in any 240-bar window even if the core never fires. After bar 240 the
  gap relaxes to 40 bars so a long window is not bled by forced trades
  (a race is exactly 240 bars, so a race always runs at full pace).

## Local dev grade (kit harness, process driver)

* Net PnL **+$8.60** on the 1,440-bar dev window, **53 trades**
* Max drawdown **1.16%**, 0 rejected orders, guardrails met
* Two executions reproduced byte for byte (deterministic)

## Layout

* `main.py` — the bot (pure Python stdlib, no network, no clock)
* `vendor/makefun_bars.py` — the kit SDK, vendored byte-for-byte
* `.makefun/owner.json` — make.fun ownership proof

Run it the way the harness does:

```sh
python3 -P -s main.py   # speaks agent-fun/bars-replay/v1 on stdio
```

## License

MIT — see `LICENSE`.
