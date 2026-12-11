#!/usr/bin/env python3
"""Recapture of the Aave liquidation bonus by Chainlink SVR auctions on Arbitrum, from this dataset alone.

    python3 research/2026-12/recapture.py --data .

Reproduces the calm and crash figures in "Chainlink SVR in a Crash: Aave Liquidations on Arbitrum"
(fiftysix.tech/research/arbitrum-liquidations-december-2026/). Standard library only.

Rules:
* Aave auctions are auction transactions whose liquidations are all aave_v3. SVR auctions for Compound and
  Venus are left out of every ratio.
* Dust rows (under the dataset's dust threshold) are left out.
* Bonus inside an auction: realized_bonus_usd as recorded (valued at the Chainlink update in the transaction).
* Bonus outside an auction: collateral and debt valued at the latest in-transaction SVR price of the same asset
  from an Aave auction up to 40 blocks before, which is the price Aave was using; otherwise as recorded.
* A row with no recorded price is valued at the nearest price of the same asset anywhere in the dataset, within
  400 blocks (about 100 seconds). Rows still without a price count as zero.
"""
import argparse, bisect, csv, os
from collections import defaultdict

f = lambda x: float(x) if x not in ("", None) else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=".")
    a = ap.parse_args()
    L = list(csv.DictReader(open(os.path.join(a.data, "liquidations.csv"))))
    A = list(csv.DictReader(open(os.path.join(a.data, "auctions.csv"))))
    by_tx = defaultdict(list)
    for r in L:
        by_tx[r["tx_hash"]].append(r)
    px, svr = defaultdict(list), defaultdict(list)
    for r in L:
        for asset, amt, usd in ((r["collateral_asset"], r["collateral_seized"], r["collateral_seized_usd"]),
                                (r["debt_asset"], r["debt_repaid"], r["debt_repaid_usd"])):
            if f(amt) and f(usd):
                px[asset].append((int(r["block"]), f(usd) / f(amt)))
                if r["family"] == "aave_v3" and r["in_auction"] == "1":
                    svr[asset].append((int(r["block"]), int(r["tx_index"]), f(usd) / f(amt)))
    for d in (px, svr):
        for k in d:
            d[k].sort()

    def near(asset, b):
        s = px.get(asset, [])
        j = bisect.bisect_left(s, (b, -1.0))
        c = [s[i] for i in (j - 1, j) if 0 <= i < len(s) and abs(s[i][0] - b) <= 400]
        return min(c, key=lambda x: abs(x[0] - b))[1] if c else None

    def svr_price(asset, b, i):
        s = svr.get(asset, [])
        j = bisect.bisect_left(s, (b, i, -1.0)) - 1
        return s[j][2] if j >= 0 and b - s[j][0] <= 40 else None

    def bonus(r, outside):
        b, i = int(r["block"]), int(r["tx_index"])
        if outside:
            pc = svr_price(r["collateral_asset"], b, i)
            if pc and f(r["collateral_seized"]):
                pd = svr_price(r["debt_asset"], b, i) or (
                    f(r["debt_repaid_usd"]) / f(r["debt_repaid"]) if f(r["debt_repaid_usd"]) else near(r["debt_asset"], b))
                if pd is not None:
                    return f(r["collateral_seized"]) * pc - f(r["debt_repaid"]) * pd
        if f(r["realized_bonus_usd"]) is not None:
            return f(r["realized_bonus_usd"])
        pc, pd = near(r["collateral_asset"], b), near(r["debt_asset"], b)
        if pc and pd and f(r["collateral_seized"]) is not None and f(r["debt_repaid"]) is not None:
            return f(r["collateral_seized"]) * pc - f(r["debt_repaid"]) * pd
        return None

    for label, lo, hi in (("calm, 8 Nov - 2 Dec", "", "2026-12-03"), ("crash, 3 - 5 Dec", "2026-12-03", "2026-12-06")):
        sel = lambda t: lo <= t < hi
        au = [x for x in A if sel(x["time_utc"]) and all(r["family"] == "aave_v3" for r in by_tx[x["tx_hash"]])]
        bids = sum(f(x["bid_usd"]) or 0 for x in au)
        inside = [r for x in au for r in by_tx[x["tx_hash"]] if r["dust"] != "1"]
        outside = [r for r in L if r["family"] == "aave_v3" and r["in_auction"] != "1" and r["dust"] != "1" and sel(r["time_utc"])]
        bi = [bonus(r, False) for r in inside]
        bo = [bonus(r, True) for r in outside]
        Bi, Bo = sum(x for x in bi if x is not None), sum(x for x in bo if x is not None)
        unpriced = sum(x is None for x in bi + bo)
        fees = sum(f(r["priority_fee_usd"]) or 0 for r in outside)
        print(f"{label}: {len(au)} Aave auctions, bids ${bids:,.0f}")
        print(f"  bonus inside auctions ${Bi:,.0f} ({len(inside)} liquidations); outside ${Bo:,.0f} ({len(outside)}); "
              f"outside share {Bo / (Bi + Bo):.1%}; rows unpriced {unpriced}")
        print(f"  bids / bonus inside {bids / Bi:.1%}; bids / all bonus {bids / (Bi + Bo):.1%}; "
              f"priority fees outside ${fees:,.0f} ({fees / Bo:.1%} of the outside bonus)")


if __name__ == "__main__":
    main()
