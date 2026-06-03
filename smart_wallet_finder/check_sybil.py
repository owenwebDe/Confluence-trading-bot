"""
Sybil checker: detects whether multiple Smart wallets share a funding source.

For each wallet, paginates back to its oldest transaction, finds the wallet
that sent the FIRST SOL transfer to it (the funder), and groups wallets by
funder. Wallets sharing a funder are almost certainly controlled by the same
person.

Reads the Smart wallets directly from copyTrading.py.
"""

import os
import re
import time
from collections import defaultdict
from pathlib import Path

import requests

HELIUS_KEY = os.getenv("HELIUS_KEY", "").strip()
if not HELIUS_KEY:
    raise SystemExit("Set HELIUS_KEY env var.")

HELIUS_URL = f"https://mainnet.helius-rpc.com/?api-key={HELIUS_KEY}"
HELIUS_REST = f"https://api.helius.xyz/v0/addresses"
COPY_TRADING_PY = Path(__file__).parent.parent / "copyTrading.py"

session = requests.Session()


def load_smart_wallets():
    """Read WALLETS dict from copyTrading.py and return only Smart* entries."""
    text = COPY_TRADING_PY.read_text(encoding="utf-8")
    out = {}
    for line in text.splitlines():
        m = re.match(r'\s*"(Smart\d+)":\s*"([1-9A-HJ-NP-Za-km-z]+)"', line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def fetch_oldest_signatures(addr):
    """Walk getSignaturesForAddress backwards to find the very oldest."""
    before = None
    last_batch = None
    for _ in range(20):  # 20 pages * 1000 = up to 20k sigs (more than enough)
        params = [addr, {"limit": 1000}]
        if before:
            params[1]["before"] = before
        try:
            r = session.post(HELIUS_URL, json={
                "jsonrpc": "2.0", "id": 1, "method": "getSignaturesForAddress", "params": params,
            }, timeout=20)
            if r.status_code != 200:
                break
            sigs = r.json().get("result") or []
        except Exception:
            break
        if not sigs:
            break
        last_batch = sigs
        if len(sigs) < 1000:
            break
        before = sigs[-1].get("signature")
        time.sleep(0.1)
    return last_batch or []


def _funder_from_tx(tx, addr):
    if not tx:
        return None
    msg = (tx.get("transaction") or {}).get("message") or {}
    # Top-level parsed transfer
    for ix in msg.get("instructions") or []:
        parsed = ix.get("parsed") or {}
        if parsed.get("type") == "transfer":
            info = parsed.get("info") or {}
            if info.get("destination") == addr:
                return info.get("source")
    # Inner parsed transfer
    inner = (tx.get("meta") or {}).get("innerInstructions") or []
    for group in inner:
        for ix in group.get("instructions") or []:
            parsed = ix.get("parsed") or {}
            if parsed.get("type") == "transfer":
                info = parsed.get("info") or {}
                if info.get("destination") == addr:
                    return info.get("source")
    # Balance-delta fallback: someone's SOL dropped, ours rose
    keys = msg.get("accountKeys") or []
    pre = (tx.get("meta") or {}).get("preBalances") or []
    post = (tx.get("meta") or {}).get("postBalances") or []
    if len(keys) == len(pre) == len(post):
        try:
            our_idx = next(i for i, k in enumerate(keys) if (k.get("pubkey") if isinstance(k, dict) else k) == addr)
        except StopIteration:
            return None
        if post[our_idx] > pre[our_idx]:
            best, best_drop = None, 0
            for i, k in enumerate(keys):
                if i == our_idx:
                    continue
                drop = pre[i] - post[i]
                if drop > best_drop:
                    best_drop = drop
                    best = k.get("pubkey") if isinstance(k, dict) else k
            return best
    return None


def find_funder(addr):
    """Return the wallet that first sent SOL to `addr`. Checks oldest ~10 txs."""
    sigs = fetch_oldest_signatures(addr)
    if not sigs:
        return None
    # The OLDEST entries are at the END of the batch (Helius returns newest-first)
    oldest_first = list(reversed(sigs[-10:]))
    for s in oldest_first:
        sig = s.get("signature")
        if not sig:
            continue
        try:
            r = session.post(HELIUS_URL, json={
                "jsonrpc": "2.0", "id": 1, "method": "getTransaction",
                "params": [sig, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}],
            }, timeout=20)
            tx = r.json().get("result") if r.status_code == 200 else None
        except Exception:
            tx = None
        funder = _funder_from_tx(tx, addr)
        if funder and funder != addr:
            return funder
        time.sleep(0.1)
    return None


def main():
    wallets = load_smart_wallets()
    print(f"Loaded {len(wallets)} Smart wallets from copyTrading.py\n")

    funders = {}
    for name, addr in wallets.items():
        print(f"  {name:<8} {addr[:8]}... ", end="", flush=True)
        f = find_funder(addr)
        funders[name] = f
        print(f"funded by {f[:12] + '...' if f else 'UNKNOWN'}")
        time.sleep(0.3)

    # Group wallets by funder
    by_funder = defaultdict(list)
    for name, f in funders.items():
        if f:
            by_funder[f].append(name)

    print("\n" + "=" * 70)
    print("FUNDING GROUPS:")
    print("=" * 70)

    suspicious_total = 0
    for funder, names in sorted(by_funder.items(), key=lambda x: -len(x[1])):
        if len(names) >= 2:
            suspicious_total += len(names)
            print(f"\n  ⚠️  SHARED FUNDER: {funder}")
            print(f"     -> {len(names)} wallets: {', '.join(names)}")

    singletons = [n for n, f in funders.items() if f and len(by_funder[f]) == 1]
    unknowns = [n for n, f in funders.items() if not f]

    print(f"\n{'=' * 70}")
    print(f"Independent (unique funders):  {len(singletons)} wallets")
    print(f"Linked (shared funders):        {suspicious_total} wallets")
    print(f"Unknown:                        {len(unknowns)} wallets")
    if singletons:
        print(f"\nClean wallets: {', '.join(singletons)}")
    if unknowns:
        print(f"Unknown funder: {', '.join(unknowns)}")


if __name__ == "__main__":
    main()
