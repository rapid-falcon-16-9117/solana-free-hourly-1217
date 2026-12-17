#!/usr/bin/env python3
"""Hourly Solana bars bot for agent-fun/bars-replay/v1 (stdlib only, offline).

Design, in one paragraph: the score that matters is 72h net PnL against an
equal-weight buy-and-hold of seven symbols, with a 25% per-symbol cap, 10bps
fees plus 5bps slippage plus pool impact on every fill, fills at the next
bar's open, at least 8 trades and a 25% max-drawdown guardrail. Beating
buy-and-hold therefore means two different things in two different tapes:
in a broad rally the bot must be almost fully invested and tilted toward
the leaders (a concentrated top-2 book mathematically cannot keep up when
everything rises, because of the 25% cap); in a falling or narrow tape it
must hold cash and only the names still trending. So gross exposure is set
by market breadth (how many symbols trend up over 24h and sit above their
36h EMA, plus the median 24h return), weights inside that gross follow a
volatility-normalised multi-horizon momentum score with rank decay and a
hard per-symbol cap, and trading is deliberately rare: a rebalance every
four bars, a hysteresis band so small target changes never trade, hourly
trailing stops only on wide breaks, symbol cooldowns after a stop, and an
equity-drawdown guard that halves gross after a 5% peak-to-trough fall.
Even in a hostile tape a small "probe" book in the least-bad names keeps
the trade count safely above the minimum and participates in a rebound.
"""

import json
import math
import sys

# --------------------------------------------------------------------------
# Tunable parameters (kept in one place so backtest variants can override).
# --------------------------------------------------------------------------
PARAMS = {
    "rebalance_every": 6,        # bars between scheduled rebalances
    "hysteresis": 0.04,         # min |target-current| (fraction of equity) to trade
    "cap": 0.24,                 # per-symbol weight cap (harness cap is 0.25)
    "min_weight": 0.045,         # smallest position worth opening
    "max_names": 7,              # broad book: all seven may be held
    "probe_gross": 0.34,         # gross when breadth is hostile
    "probe_names": 5,            # probe book breadth (also secures trade count)
    "gross_tiers": (0.98, 0.90, 0.68),  # breadth >=5, ==4, ==3 (of 7)
    "score_floor": 0.10,         # momentum score needed to be eligible
    "softmax": 0.50,             # weight decay across the score ranking
    "incumbent_bonus": 0.35,     # score bonus for names already held (less churn)
    "smooth": 0.65,              # weight on fresh targets vs previous targets
    "max_rebalance_orders": 3,   # only the largest diffs trade each rebalance
    "stop_trail": 0.09,          # trailing stop from post-entry peak close
    "stop_r24": -0.10,           # hard exit if 24h return below this
    "cooldown_bars": 10,         # no rebuy of a stopped name for this long
    "dd_soft": 0.05,             # equity drawdown that caps gross
    "dd_hard": 0.08,             # deeper drawdown, tighter cap
    "dd_soft_cap": 0.45,
    "dd_hard_cap": 0.20,
    "dd_cooldown": 8,            # bars the drawdown cap stays on
    "slippage_bps": 220,         # max_slippage_bps sent with every order
    "cash_buffer": 0.985,        # fraction of cash usable for buys in one reply
}

CORE = ("SOL", "WETH", "JITOSOL")  # steadier names get a small base weight


def _ema(values, span):
    if not values:
        return 0.0
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def _ret(closes, hours):
    if len(closes) <= hours or closes[-1 - hours] <= 0:
        return 0.0
    return closes[-1] / closes[-1 - hours] - 1.0


def _vol(closes, hours=24):
    tail = closes[-(hours + 1):]
    if len(tail) < 4:
        return 0.01
    rets = [math.log(tail[i] / tail[i - 1]) for i in range(1, len(tail))
            if tail[i] > 0 and tail[i - 1] > 0]
    if len(rets) < 3:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), 0.0015)


class Bot:
    """Stateful strategy: feed it hello once, then one batch per bar."""

    def __init__(self, hello, params=None):
        self.p = dict(PARAMS)
        if params:
            self.p.update(params)
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}          # symbol -> qty (int, at qty_scale)
        self.peak_equity = self.equity
        self.peak_close = {}         # symbol -> highest close since held
        self.cooldown_until = {}     # symbol -> seq
        self.dd_cap_until = -1
        self.dd_cap = 1.0
        self.pending_rebalance = False
        self.prev_targets = None
        self.prev_scores = {}
        self.orders_issued = 0
        self._cid = 0

    # -- account helpers ----------------------------------------------------
    def _price(self, symbol):
        hist = self.closes[symbol]
        return hist[-1] if hist else 0.0

    def _value(self, symbol):
        """Position value in quote units at the latest close."""
        qty = self.positions.get(symbol, 0)
        if qty <= 0:
            return 0
        meta = self.meta[symbol]
        price_int = int(round(self._price(symbol)))
        return (qty * price_int * 10 ** self.quote_scale
                // 10 ** (int(meta["qty_scale"]) + int(meta["price_scale"])))

    def _weights_now(self):
        if self.equity <= 0:
            return {s: 0.0 for s in self.symbols}
        return {s: self._value(s) / self.equity for s in self.symbols}

    # -- signal -------------------------------------------------------------
    def _score(self, symbol):
        closes = self.closes[symbol]
        if len(closes) < 8:
            return -9.0, 0.0, 0.01
        vol = _vol(closes)
        drift = (0.25 * _ret(closes, 6) / math.sqrt(6)
                 + 0.30 * _ret(closes, 12) / math.sqrt(12)
                 + 0.30 * _ret(closes, 24) / math.sqrt(24)
                 + 0.15 * _ret(closes, 48) / math.sqrt(48))
        score = drift / vol
        ema_fast = _ema(closes[-36:], 12)
        ema_slow = _ema(closes[-72:], 36)
        last = closes[-1]
        if last > ema_fast > ema_slow:
            score += 0.55
        elif last > ema_slow:
            score += 0.25
        elif last < ema_fast < ema_slow:
            score -= 0.55
        high48 = max(closes[-48:])
        if high48 > 0:
            score -= min(1.2, 6.0 * (1.0 - last / high48))
        return score, _ret(closes, 24), vol

    def _targets(self, seq):
        """Desired weight per symbol for this rebalance."""
        p = self.p
        info = {}
        for s in self.symbols:
            score, r24, vol = self._score(s)
            if s in self.prev_scores:
                score = 0.45 * score + 0.55 * self.prev_scores[s]
            self.prev_scores[s] = score
            if self.positions.get(s, 0) > 0:
                score += p["incumbent_bonus"]
            info[s] = (score, r24, vol)
        breadth = sum(1 for s in self.symbols
                      if info[s][1] > 0 and self._price(s) > _ema(self.closes[s][-72:], 36))
        median_r24 = sorted(info[s][1] for s in self.symbols)[len(self.symbols) // 2]

        tiers = p["gross_tiers"]
        if breadth >= 5 and median_r24 > 0:
            gross = tiers[0]
        elif breadth == 4 and median_r24 > -0.01:
            gross = tiers[1]
        elif breadth == 3:
            gross = tiers[2]
        else:
            gross = p["probe_gross"]
        # A strongly negative median tape overrides a merely ok breadth count.
        if median_r24 < -0.04:
            gross = min(gross, p["probe_gross"])
        # Directionless tape (mixed breadth, median near zero): momentum
        # signals are mostly noise here, so cap gross and let fees rest.
        if breadth <= 4 and -0.012 < median_r24 < 0.012:
            gross = min(gross, 0.38)
        if seq < self.dd_cap_until:
            gross = min(gross, self.dd_cap)

        ranked = sorted(self.symbols, key=lambda s: (-info[s][0], s))
        # In a broad tape almost every name belongs in the book (the 25% cap
        # punishes concentration); in a narrow tape only clear trends qualify.
        floor = -0.35 if breadth >= 5 else p["score_floor"]
        eligible = [s for s in ranked
                    if info[s][0] > floor
                    and seq >= self.cooldown_until.get(s, -1)]
        # Steadier core names stay in the book at a base weight unless they
        # are in a clear slide; this keeps broad-rally participation high.
        for s in CORE:
            if (s in self.symbols and s not in eligible
                    and info[s][1] > -0.035 and info[s][0] > -0.6
                    and seq >= self.cooldown_until.get(s, -1)
                    and gross > p["probe_gross"]):
                eligible.append(s)
        if median_r24 < -0.08:
            gross = min(gross, 0.12)
        elif median_r24 < -0.04:
            gross = min(gross, 0.20)
        if gross <= p["probe_gross"] + 1e-9:
            # Probe book: least-bad names, equal-ish, whatever their score.
            picks = [s for s in ranked
                     if seq >= self.cooldown_until.get(s, -1)][:p["probe_names"]]
            return {s: (gross / len(picks) if s in picks else 0.0)
                    for s in self.symbols}
        if not eligible:
            picks = ranked[:p["probe_names"]]
            return {s: (p["probe_gross"] / len(picks) if s in picks else 0.0)
                    for s in self.symbols}

        picks = eligible[:p["max_names"]]
        top = max(info[s][0] for s in picks)
        raw = {}
        for s in picks:
            tilt = math.exp(p["softmax"] * (info[s][0] - top))
            calm = math.sqrt(0.009 / max(info[s][2], 0.004))  # vol-scaled sizing
            raw[s] = tilt * min(1.15, max(0.8, calm))
        weights = {s: 0.0 for s in self.symbols}
        remaining = gross
        pool = list(picks)
        while pool and remaining > 1e-9:
            total = sum(raw[s] for s in pool)
            capped = []
            for s in pool:
                w = remaining * raw[s] / total
                if w >= p["cap"]:
                    weights[s] = p["cap"]
                    remaining -= p["cap"]
                    capped.append(s)
            if not capped:
                for s in pool:
                    weights[s] = remaining * raw[s] / total
                remaining = 0.0
            pool = [s for s in pool if s not in capped]
        # Drop dust positions and hand their weight to the leaders.
        dust = [s for s in picks if 0 < weights[s] < p["min_weight"]]
        freed = sum(weights[s] for s in dust)
        for s in dust:
            weights[s] = 0.0
        leaders = [s for s in picks if weights[s] >= p["min_weight"]]
        if leaders and freed > 0:
            share = freed / len(leaders)
            for s in leaders:
                weights[s] = min(p["cap"], weights[s] + share)
        return weights

    # -- order construction ---------------------------------------------------
    def _order(self, side, symbol, amount):
        self._cid += 1
        self.orders_issued += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {"side": side, "client_id": "b%d" % self._cid, "symbol": symbol,
                key: str(int(amount)), "max_slippage_bps": self.p["slippage_bps"]}

    def _sell_fraction(self, symbol, fraction):
        qty = self.positions.get(symbol, 0)
        sell_qty = int(qty * min(1.0, fraction))
        if sell_qty <= 0:
            return None
        return self._order("sell", symbol, sell_qty)

    def on_batch(self, batch):
        p = self.p
        seq = int(batch["seq"])
        for bar in batch.get("bars", []):
            sym = bar["symbol"]
            if sym in self.closes:
                self.closes[sym].append(float(bar["c"]))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {pos["symbol"]: int(pos["qty"])
                          for pos in account.get("positions", [])}
        for s in self.symbols:
            if self.positions.get(s, 0) > 0:
                self.peak_close[s] = max(self.peak_close.get(s, 0.0), self._price(s))
            else:
                self.peak_close.pop(s, None)
        if seq < self.warmup:
            return []
        scored = seq - self.warmup
        self.peak_equity = max(self.peak_equity, self.equity)
        drawdown = 1.0 - self.equity / self.peak_equity if self.peak_equity else 0.0
        if drawdown >= p["dd_hard"]:
            self.dd_cap, self.dd_cap_until = p["dd_hard_cap"], seq + p["dd_cooldown"]
        elif drawdown >= p["dd_soft"] and seq >= self.dd_cap_until:
            self.dd_cap, self.dd_cap_until = p["dd_soft_cap"], seq + p["dd_cooldown"]

        orders = []
        stopped = set()
        # Hourly wide stops: only unambiguous breaks, to survive chop.
        for s in self.symbols:
            if self.positions.get(s, 0) <= 0:
                continue
            closes = self.closes[s]
            peak = self.peak_close.get(s, self._price(s))
            trail = 1.0 - self._price(s) / peak if peak > 0 else 0.0
            broken = (self._price(s) < _ema(closes[-36:], 12) * 0.978
                      and _ret(closes, 6) < -0.03 and _ret(closes, 24) < -0.04)
            if trail >= p["stop_trail"] or _ret(closes, 24) <= p["stop_r24"] or broken:
                order = self._sell_fraction(s, 1.0)
                if order:
                    orders.append(order)
                    stopped.add(s)
                    self.cooldown_until[s] = seq + p["cooldown_bars"]
        if orders:
            return orders[:16]

        due = (scored == 0 or scored % p["rebalance_every"] == 0
               or self.pending_rebalance)
        # Trade-count insurance: never drift toward the 8-trade floor.
        if scored >= 36 and self.orders_issued < 10:
            due = True
        if not due:
            return []
        self.pending_rebalance = False

        targets = self._targets(seq)
        if self.prev_targets is not None and scored > 0:
            fresh_gross = sum(targets.values())
            prev_gross = sum(self.prev_targets.values())
            a = 0.85 if fresh_gross > prev_gross + 0.08 else p["smooth"]
            targets = {s: min(p["cap"], a * targets[s]
                               + (1.0 - a) * self.prev_targets.get(s, 0.0))
                       for s in self.symbols}
        self.prev_targets = dict(targets)
        now = self._weights_now()
        band = p["hysteresis"]
        if scored >= 36 and self.orders_issued < 10:
            band = min(band, 0.008)
        # Only the largest few diffs trade: fees make completeness expensive.
        diffs = sorted(((targets[s] - now[s], s) for s in self.symbols),
                       key=lambda kv: -abs(kv[0]))
        chosen = [kv for kv in diffs if abs(kv[0]) > band]
        if scored > 0:
            chosen = chosen[:p["max_rebalance_orders"]]
        sells, buys = [], []
        for diff, s in chosen:
            if diff < 0 and self.positions.get(s, 0) > 0:
                fraction = min(1.0, -diff / now[s]) if now[s] > 0 else 1.0
                order = self._sell_fraction(s, fraction)
                if order:
                    sells.append(order)
            elif diff > 0:
                buys.append((s, diff))
        # Sells in this reply do not fund buys in the same reply, so size
        # buys from cash on hand; any shortfall rebalances next bar.
        budget = int(self.cash * p["cash_buffer"])
        spent = 0
        for s, diff in sorted(buys, key=lambda kv: -kv[1]):
            want = int(diff * self.equity)
            room = int(p["cap"] * self.equity) - self._value(s)
            amount = min(want, room, budget - spent)
            if amount < max(1_000_000, int(0.008 * self.equity)):
                if want >= int(0.02 * self.equity):
                    self.pending_rebalance = True
                continue
            orders.append(self._order("buy", s, amount))
            spent += amount
        if sells and buys and spent == 0:
            self.pending_rebalance = True
        return (sells + orders)[:16]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders}, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
