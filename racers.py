#!/usr/bin/env python3
"""What did Aave liquidators that worked OUTSIDE the Chainlink SVR auction actually keep, and why were those
positions open to them?  Standard library only; reads the published dataset and an Arbitrum node, writes nothing
but its report.

    python3 scripts/racers.py --data /root/arbitrum-liquidations-2026-11 \
        --since 2026-12-03T00:00 --until 2026-12-06T00:00 --csv /root/racers.csv > /root/racers-check.txt

For every non-dust aave_v3 liquidation in the window that the dataset marks in_auction=0:

* why it was open: the same borrower was partly liquidated in an SVR auction up to 40 blocks (~10 s) before (the
  winner left the rest), or the transaction landed within 40 blocks after an auction for other borrowers (another
  position opened by the same price update), or the borrower was auctioned earlier than that, or neither;
* what the liquidator side kept: the net token flows of tx.from, tx.to and the event's liquidator, priced at the
  transaction's time (stablecoins at $1, other tokens from the dataset's own prices nearest in time), WETH burnt
  by the side counted as ETH it kept, minus gas. Transfers from the side to an address with no code (a wallet)
  and to contracts that pass nothing on (treasuries, fee takers) are the top of a range: they are the operator's
  own wallet or vault, or someone it pays. Profit paid out as native ETH leaves no log; those rows are reported as
  not measurable rather than as zero.

The dataset's realized bonus is priced from the public Chainlink feed; the flows are what actually moved.
"""
import argparse
import bisect
import calendar
import csv
import json
import os
import statistics
import sys
import time
import urllib.request
from collections import Counter, defaultdict

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
AAVE_POOL = "0x794a61358d6845594f94dc1db02a252b5b4814ad"
WETH = "0x82af49447d8a07e3bd95bd0d56f35241523fbab1"
ZERO = "0x" + "0" * 40
STABLES = {"0xaf88d065e77c8cc2239327c5edb3a432268e5831",  # USDC
           "0xff970a61a04b1ca14834a43f5de4533ebddb5cc8",  # USDC.e
           "0xfd086bc7cd5c481dcc9c85ebe478a1c0b69fcbb9",  # USDT0
           "0xda10009cbd5d07dd0cecc66161fc93d7c9000da1"}  # DAI
NEAR_BLOCKS = 40


class RPC:
    def __init__(self, url):
        self.url, self.n = url, 0

    def batch(self, calls):
        out = []
        for i in range(0, len(calls), 50):
            part = [{"jsonrpc": "2.0", "id": j, "method": m, "params": p} for j, (m, p) in enumerate(calls[i:i + 50])]
            for attempt in range(5):
                try:
                    req = urllib.request.Request(self.url, data=json.dumps(part).encode(),
                                                 headers={"content-type": "application/json"})
                    res = json.load(urllib.request.urlopen(req, timeout=60))
                    break
                except Exception:
                    if attempt == 4:
                        raise
                    time.sleep(1 + attempt)
            self.n += len(part)
            by = {r["id"]: r.get("result") for r in res}
            out.extend(by.get(j) for j in range(len(part)))
        return out


def ts_of(s):
    s = s.rstrip("Z")
    fmt = "%Y-%m-%dT%H:%M:%S" if len(s) > 16 else "%Y-%m-%dT%H:%M"
    return calendar.timegm(time.strptime(s, fmt))


def word(data, i):
    h = data[2 + 64 * i: 2 + 64 * (i + 1)]
    return int(h, 16) if h else 0


def addr(topic_or_word):
    return "0x" + topic_or_word[-40:].lower()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", required=True, help="folder with liquidations.csv and auctions.csv")
    ap.add_argument("--rpc", default="http://127.0.0.1:8547")
    ap.add_argument("--since", default="2026-12-03T00:00")
    ap.add_argument("--until", default="2026-12-06T00:00")
    ap.add_argument("--csv", help="also write one row per transaction here")
    a = ap.parse_args(argv)
    t0, t1 = ts_of(a.since), ts_of(a.until)
    rpc = RPC(a.rpc)
    run(a, t0, t1, rpc)


def run(a, t0, t1, rpc, out=sys.stdout):
    P = lambda *x: print(*x, file=out)
    L = list(csv.DictReader(open(os.path.join(a.data, "liquidations.csv"))))
    A = list(csv.DictReader(open(os.path.join(a.data, "auctions.csv"))))
    inwin = lambda r: t0 <= ts_of(r["time_utc"]) < t1
    f = lambda x: float(x) if x not in ("", None) else 0.0

    # ---- prices from the dataset itself: token -> sorted [(block, usd per unit)]; ETH from auctions.csv
    px = defaultdict(list)
    for r in L:
        for asset, amt, usd in ((r["collateral_asset"], r["collateral_seized"], r["collateral_seized_usd"]),
                                (r["debt_asset"], r["debt_repaid"], r["debt_repaid_usd"])):
            if f(amt) > 0 and f(usd) > 0:
                px[asset.lower()].append((int(r["block"]), f(usd) / f(amt)))
    for x in A:
        if f(x.get("eth_usd")) > 0:
            px[WETH].append((int(x["block"]), f(x["eth_usd"])))
    for k in px:
        px[k].sort()

    def price(token, block):
        if token in STABLES:
            return 1.0
        s = px.get(token)
        if not s:
            return None
        i = bisect.bisect_left(s, (block, -1.0))
        cand = [s[j] for j in (i - 1, i) if 0 <= j < len(s)]
        return min(cand, key=lambda c: abs(c[0] - block))[1]

    out_rows = [r for r in L if r["family"] == "aave_v3" and r["in_auction"] != "1" and r["dust"] != "1" and inwin(r)]
    auc = [x for x in A if inwin(x)]
    out_tx = sorted({r["tx_hash"] for r in out_rows})
    auc_tx = sorted({x["tx_hash"] for x in auc})
    P(f"window {a.since} to {a.until} UTC: {len(out_rows)} non-dust Aave liquidations outside an auction in "
      f"{len(out_tx)} transactions; {len(auc_tx)} auction transactions")

    hashes = out_tx + auc_tx
    res = rpc.batch([(m, [h]) for h in hashes for m in ("eth_getTransactionReceipt", "eth_getTransactionByHash")])
    rc = {h: res[2 * i] for i, h in enumerate(hashes)}
    tx = {h: res[2 * i + 1] for i, h in enumerate(hashes)}
    missing = [h for h in hashes if not rc[h] or not tx[h]]
    if missing:
        P(f"WARNING: {len(missing)} transactions not returned by the node, e.g. {missing[:3]}")

    # LiquidationCall topic, taken from the dataset's own (tx, log_index) so nothing is hard-coded
    liq_topic = Counter()
    for r in out_rows[:200]:
        logs = (rc.get(r["tx_hash"]) or {}).get("logs", [])
        for l in logs:
            if int(l["logIndex"], 16) == int(r["log_index"]):
                liq_topic[l["topics"][0]] += 1
    LIQ = liq_topic.most_common(1)[0][0]

    def liqs(h):
        o = []
        for l in (rc.get(h) or {}).get("logs", []):
            if l["address"].lower() == AAVE_POOL and l["topics"] and l["topics"][0] == LIQ and len(l["topics"]) == 4:
                o.append({"collateral": addr(l["topics"][1]), "debt": addr(l["topics"][2]), "user": addr(l["topics"][3]),
                          "liquidator": addr(hex(word(l["data"], 2))[2:].rjust(40, "0")), "log": int(l["logIndex"], 16)})
        return o

    blk = lambda h: int(rc[h]["blockNumber"], 16)
    idx = lambda h: int(rc[h]["transactionIndex"], 16)

    # ---- aTokens and variable-debt tokens of every asset seen, so Aave's own transfers are not called payouts
    assets = sorted({x for h in hashes if rc.get(h) for e in liqs(h) for x in (e["collateral"], e["debt"])})
    rd = rpc.batch([("eth_call", [{"to": AAVE_POOL, "data": "0x35ea6a75" + x[2:].rjust(64, "0")}, "latest"]) for x in assets])
    atoken = {}
    aave_addrs = {AAVE_POOL}
    for x, d in zip(assets, rd):
        if d and len(d) >= 2 + 64 * 11:
            at, vd = addr(hex(word(d, 8))[2:].rjust(40, "0")), addr(hex(word(d, 10))[2:].rjust(40, "0"))
            atoken[at] = x
            aave_addrs |= {at, vd}

    # ---- decimals of every token the outside transactions move
    toks = sorted({l["address"].lower() for h in out_tx if rc.get(h) for l in rc[h]["logs"]
                   if l["topics"] and l["topics"][0] == TRANSFER and len(l["topics"]) == 3})
    dec = dict(zip(toks, [int(d, 16) if d and d != "0x" else None
                          for d in rpc.batch([("eth_call", [{"to": t, "data": "0x313ce567"}, "latest"]) for t in toks])]))

    # ---- auctions: borrower -> [(block, index, tx)]
    auc_users = defaultdict(list)
    auc_blocks = []
    for h in auc_tx:
        if not rc.get(h):
            continue
        auc_blocks.append(blk(h))
        for e in liqs(h):
            auc_users[e["user"]].append((blk(h), idx(h), h))
    auc_blocks.sort()

    bonus_by_tx = defaultdict(float)
    for r in out_rows:
        bonus_by_tx[r["tx_hash"]] += f(r["realized_bonus_usd"])

    rows, recips = [], set()
    for h in out_tx:
        if not rc.get(h) or not tx.get(h):
            continue
        b, i = blk(h), idx(h)
        es = liqs(h)
        side = ({tx[h]["from"].lower(), (tx[h].get("to") or "").lower()} | {e["liquidator"] for e in es}) - {AAVE_POOL}
        # why it was open
        prior = [(ab, ai, ah) for e in es for (ab, ai, ah) in auc_users.get(e["user"], []) if (ab, ai) < (b, i)]
        j = bisect.bisect_right(auc_blocks, b) - 1
        gap = b - auc_blocks[j] if j >= 0 else None
        if prior and b - max(prior)[0] <= NEAR_BLOCKS:
            gap = b - max(prior)[0]
            why = f"rest of a position partly liquidated in an auction up to {NEAR_BLOCKS} blocks before"
        elif gap is not None and gap <= NEAR_BLOCKS:
            why = f"another position, within {NEAR_BLOCKS} blocks after an auction"
        elif prior:
            why = f"borrower liquidated in an auction earlier, more than {NEAR_BLOCKS} blocks before"
        else:
            why = "no auction nearby"
        # flows
        net, to_addr, unpriced = defaultdict(int), defaultdict(lambda: defaultdict(int)), Counter()
        sent_back = set()
        senders = {addr(l["topics"][1]) for l in rc[h]["logs"]
                   if l["topics"] and l["topics"][0] == TRANSFER and len(l["topics"]) == 3}
        for l in rc[h]["logs"]:
            t = l["topics"]
            if not t or t[0] != TRANSFER or len(t) != 3:
                continue
            tok, fr, to, v = l["address"].lower(), addr(t[1]), addr(t[2]), word(l["data"], 0)
            if fr in side and to in side:
                continue
            if tok == WETH and ZERO in (fr, to):
                continue                                   # WETH <-> ETH inside the side: value stays with it
            if to in side:
                net[tok] += v
                sent_back.add(fr)
            elif fr in side:
                net[tok] -= v
                to_addr[to][tok] += v

        def usd(tok, raw):
            under = atoken.get(tok, tok)
            d = dec.get(tok)
            p = price(under, b)
            if d is None or p is None:
                unpriced[tok] += 1
                return 0.0
            return raw / 10 ** d * p
        kept = sum(usd(t, v) for t, v in net.items())
        # end points: received from the side and sent nothing to anyone in this tx (a treasury, wallet or fee
        # collector); routers and pools pass tokens on, so they are not end points
        cand = {r for r in to_addr if r not in senders and r not in aave_addrs and r != ZERO}
        recips |= cand
        eth = price(WETH, b) or 0.0
        gas = int(rc[h]["gasUsed"], 16) * int(rc[h].get("effectiveGasPrice", "0x0"), 16) / 1e18 * eth
        rows.append({"tx": h, "block": b, "index": i, "liquidations": len(es), "why": why, "blocks_after_auction": gap,
                     "bonus_usd": bonus_by_tx[h], "kept_usd": kept, "gas_usd": gas, "cand": cand,
                     "to_cand_usd": {r: sum(usd(t, v) for t, v in to_addr[r].items()) for r in cand},
                     "unpriced": sum(unpriced.values()), "liquidator": tx[h].get("to") or ""})

    # which candidate recipients are wallets (no code)
    rl = sorted(recips)
    codes = dict(zip(rl, rpc.batch([("eth_getCode", [r, "latest"]) for r in rl])))
    for r in rows:
        r["to_wallets_usd"] = sum(v for k, v in r["to_cand_usd"].items() if codes.get(k) in ("0x", None))
        r["to_ends_usd"] = sum(r["to_cand_usd"].values())
        r["kept_hi_usd"] = r["kept_usd"] - r["gas_usd"] + r["to_ends_usd"]
        r["kept_lo_usd"] = r["kept_usd"] - r["gas_usd"]

    # ---- report
    tb = sum(r["bonus_usd"] for r in rows)
    lo = sum(r["kept_lo_usd"] for r in rows)
    hi = sum(r["kept_hi_usd"] for r in rows)
    gas = sum(r["gas_usd"] for r in rows)
    P(f"transactions analysed: {len(rows)}; RPC calls {rpc.n}; LiquidationCall topic {LIQ[:10]}…")
    P(f"bonus in the dataset (public-feed prices): ${tb:,.0f}")
    P(f"kept by the liquidator side, from its token flows, after gas (${gas:,.0f}): ${lo:,.0f} "
      f"to ${hi:,.0f} counting what it sent to end points (treasuries, wallets, fee takers) as kept; "
      f"${sum(r['to_wallets_usd'] for r in rows):,.0f} of that went to wallets")
    unm = [r for r in rows if r["bonus_usd"] > 100 and r["kept_hi_usd"] <= 0]
    P(f"not measurable from token logs (bonus > $100 but nothing visible kept, e.g. paid out as native ETH): "
      f"{len(unm)} tx, bonus ${sum(r['bonus_usd'] for r in unm):,.0f}")
    ok = [r for r in rows if r not in unm]
    if ok and sum(r["bonus_usd"] for r in ok):
        P(f"where it is measurable: {len(ok)} tx, bonus ${sum(r['bonus_usd'] for r in ok):,.0f}, kept "
          f"${sum(r['kept_lo_usd'] for r in ok):,.0f} to ${sum(r['kept_hi_usd'] for r in ok):,.0f} "
          f"= {sum(r['kept_lo_usd'] for r in ok) / sum(r['bonus_usd'] for r in ok):.0%} to "
          f"{sum(r['kept_hi_usd'] for r in ok) / sum(r['bonus_usd'] for r in ok):.0%}")
    if tb:
        P(f"  = {lo / tb:.0%} to {hi / tb:.0%} of the dataset's bonus")
    ks = sorted(r["kept_lo_usd"] for r in rows)
    if ks:
        P(f"  per transaction (low end): p10 ${ks[len(ks) // 10]:,.2f}  p50 ${statistics.median(ks):,.2f}  "
          f"p90 ${ks[min(len(ks) - 1, 9 * len(ks) // 10)]:,.2f}; negative in {sum(1 for k in ks if k < 0)}")
    P(f"transactions with tokens we could not price: {sum(1 for r in rows if r['unpriced'])}")
    P("")
    P("why the position was open to anyone:")
    for why, n in Counter(r["why"] for r in rows).most_common():
        rs = [r for r in rows if r["why"] == why]
        P(f"  {why}: {n} tx, bonus ${sum(r['bonus_usd'] for r in rs):,.0f}, kept ${sum(r['kept_lo_usd'] for r in rs):,.0f}"
          f" to ${sum(r['kept_hi_usd'] for r in rs):,.0f}")
    gaps = [r["blocks_after_auction"] for r in rows if r["blocks_after_auction"] is not None
            and r["blocks_after_auction"] <= NEAR_BLOCKS]
    if gaps:
        P(f"  blocks after the nearest auction, for the {len(gaps)} tx within {NEAR_BLOCKS}: p50 "
          f"{statistics.median(gaps):.0f}, same block {sum(1 for g in gaps if g == 0)}, "
          f"1-4 blocks {sum(1 for g in gaps if 1 <= g <= 4)}")
    P("")
    P("liquidator contracts (tx.to):")
    by = defaultdict(lambda: [0, 0.0, 0.0, 0.0, 0])
    for r in rows:
        x = by[r["liquidator"].lower()]
        x[0] += 1; x[1] += r["bonus_usd"]; x[2] += r["kept_lo_usd"]; x[3] += r["kept_hi_usd"]; x[4] += r in unm
    P(f"  {len(by)} contracts; by bonus:")
    for k, (n, bo, ke, kh, nu) in sorted(by.items(), key=lambda kv: -kv[1][1])[:12]:
        P(f"  {k}  {n:5d} tx  bonus ${bo:>10,.0f}  kept ${ke:>10,.0f} to ${kh:>10,.0f}  not measurable {nu}")
    P("")
    P("largest 10 by bonus:")
    for r in sorted(rows, key=lambda r: -r["bonus_usd"])[:10]:
        P(f"  {r['tx']}  bonus ${r['bonus_usd']:,.0f}  kept ${r['kept_lo_usd']:,.0f}..${r['kept_hi_usd']:,.0f}  "
          f"gas ${r['gas_usd']:,.2f}  {r['why']}")
    if a.csv:
        with open(a.csv, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["tx_hash", "block", "tx_index", "liquidations", "why_open", "blocks_after_auction", "bonus_usd",
                        "kept_low_usd", "kept_high_usd", "gas_usd", "to_end_points_usd", "unpriced_transfers", "liquidator"])
            for r in rows:
                w.writerow([r["tx"], r["block"], r["index"], r["liquidations"], r["why"], r["blocks_after_auction"],
                            f"{r['bonus_usd']:.2f}", f"{r['kept_lo_usd']:.2f}", f"{r['kept_hi_usd']:.2f}",
                            f"{r['gas_usd']:.4f}", f"{r['to_ends_usd']:.2f}", r["unpriced"], r["liquidator"]])
    return rows


if __name__ == "__main__":
    main()
