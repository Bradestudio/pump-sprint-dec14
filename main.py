"""Dec-14 pump.fun 6h paper sprint bot: few, strict, fee-aware trades.

Diagnosis of our Dec-13 entry (dev net PnL -0.0098 SOL, 35 round
trips): gross PnL was about zero and costs did the damage. A
0.01 SOL round trip pays roughly 1.25% curve fee per side plus
two fixed transaction fees, a hurdle near 4.6% before profit;
buying after an 8-16% rise also chased moves already spent, and
35 trips multiplied the fee drag. This revision therefore:

* trades far less: at most 24 entries, and once 20 distinct
  coins are filled only an exceptional signal may add one;
* stakes 0.03 SOL once per coin (no adds, no averaging down),
  which cuts the fixed-fee share of the hurdle to about 3.2%,
  while a -5% stop caps one coin's loss near 0.0015 SOL;
* enters earlier and stricter: price up 5-12% over the tape
  window and near its high, at least 6 SOL net inflow from at
  least 15 distinct buyers, no buyer over 25% of buy volume,
  sells at most 20% of buy volume, second-half inflow at least
  triple the first half, at least 6 SOL real reserves, fresh
  tape on a young curve;
* exits by banking +12%, cutting -5%, trailing 4% under a peak
  once +7% was reached, after 200 slots, or when window inflow
  turns clearly negative;
* keeps a pacing probe only as a guardrail backstop so the
  20-distinct-coin minimum is met even in a quiet window.

Self-contained standard library only. It speaks the replay wire
protocol itself: one JSON object per line on stdin (hello, then
batches, then done) and one reply line per batch on stdout.
Integer lamports throughout, insertion-ordered dict walks, no
clock, no environment, no randomness, no network, so repeated
runs produce byte-identical replies.
"""

import json
import sys

LAMPORTS = 1_000_000_000
PRICE_SCALE = 10 ** 12
TAPE_LEN = 10
STAKE = 3 * LAMPORTS // 100
MIN_BUY = LAMPORTS // 100
MAX_ENTRIES = 24
COIN_BAR = 20
EXCEPTIONAL_INFLOW = 10 * LAMPORTS
INFLOW_FLOOR = 6 * LAMPORTS
RESERVE_FLOOR = 6 * LAMPORTS
BUYER_FLOOR = 15
WHALE_CAP_BPS = 2500
SELL_SHARE_CAP_BPS = 2000
RISE_MIN_BPS = 500
RISE_MAX_BPS = 1200
NEAR_HIGH_BPS = 9800
ACCEL_FACTOR = 3
YOUNGEST = 20
OLDEST = 6000
FRESHEST = 25
BANK_AT = 112
STOP_AT = 95
TRAIL_ARMS_AT = 107
TRAIL_TRIPS_AT = 96
HOLD_LIMIT = 200
FADE_BELOW = -LAMPORTS // 2
BUY_SLIPPAGE_BPS = 300
SELL_SLIPPAGE_BPS = 10000
PROBE_AFTER = 5000
PROBE_SPACING = 300


def spot_price(quote_reserves, token_reserves):
    if token_reserves <= 0:
        return 0
    return quote_reserves * PRICE_SCALE // token_reserves


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.caps = hello["caps"]
        fees = hello["fees"]
        self.tx_fee = int(fees["base_fee_lamports"]) + int(
            fees["priority_fee_lamports"])
        self.cash = int(hello["capital"]["lamports"])
        self.positions = {}
        self.curves = {}
        self.pending = {}
        self.next_id = 1
        self.run_began = -1
        self.entries_sent = 0
        self.ever_filled = set()
        self.closed_out = set()
        self.meta = {}
        self.probe_mint = None
        self.probe_landed = -1
        self.probe_fired = -10 ** 9

    def curve(self, mint, slot):
        record = self.curves.get(mint)
        if record is None:
            record = {"born": slot, "tape": [], "complete": False,
                      "vq": 0, "vt": 0, "rq": 0}
            self.curves[mint] = record
        return record

    def max_buy(self, mint):
        record = self.curves.get(mint)
        if record is None or record["complete"]:
            return 0
        return record["rq"] * self.caps["max_order_bps_of_real_reserve"] // 10000

    def committed_count(self):
        mints = set(self.positions)
        for order in self.pending.values():
            if order["side"] == "buy":
                mints.add(order["mint"])
        return len(mints)

    def free_cash(self):
        free = self.cash
        for order in self.pending.values():
            free -= self.tx_fee
            if order["side"] == "buy":
                free -= int(order["quote_lamports"])
        return free

    def summarise(self, record):
        rows = record["tape"][-TAPE_LEN:]
        if not rows:
            return None
        stats = {"net": 0, "bought": 0, "sold": 0, "biggest": 0,
                 "peak": 0, "early": 0, "late": 0,
                 "opened": rows[0]["price"], "closed": rows[-1]["price"],
                 "freshest": rows[-1]["slot"]}
        wallets = set()
        split = len(rows) // 2
        for index, row in enumerate(rows):
            stats["net"] += row["net"]
            stats["bought"] += row["bought"]
            stats["sold"] += row["sold"]
            stats["biggest"] = max(stats["biggest"], row["biggest"])
            stats["peak"] = max(stats["peak"], row["price"])
            wallets |= row["wallets"]
            if index < split:
                stats["early"] += row["net"]
            else:
                stats["late"] += row["net"]
        stats["wallets"] = len(wallets)
        return stats

    def gate(self, record, slot):
        age = slot - record["born"]
        if age < YOUNGEST or age > OLDEST or record["rq"] < RESERVE_FLOOR:
            return None
        stats = self.summarise(record)
        if stats is None or slot - stats["freshest"] > FRESHEST:
            return None
        if stats["net"] < INFLOW_FLOOR or stats["wallets"] < BUYER_FLOOR:
            return None
        if stats["bought"] > 0:
            if stats["biggest"] * 10000 > stats["bought"] * WHALE_CAP_BPS:
                return None
            if stats["sold"] * 10000 > stats["bought"] * SELL_SHARE_CAP_BPS:
                return None
        if stats["opened"] <= 0:
            return None
        if stats["closed"] * 10000 < stats["opened"] * (10000 + RISE_MIN_BPS):
            return None
        if stats["closed"] * 10000 > stats["opened"] * (10000 + RISE_MAX_BPS):
            return None
        if stats["closed"] * 10000 < stats["peak"] * NEAR_HIGH_BPS:
            return None
        if stats["early"] <= 0 or stats["late"] < stats["early"] * ACCEL_FACTOR:
            return None
        return stats

    def apply(self, batch):
        for fill in batch["fills"]:
            self.pending.pop(fill["client_id"], None)
            if fill["status"] in ("rejected", "failed"):
                if fill["side"] == "buy" and self.probe_mint == fill["mint"]:
                    self.probe_mint = None
                    self.probe_landed = -1
                elif fill["side"] == "buy" and self.entries_sent > 0:
                    # A refused signal buy never traded, so it must
                    # not consume the small entry budget.
                    self.entries_sent -= 1
                continue
            self.ever_filled.add(fill["mint"])
            if fill["side"] == "buy":
                if fill["mint"] not in self.meta:
                    self.meta[fill["mint"]] = {"peak": 0,
                                               "entered": fill["slot"]}
                if self.probe_mint == fill["mint"]:
                    self.probe_landed = fill["slot"]
            elif self.probe_mint == fill["mint"]:
                self.probe_mint = None
                self.probe_landed = -1
        account = batch["account"]
        self.cash = int(account["cash_lamports"])
        self.positions = {}
        for pos in account["positions"]:
            tokens = int(pos["token_amount"])
            if tokens > 0:
                self.positions[pos["mint"]] = (tokens,
                                               int(pos["cost_lamports"]))
        for mark in batch["marks"]:
            record = self.curve(mark["mint"], mark["slot"])
            record["vq"] = int(mark["virtual_quote_reserves"])
            record["vt"] = int(mark["virtual_token_reserves"])
            record["rq"] = int(mark["real_quote_reserves"])
        fresh = {}
        buyer_totals = {}
        for event in batch["events"]:
            record = self.curve(event["mint"], event["slot"])
            if event["event"] == "CreateEvent":
                record["born"] = event["slot"]
                record["vq"] = int(event["virtual_quote_reserves"])
                record["vt"] = int(event["virtual_token_reserves"])
                record["rq"] = 0
            elif event["event"] == "TradeEvent":
                record["vq"] = int(event["virtual_quote_reserves"])
                record["vt"] = int(event["virtual_token_reserves"])
                record["rq"] = int(event["real_quote_reserves"])
                row = fresh.get(event["mint"])
                if row is None:
                    row = {"slot": batch["slot"], "price": 0, "net": 0,
                           "bought": 0, "sold": 0, "wallets": set(),
                           "biggest": 0}
                    fresh[event["mint"]] = row
                amount = int(event["sol_amount"])
                row["net"] += amount if event["is_buy"] else -amount
                if event["is_buy"]:
                    row["bought"] += amount
                    row["wallets"].add(event["user"])
                    totals = buyer_totals.setdefault(event["mint"], {})
                    totals[event["user"]] = totals.get(event["user"], 0) + amount
                    row["biggest"] = max(row["biggest"], totals[event["user"]])
                else:
                    row["sold"] += amount
                row["price"] = spot_price(record["vq"], record["vt"])
            else:
                record["complete"] = True
        for mint, row in fresh.items():
            record = self.curves.get(mint)
            if record is None or record["complete"]:
                continue
            record["tape"].append(row)
            if len(record["tape"]) > 24:
                del record["tape"][:-24]
        for mint in list(self.meta.keys()):
            if mint not in self.positions and not any(
                    o["mint"] == mint and o["side"] == "buy"
                    for o in self.pending.values()):
                del self.meta[mint]
        if len(self.curves) > 3000:
            for mint in list(self.curves.keys()):
                if len(self.curves) <= 3000:
                    break
                if mint not in self.meta and mint not in self.positions:
                    del self.curves[mint]

    def decide(self, batch):
        slot = batch["slot"]
        if self.run_began < 0:
            self.run_began = slot
        orders = []
        promised_fees = [0]

        def queue_buy(mint, amount):
            if len(orders) >= self.caps["max_orders_per_batch"]:
                return False
            amount = min(amount, self.max_buy(mint))
            if amount < MIN_BUY:
                return False
            if self.free_cash() - promised_fees[0] < amount + self.tx_fee:
                return False
            orders.append({"side": "buy", "mint": mint,
                           "quote_lamports": str(amount),
                           "max_slippage_bps": BUY_SLIPPAGE_BPS})
            promised_fees[0] += self.tx_fee
            return True

        def queue_exit(mint):
            if len(orders) >= self.caps["max_orders_per_batch"]:
                return False
            holding = self.positions.get(mint)
            if holding is None or holding[0] <= 0:
                return False
            if any(o["mint"] == mint and o["side"] == "sell"
                   for o in self.pending.values()):
                return False
            orders.append({"side": "sell", "mint": mint,
                           "token_amount": str(holding[0]),
                           "max_slippage_bps": SELL_SLIPPAGE_BPS})
            promised_fees[0] += self.tx_fee
            self.closed_out.add(mint)
            return True

        for mint in list(self.meta.keys()):
            holding = self.positions.get(mint)
            record = self.curves.get(mint)
            if holding is None or record is None:
                continue
            meta = self.meta[mint]
            value = holding[0] * record["vq"] // record["vt"] \
                if record["vt"] > 0 else 0
            cost = holding[1]
            meta["peak"] = max(meta["peak"], value)
            stats = self.summarise(record)
            bail = False
            if cost > 0 and value * 100 < cost * STOP_AT:
                bail = True
            elif cost > 0 and value * 100 >= cost * BANK_AT:
                bail = True
            elif (cost > 0 and meta["peak"] * 100 >= cost * TRAIL_ARMS_AT
                    and value * 100 < meta["peak"] * TRAIL_TRIPS_AT):
                bail = True
            elif slot - meta["entered"] >= HOLD_LIMIT:
                bail = True
            elif stats is not None and stats["net"] < FADE_BELOW:
                bail = True
            if bail:
                queue_exit(mint)

        if (self.probe_mint is not None and self.probe_landed >= 0
                and self.probe_mint in self.positions):
            queue_exit(self.probe_mint)

        free_slots = self.caps["max_open_positions"] - self.committed_count()
        if free_slots > 0 and self.entries_sent < MAX_ENTRIES:
            contenders = []
            for mint, record in self.curves.items():
                if record["complete"] or mint in self.closed_out:
                    continue
                if mint in self.positions or mint in self.meta:
                    continue
                if any(o["mint"] == mint for o in self.pending.values()):
                    continue
                stats = self.gate(record, slot)
                if stats is None:
                    continue
                if (len(self.ever_filled) >= COIN_BAR
                        and stats["net"] < EXCEPTIONAL_INFLOW):
                    continue
                contenders.append((stats["net"], stats["wallets"], mint))
            contenders.sort(key=lambda item: (item[0], item[1]),
                            reverse=True)
            for _net, _wallets, mint in contenders:
                if free_slots <= 0 or self.entries_sent >= MAX_ENTRIES:
                    break
                if queue_buy(mint, STAKE):
                    free_slots -= 1
                    self.entries_sent += 1

        elapsed = slot - self.run_began
        if (self.probe_mint is None and elapsed > PROBE_AFTER
                and len(self.ever_filled) < COIN_BAR
                and slot - self.probe_fired >= PROBE_SPACING
                and self.committed_count() < self.caps["max_open_positions"]):
            deepest = None
            deepest_reserve = 0
            for mint, record in self.curves.items():
                if (record["complete"] or mint in self.positions
                        or mint in self.meta or mint in self.ever_filled
                        or mint in self.closed_out):
                    continue
                if record["rq"] <= deepest_reserve or not record["tape"]:
                    continue
                if slot - record["tape"][-1]["slot"] > 200:
                    continue
                deepest_reserve = record["rq"]
                deepest = mint
            if deepest is not None and queue_buy(deepest, MIN_BUY):
                self.probe_mint = deepest
                self.probe_landed = -1
                self.probe_fired = slot
        return orders

    def reply(self, batch):
        self.apply(batch)
        orders = self.decide(batch)
        wire = []
        for order in orders:
            cid = "o%d" % self.next_id
            self.next_id += 1
            amount_key = "quote_lamports" if order["side"] == "buy" \
                else "token_amount"
            sent = {"side": order["side"], "client_id": cid,
                    "mint": order["mint"], amount_key: order[amount_key],
                    "max_slippage_bps": order["max_slippage_bps"]}
            wire.append(sent)
            self.pending[cid] = sent
        return {"type": "reply", "seq": batch["seq"], "orders": wire}


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin.buffer:
        if not line.strip():
            continue
        msg = json.loads(line.decode("utf-8"))
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            reply = bot.reply(msg)
            out.write(json.dumps(reply, separators=(",", ":"),
                                 ensure_ascii=False) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
