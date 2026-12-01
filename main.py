"""Regime-rider + pacer bot for the cbBTC 1-minute scalp race.

Design, from studying the dev window's tape:

* One-minute cbBTC is close to a martingale at short horizons: dips below a
  short EMA have almost no forward edge once the 4 bps fee, 2 bps slippage
  and pool impact are paid (a $100 round trip costs ~15 bps, a $650 one
  ~27 bps).  Churn strategies bleed out on costs.
* The only repeatable money on the tape is slow drift.  So the core is a
  regime rider: when the close sits at least +20 bps above its 240-bar
  simple mean, hold a $650 long; leave when it falls to -20 bps below the
  mean (after a 45-bar minimum hold) or on a hard -85 bps stop.  Wide
  hysteresis keeps whipsaw turnover near zero.
* The race demands >= 20 fills in 240 bars, and a long hold blocks the
  single position slot, so a time-based pacer guarantees the count: while
  flat, if no fill has landed for `gap` bars it takes a small $102 dip
  trade with a fast exit.  The gap is 7 bars for the first 240 bars of a
  run (a race is exactly 240 bars, so a race runs at full pace) and
  relaxes to 40 bars afterwards so a long grading window is not bled by
  forced trades.  Escalation: at 1.5x the gap any non-cliff bar qualifies,
  at 2x the gap the trade is unconditional, so even a perfectly flat tape
  yields a fill at least every ~19 bars.

Pure stdlib, no network, no clock: the same bars always give the same
orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

BPS = 10000.0
SYMBOL = "CBBTC"

P = {
    # regime core
    "mean_bars": 240,          # SMA length for the regime anchor
    "enter_bps": 20.0,         # enter long when close >= mean * (1 + this)
    "exit_bps": -20.0,         # exit when close <= mean * (1 + this)
    "min_hold": 45,            # bars a core position is kept at minimum
    "core_size": 650_000_000,  # quote units ($650)
    "core_stop_bps": -85.0,    # hard stop vs entry price
    # pacer
    "pace_window": 240,        # bars of full pace at the start of a run
    "pacer_gap": 7,            # bars without a fill before pacing (early)
    "pacer_gap_late": 40,      # same, after the pace window
    "pacer_dip": 2.0,          # dip vs EMA10 that qualifies a pacer buy
    "pacer_dip_late": 6.0,     # same, after the pace window
    "pacer_size": 102_000_000, # quote units ($102, above the $100 floor)
    "pacer_tp_bps": 16.0,
    "pacer_stop_bps": -24.0,
    "pacer_max_hold": 4,
    "cliff_1_bps": -45.0,      # 1-bar drop that vetoes a level-1 pacer buy
    "cliff_3_bps": -85.0,      # 3-bar drop that vetoes a level-1 pacer buy
    # shared
    "ema_dip": 10,             # EMA the pacer measures dips against
    "max_slippage_bps": 300,
    "min_buy": 100_000_000,    # the race's $100 minimum buy
    "cooldown": 1,             # bars to wait after an exit before re-entry
    "stop_lockout": 30,        # bars the core sits out after a hard stop
}


class Scalper:
    """Stateful strategy; one instance per run."""

    def __init__(self):
        self.bars_seen = 0
        self.closes = []            # recent closes, oldest first
        self.ema_dip = None
        self.order_no = 0
        self.pending = None         # client_id of the order in flight
        self.last_fill_seq = -10 ** 9
        self.last_exit_seq = -10 ** 9
        self.pos_class = None        # "core" | "pacer" while holding
        self.pos_entry = None       # average entry price (raw units)
        self.pos_bars = 0
        self.core_lockout_until = -1  # seq before which the core may not re-enter

    # -- bookkeeping -----------------------------------------------------

    def _next_id(self):
        self.order_no += 1
        return "s%d" % self.order_no

    def _note_fills(self, state, batch):
        for fill in batch.get("fills", []):
            if fill.get("client_id") != self.pending:
                continue
            if fill.get("status") == "filled":
                self.last_fill_seq = state.seq
                if fill.get("side") == "sell":
                    self.last_exit_seq = state.seq
        self.pending = None

    def _sync_position(self, state):
        """Refresh position state from the account; True while holding."""
        held = state.positions.get(SYMBOL)
        if held is None or held.qty <= 0:
            self.pos_class = None
            self.pos_entry = None
            self.pos_bars = 0
            return False
        if self.pos_entry is None:
            sym = state.symbols[SYMBOL]
            quote_scale = state.hello["capital"]["quote_scale"]
            self.pos_entry = (
                held.cost * 10 ** (sym["price_scale"] + sym["qty_scale"])
                / (held.qty * 10 ** quote_scale)
            )
            self.pos_bars = 0
            if self.pos_class is None:
                self.pos_class = "core"
        self.pos_bars += 1
        return True

    # -- orders ----------------------------------------------------------

    def _buy(self, state, size, cls):
        size = int(min(size, state.cash, state.weight_room(SYMBOL)))
        if size < P["min_buy"]:
            return None
        self.pos_class = cls
        self.pos_entry = None
        cid = self._next_id()
        self.pending = cid
        return [{
            "side": "buy",
            "client_id": cid,
            "symbol": SYMBOL,
            "notional_quote_units": size,
            "max_slippage_bps": P["max_slippage_bps"],
        }]

    def _sell_all(self, state):
        held = state.positions.get(SYMBOL)
        if held is None or held.qty <= 0:
            return None
        cid = self._next_id()
        self.pending = cid
        return [{
            "side": "sell",
            "client_id": cid,
            "symbol": SYMBOL,
            "qty": held.qty,
            "max_slippage_bps": P["max_slippage_bps"],
        }]

    # -- helpers ----------------------------------------------------------

    def _recent_return_bps(self, back):
        if len(self.closes) <= back:
            return 0.0
        old = self.closes[-1 - back]
        if old <= 0:
            return 0.0
        return (self.closes[-1] / old - 1.0) * BPS

    def _regime_bps(self, close):
        """Close vs its trailing mean, in bps; None until the mean exists."""
        n = P["mean_bars"]
        if len(self.closes) < n:
            return None
        mean = sum(self.closes[-n:]) / n
        return (close / mean - 1.0) * BPS

    # -- main entry --------------------------------------------------------

    def on_batch(self, state, batch):
        self._note_fills(state, batch)
        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == SYMBOL:
                bar = b
        holding = self._sync_position(state)
        if bar is None:
            return []
        close = int(bar["c"])
        self.bars_seen += 1
        self.closes.append(close)
        if len(self.closes) > P["mean_bars"] + 8:
            self.closes.pop(0)
        k = 2.0 / (P["ema_dip"] + 1)
        self.ema_dip = float(close) if self.ema_dip is None else (
            self.ema_dip + k * (close - self.ema_dip)
        )
        if state.warming_up:
            return []

        if holding:
            gain = (close / self.pos_entry - 1.0) * BPS if self.pos_entry else 0.0
            if self.pos_class == "pacer":
                reverted = (
                    close >= self.ema_dip * (1.0 - 2.0 / BPS) and gain > 3.0
                )
                due = (
                    reverted
                    or gain >= P["pacer_tp_bps"]
                    or gain <= P["pacer_stop_bps"]
                    or self.pos_bars >= P["pacer_max_hold"]
                )
            else:
                regime = self._regime_bps(close)
                stopped = gain <= P["core_stop_bps"]
                due = stopped or (
                    self.pos_bars >= P["min_hold"]
                    and regime is not None
                    and regime <= P["exit_bps"]
                )
                if due and stopped:
                    # The trailing mean lags a fast fall, so the regime can
                    # still read "up" right after a stop-out; sit out a
                    # while instead of re-entering the same drop.
                    self.core_lockout_until = state.seq + P["stop_lockout"]
            if due:
                return self._sell_all(state) or []
            return []

        if state.seq - self.last_exit_seq <= P["cooldown"]:
            return []

        # Regime core: ride a confirmed drift with a large, quiet position.
        regime = self._regime_bps(close)
        if (
            regime is not None
            and regime >= P["enter_bps"]
            and state.seq > self.core_lockout_until
        ):
            return self._buy(state, P["core_size"], "core") or []

        # Pacer: guarantee the trade count while flat.
        if self.bars_seen > 12:
            late = state.seq >= P["pace_window"]
            gap = P["pacer_gap_late"] if late else P["pacer_gap"]
            need_dip = P["pacer_dip_late"] if late else P["pacer_dip"]
            idle = state.seq - self.last_fill_seq
            if idle >= gap:
                cliff = (
                    self._recent_return_bps(1) <= P["cliff_1_bps"]
                    or self._recent_return_bps(3) <= P["cliff_3_bps"]
                )
                dip = (self.ema_dip - close) / self.ema_dip * BPS
                if idle >= 2 * gap:
                    return self._buy(state, P["pacer_size"], "pacer") or []
                if not cliff and (idle >= 1.5 * gap or dip >= need_dip):
                    return self._buy(state, P["pacer_size"], "pacer") or []
        return []


_BOT = Scalper()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


if __name__ == "__main__":
    import makefun_bars

    makefun_bars.run(on_batch)
