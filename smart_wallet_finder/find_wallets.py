"""
Smart Wallet Finder

Reads creators.json from the parent folder, picks the highest-scoring leaderboard
creators, walks back through each of their best tokens to find the earliest
buyers via Helius, then ranks those buyer wallets by (frequency x avg ATH of
tokens they got into).

Output: candidates.csv  — review by hand, copy promising wallets into
copyTrading.py WALLETS dict.
"""

import csv
import json
import math
import os
import time
from collections import defaultdict
from pathlib import Path

import requests

HELIUS_KEY = os.getenv("HELIUS_KEY", "").strip()
if not HELIUS_KEY:
    raise SystemExit("Set HELIUS_KEY env var before running.")

HERE = Path(__file__).parent
CREATORS_PATH = HERE.parent / "creators.json"
OUTPUT_PATH = HERE / "candidates.csv"

# ---- Tunables ----
LEADERBOARD_ATH_FLOOR = 5_000      # mirror of main bot
LEADERBOARD_MIN_QUALIFIED = 3
MIN_LEADERBOARD_SCORE = 8.0        # only mine creators with score >= this
MAX_CREATORS = 50                  # cap creators processed (top N by score)
MAX_TOKENS_PER_CREATOR = 8         # process up to N best tokens per creator
MIN_TOKEN_ATH = 20_000             # skip tokens that never hit this ATH
EARLY_BUYERS_PER_TOKEN = 40        # how many of the very first buyers to grab
MAX_PAGES_PER_TOKEN = 10           # paginate up to 10x100 = 1000 swaps to find oldest

MIN_HITS_TO_RANK = 2               # wallet must appear in N+ early-buy lists
TOP_N_OUTPUT = 200                 # write the top N wallets to CSV

session = requests.Session()


def compute_creator_score(coins):
    qual = [c for c in coins if (c.get("ath_usd") or c.get("usd_market_cap") or 0) >= LEADERBOARD_ATH_FLOOR]
    if len(qual) < LEADERBOARD_MIN_QUALIFIED:
        return 0.0
    return sum(math.log10(c.get("ath_usd") or c.get("usd_market_cap") or 1) for c in qual)


def fetch_swaps_page(mint, before=None, source=None):
    params = {
        "api-key": HELIUS_KEY,
        "limit": 100,
        "type": "SWAP",
    }
    if source:
        params["source"] = source
    if before:
        params["before"] = before
    try:
        r = session.get(
            f"https://api.helius.xyz/v0/addresses/{mint}/transactions",
            params=params,
            timeout=20,
        )
        if r.status_code != 200:
            return []
        data = r.json()
        return data if isinstance(data, list) else []
    except (requests.RequestException, ValueError):
        return []


def get_early_buyers(mint, limit=EARLY_BUYERS_PER_TOKEN):
    """Paginate SWAP transactions for the mint (any source) all the way back to
    the start of the token's history, then return the first N unique buyers."""
    all_txs = []
    before = None
    for _ in range(MAX_PAGES_PER_TOKEN):
        page = fetch_swaps_page(mint, before)
        if not page:
            break
        all_txs.extend(page)
        if len(page) < 100:
            break  # reached the beginning
        before = page[-1].get("signature")
        time.sleep(0.15)

    all_txs.sort(key=lambda t: t.get("timestamp") or 0)

    buyers = []
    seen = set()
    for tx in all_txs:
        if len(buyers) >= limit:
            break
        # In a pump.fun SWAP buy, the user wallet receives the mint
        for tt in (tx.get("tokenTransfers") or []):
            if tt.get("mint") != mint:
                continue
            buyer = tt.get("toUserAccount")
            if not buyer or buyer in seen:
                continue
            # Skip the bonding curve account itself (it temporarily holds tokens)
            # Heuristic: if buyer also appears as fromUserAccount of the same mint
            # in the same tx, it's a curve-side leg, skip.
            from_users_same_mint = {
                x.get("fromUserAccount") for x in (tx.get("tokenTransfers") or [])
                if x.get("mint") == mint
            }
            if buyer in from_users_same_mint:
                continue
            seen.add(buyer)
            buyers.append(buyer)
            break
    return buyers


def main():
    if not CREATORS_PATH.exists():
        raise SystemExit(f"creators.json not found at {CREATORS_PATH}")

    print(f"Reading {CREATORS_PATH}")
    with open(CREATORS_PATH) as f:
        data = json.load(f)
    creators = data.get("creators") or {}

    # Score and rank
    scored = []
    for addr, c in creators.items():
        coins = c.get("coins") or []
        score = compute_creator_score(coins)
        if score >= MIN_LEADERBOARD_SCORE:
            scored.append((addr, score, coins))
    scored.sort(key=lambda x: x[1], reverse=True)
    scored = scored[:MAX_CREATORS]

    print(f"Processing {len(scored)} leaderboard creators (score >= {MIN_LEADERBOARD_SCORE})")

    # Aggregate: wallet -> {tokens: [{mint, symbol, ath_usd, creator}], ...}
    wallets = defaultdict(lambda: {"tokens": []})

    for i, (addr, score, coins) in enumerate(scored, 1):
        top_tokens = sorted(coins, key=lambda c: c.get("ath_usd") or 0, reverse=True)
        top_tokens = [t for t in top_tokens if (t.get("ath_usd") or 0) >= MIN_TOKEN_ATH]
        top_tokens = top_tokens[:MAX_TOKENS_PER_CREATOR]
        if not top_tokens:
            continue

        print(f"\n[{i}/{len(scored)}] {addr[:8]}... score={score:.1f} -> {len(top_tokens)} tokens")
        for t in top_tokens:
            mint = t.get("mint")
            ath = t.get("ath_usd") or 0
            sym = t.get("symbol") or "?"
            if not mint:
                continue
            print(f"    {sym:>10} {mint[:8]}  ATH=${ath:,.0f}", end=" ", flush=True)
            buyers = get_early_buyers(mint)
            print(f"-> {len(buyers)} early buyers")
            for b in buyers:
                wallets[b]["tokens"].append({
                    "mint": mint, "symbol": sym, "ath_usd": ath, "creator": addr,
                })
            time.sleep(0.4)  # be nice to Helius

    # Score each wallet
    candidates = []
    for w, info in wallets.items():
        toks = info["tokens"]
        if len(toks) < MIN_HITS_TO_RANK:
            continue
        avg_ath = sum(t["ath_usd"] for t in toks) / len(toks)
        # Score: log2(hits) * log10(avg_ath)
        score = math.log2(len(toks) + 1) * math.log10(avg_ath)
        candidates.append({
            "wallet": w,
            "score": score,
            "early_hits": len(toks),
            "avg_ath": avg_ath,
            "best_ath": max(t["ath_usd"] for t in toks),
            "unique_creators": len({t["creator"] for t in toks}),
            "examples": ", ".join(
                f"{t['symbol']}(${t['ath_usd']/1000:.0f}K)"
                for t in sorted(toks, key=lambda x: x["ath_usd"], reverse=True)[:3]
            ),
        })

    candidates.sort(key=lambda c: c["score"], reverse=True)
    candidates = candidates[:TOP_N_OUTPUT]

    with open(OUTPUT_PATH, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "rank", "wallet", "score", "early_hits", "unique_creators",
            "avg_ath_usd", "best_ath_usd", "example_tokens",
            "solscan", "gmgn",
        ])
        for i, c in enumerate(candidates, 1):
            w.writerow([
                i,
                c["wallet"],
                f"{c['score']:.2f}",
                c["early_hits"],
                c["unique_creators"],
                f"{c['avg_ath']:.0f}",
                f"{c['best_ath']:.0f}",
                c["examples"],
                f"https://solscan.io/account/{c['wallet']}",
                f"https://gmgn.ai/sol/address/{c['wallet']}",
            ])

    print(f"\n{'=' * 70}")
    print(f"Done. Wrote {len(candidates)} candidates to {OUTPUT_PATH}")
    print(f"\nTop 10:")
    print(f"{'rank':>4}  {'score':>6}  {'hits':>5}  {'creators':>8}  {'avg ATH':>10}  wallet")
    for i, c in enumerate(candidates[:10], 1):
        print(f"{i:>4}  {c['score']:>6.2f}  {c['early_hits']:>5}  "
              f"{c['unique_creators']:>8}  ${c['avg_ath']/1000:>8.0f}K  {c['wallet']}")


if __name__ == "__main__":
    main()
