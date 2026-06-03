"""
Confluence-based paper trading bot.

Watches a curated wallet list. When CONFLUENCE_THRESHOLD wallets buy the same
token within CONFLUENCE_WINDOW_S seconds, opens a paper position with a
TP/SL ladder. Realistic-ish: applies simulated slippage and entry latency,
filters out airdrops/transfers, requires a minimum on-chain liquidity.
"""

import base64
import hashlib
import math
import os
import json
import struct
import time
import threading
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

import requests


# ============================ CONFIG ============================

HELIUS_KEY = os.getenv("HELIUS_KEY", "").strip()
if not HELIUS_KEY or HELIUS_KEY == "your_helius_key":
    raise SystemExit("Set HELIUS_KEY environment variable before running.")
HELIUS_URL = f"https://mainnet.helius-rpc.com/?api-key={HELIUS_KEY}"

WALLETS = {
    # --- Original 10 ---
    "clukz":      "G6fUXjMKPJzCY1rveAE6Qm7wy5U3vZgKDJmN1VPAdiZC",
    "insentos":   "7SDs3PjT2mswKQ7Zo4FTucn9gJdtuW4jaacPA65BseHS",
    "Brian":      "7pDhG6NqfzQzw5KvtGXJbVRUh4iTBgYAn68BSKjdMNC1",
    "Sebastian":  "3BLjRcxWGtR7WRshJ3hL25U3RjWr5Ud98wMcczQqk4Ei",
    "Solomon":    "DEdEW3SMPU2dCfXEcgj2YppmX9H3bnMDJaU4ctn2BQDQ",
    "No":         "Di75xbVUg3u1qcmZci3NcZ8rjFMj7tsnYEoFdEMjS4ow",
    "CNud":       "CNudZYFgpbT26fidsiNrWfHeGTBMMeVWqruZXsEkcUPc",
    "Daumen":     "8MaVa9kdt3NW4Q5HyNAm1X5LbR8PQRVDc1W8NMVK88D5",
    "MrFrog":     "4DdrfiDHpmx55i4SPssxVzS9ZaKLb8qr45NKY9Er9nNh",
    "Betman":     "BoYHJoKntk3pjkaV8qFojEonSPWmWMfQocZTwDd1bcGG",
    # --- Section A: Famous KOLs (Cented skipped — wash-trading flag) ---
    "Cooker":         "8deJ9xeUvXSJwicYptA9mHsU2rN2pDx37KWzkDkEXhU6",
    "Bastille":       "3kebnKw7cPdSkLRfiMEALyZJGZ4wdiSRvmoN4rD1yPzV",
    "PowRotation":    "Co1FRPNmJrL7GfGWUMCocsAaKsVX9a7QtyJa99kmCq3v",
    "Ansem":          "AVAZvHLR2PcWpDf8BXY4rVxNHYRBytycHkcB5z5QNXYm",
    "Moneymaykah":    "2CXbN6nuTTb4vCrtYM89SfQHMMKGPAW4mvFe6Ht4Yo6z",
    "SigilFund":      "4DPxYoJ5DgjvXPUtZdT3CYUZ3EEbSPj4zMNEVFJTd1Ts",
    "Naseem":         "5CP6zv8a17mz91v6rMruVH6ziC5qAL8GFaJzwrX9Fvup",
    "Radiance":       "FAicXNV5FVqtfbpn4Zccs71XcfGeyxBSGbqLDyDJZjke",
    "OrangieRot":     "26kZ9rg8Y5pd4j1tdT4cbT8BQRu5uDbXkaVs3L5QasHy",
    "OrangieNew":     "CpoC3hUDGDnEdSZF7egZTddgnKUeXVnoPJTNDUaM98GC",
    "Mitch":          "4Be9CvxqHW6BYiRAxW9Q3xu1ycTMWaL5z8NX4HR3ha7t",
    "Gake":           "DNfuF1L62WWyW3pNakVkyGGFzVVhj4Yr52jSmdTyeBHm",
    "Cupsey":         "suqh5sHtr8HyJ7q8scBimULPkPpA557prMG47xCHQfK",
    "CupseyNew":      "2fg5QD1eD7rzNNCsvnhmXFm5hqNgwTTG8p7kQ6f3rx6f",
    "Spuno":          "GfXQesPe3Zuwg8JhAt6Cg8euJDTVx751enp9EQQmhzPH",
    "Frank":          "CRVidEDtEUTYZisCxBZkpELzhQc9eauMLR3FWg74tReL",
    "Nach":           "9jyqFiLnruggwNn4EQwBNFXwpbLM9hrA4hV59ytyAVVz",
    "Solshotta":      "dVs7zZksjFuq73xbtUC62brFXYYuxCuPSG4wZeGiHck",
    "WolfyXBT":       "F7KSBM7SVVYUczJTCLpLJFPDEBrmrfi9ZiGru1BzAuwi",
    # --- Section B: Kolscan / Alpha Club ---
    "Letterbomb":     "BtMBMPkoNbnLF9Xn552guQq528KKXcsNBNNBre3oaQtr",
    "dv":             "BCagckXeMChUKrHEd6fKFA1uiWDtcmCXMsqaheLiUPJd",
    "Tom":            "CEUA7zVoDRqRYoeHTP58UHU6TR8yvtVbeLrX1dppqoXJ",
    "Trench":         "7ogvVKJfwgWFR1nwWXrGhpnoVvrJvajoA1FA8QSTKf1k",
    "PeacefulD":      "8AtQ4ka3dgtrH1z4Uq3Tm4YdMN3cK5RRj1eKuGNnvenm",
    "Juicyfruity":    "Cv4JVc25RZ7JV8HhEXrnxJjzebMBCqN5prB5ec43aJSz",
    "Rilsio":         "4fZFcK8ms3bFMpo1ACzEUz8bH741fQW4zhAMGd5yZMHu",
    "Tuults":         "5T229oePmJGE5Cefys8jE9Jq8C7qfGNNWy3RVA7SmwEP",
    "Doji":           "5ZuV8eqkvzYFVEKbLvGBdexL2tFv7E5BCd2HZpjqbdg",
    "Dov7":           "8nqtxpFpuXwfXG4pBLsDkkuMMPK9FjSkBMCn542HiM3v",
    "Zef":            "EjtQrPTbcMevStBkpnjsH23NfUCMhGHusTYsHuGVQZp2",
    "CoCo":           "FqojC24nUn3x6oMQC2ypBHmtH7rFAnKS6DvwsJoCMaiv",
    "TrenchGuerilla": "9St6ETbe3CFitw6UNSd8kg7kZ6STXy71wEGiERqQj89U",
    "EthanProsper":   "sAdNbe1cKNMDqDsa4npB3TfL62T14uAo2MsUQfLvzLT",
    "Theo":           "Bi4rd5FH5bYEN8scZ7wevxNZyNmKHdaBcvewdPFxYdLt",
    "Decu":           "4vw54BmAogeRV3vPKWyFet5yf8DTLcREzdSzx4rw9Ud9",
    "Jijo":           "4BdKaxN8G6ka4GYtQQWk4G4dZRUTX2vQH9GcXdBREFUk",
    "Simple":         "AeLaMjzxErZt4drbWVWvcxpVyo8p94xu5vrg41eZPFe3",
    "Til":            "EHg5YkU2SZBTvuT87rUsvxArGp3HLeye1fXaSDfuMyaf",
    "Latuche":        "GJA1HEbxGnqBhBifH9uQauzXSB53to5rhDrzmKxhSU65",
    # --- Section C: Anonymous high-PnL ---
    "CupseyyWR87":    "ASgit1viCcskiYtTtyNs8dPS31mr4VgU9efRDMp3FMQH",
    "WR90":           "4hSXPtxZgXFpo6Vxq9yqxNjcBoqWN3VoaPJWonUtupzD",
    "HighWR":         "7DKdBojSuUwAAJFk1wFX56cggpSwYssVogTiVkriqkjv",
    "Insider1":       "9Fbu5z3jLSVPGKSpFJ2LZgaPYKey43fREimG5ZrNyR8w",
    "HSSecondary":    "4yc51C6KGirDBLjpymMr7rzYuM2wNd2TxXC2rArSPBES",
    "PnL1M":          "BHCm58VsiSq9p3hqjprLAs6wtjXjtuGnz6vj1i3Upe7X",
    "PnL3M":          "9UWZFoiCHeYRLmzmDJhdMrP7wgrTw7DMSpPiT2eHgJHe",
    "PnL500K":        "8fSnLTnRViK83dDesivTsPx2wiRhwti9xoafeMGjEyLJ",
    "PnL1MWR65":      "ve94tFcRnLnwMGf7e5mUXMyAkzzcS4qkzSKZGsQV4kk",
    "FARTWhale":      "EcHQGRckdkU62ganbz1SCaWuyaHcPpT2WsgUK21Tw9Rq",
    "GMGNSmart":      "H72yLkhTnoBfhBTXXaj1RBXuirm8s8G5fcVh2XpQLggM",
    "PNUTTrader":     "HXkP2HJ3436u1urLnLsupqjtX1647bA2TtcHNWiDt49U",
    "PNUTSpec":       "Avc4fcAvrXRNnoEjwRVgM61EjwKX6smdPspGQjeRWLV1",
    "GOATTrader":     "GzNus5Ka6kjJrqKCJRHmEVLiAS3HJ9RrBp1mdnxqGXTb",
    "MOODENGWin":     "G1pRtSyKuWSjTqRDcazzKBDzqEF96i1xSURpiXj3yFcc",
    # --- Section D: Token deployers (4 rug-spam wallets skipped) ---
    "FartcoinDev":    "HyYNVYmnFmi87NsQqWzLJhUTPBKQUfgfhdbBa554nMFF",
    "ai16zDev":       "7cRkPyKwAYEPQjtYiF6Mmqo81uQGANHHedr6MtCJuryM",
    "Paymaster":      "BigrT9DAnXnzVNFQPg3VF4WvyGyifFtFMVALPVsLnvTu",
    "BertieDev":      "5CGEXBgHHhqJ7GHYooedLV4nSpAjphnhePyMccvjYgT1",
    # --- Section E: Fresh 2026 Kolscan ---
    "Silver":         "67Nwfi9hgwqhxGoovT2JGLU67uxfomLwQAWncjXXzU6U",
    "Johnson":        "J9TYAsWWidbrcZybmLSfrLzryANf4CgJBLdvwdGuC8MB",
    "MAMBA":          "4nvNc7dDEqKKLM4Sr9Kgk3t1of6f8G66kT64VoC95LYh",
    "Dior":           "87rRdssFiTJKY4MGARa4G5vQ31hmR7MxSmhzeaJ5AAxJ",
    "Giann":          "GNrmKZCxYyNiSUsjduwwPJzhed3LATjciiKVuSGrsHEC",
    "SKX":            "C4eZg1rJX6v1u7LzqermPrA1pDNNxQe6g3vyY5cHHoWq",
    "Kadenox":        "B32QbbdDAyhvUQzjcaM5j6ZVKwjCxAwGH5Xgvb9SJqnC",
    "Kilo":           "kiLogfWUXp7nby7Xi6R9t7u8ERQyRdAzg6wBjvuE49u",
    "Matt":           "3bzaJd5yZG73EVDz8xosQb7gfZm2LN5auFGh6wnP1n1f",
    "Fashr":          "719sfKUjiMThumTt2u39VMGn612BZyCcwbM5Pe8SqFYz",
    "Connor":         "9EyPAMyQvXaUWFxd2uQHvG8vpkKs33YdXvDvwmRXrUiH",
    "Trenchman":      "Hw5UKBU5k3YudnGwaykj5E8cYUidNMPuEewRRar5Xoc7",
}

# Strategy
DEMO_BALANCE_START_SOL = 10.0
POSITION_SIZE_SOL = 0.1
MAX_OPEN_POSITIONS = 8
CONFLUENCE_THRESHOLD = 2
CONFLUENCE_WINDOW_S = 120
MIN_LIQ_FOR_BUY_USD = 5_000
MAX_HOLD_S = 24 * 3600

# Realism
BUY_SLIPPAGE_PCT = 0.05
SELL_SLIPPAGE_PCT = 0.05
SIM_LATENCY_S = 15

# TP/SL — close 100% of position at first TP hit
TP_LEVELS = [
    (1.2, 1.0),  # +20% → sell ENTIRE position
]
STOP_LOSS_MULT = 0.0  # disabled — let positions run without SL (TPs and MAX_HOLD_S still apply)


# Loop cadence
SIG_POLL_INTERVAL_S = 4   # 80 wallets × 4s = 20 RPC/s — under Helius rate limits
POSITION_CHECK_INTERVAL_S = 5

# Solana mint constants
WSOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
STABLE_MINTS = {WSOL_MINT, USDC_MINT, USDT_MINT}

LOG_PATH = "paper_trades.json"
CREATORS_PATH = "creators.json"
DASHBOARD_PORT = int(os.getenv("DASHBOARD_PORT", "8080"))
DASHBOARD_FILE = "dashboard.html"

# Pump.fun frontend API
PUMPFUN_API = "https://frontend-api-v3.pump.fun"
PUMPFUN_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
    "Origin": "https://pump.fun",
    "Referer": "https://pump.fun/",
}
CREATOR_POLL_INTERVAL_S = 90  # how often each known creator gets re-polled
DUST_MCAP_USD = 5_000          # below this and not graduated => "dust" (never traded)
PUMP_FUN_PROGRAM  = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"


# ============================ BASE58 / SOLANA HELPERS ============================

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

def _b58decode(s: str) -> bytes:
    n = 0
    for c in s:
        n = n * 58 + _B58.index(c)
    raw: list = []
    while n > 0:
        raw.append(n & 0xFF)
        n >>= 8
    leading = sum(1 for c in s if c == "1")
    out = bytes([0] * leading + raw[::-1])
    # Solana pubkeys are exactly 32 bytes — pad short, trim leading zeros from long
    if len(out) < 32:
        return out.rjust(32, b"\x00")
    return out[-32:]

def _b58encode(b: bytes) -> str:
    n = int.from_bytes(b, "big")
    chars: list = []
    while n:
        n, r = divmod(n, 58)
        chars.append(_B58[r])
    leading = sum(1 for byte in b if byte == 0)
    return "1" * leading + "".join(reversed(chars))

_PUMP_PROG_BYTES = _b58decode(PUMP_FUN_PROGRAM)

def is_pumpfun_graduated(mint: str) -> bool:
    """
    Check pump.fun graduation by reading the on-chain bonding curve account.
    - Account exists with complete=False  →  still on bonding curve (not graduated)
    - Account exists with complete=True   →  graduated
    - Account does not exist              →  graduated (account closed on graduation)
    Only meaningful for mints ending in 'pump'.
    """
    mint_bytes = _b58decode(mint)
    for nonce in range(255, 240, -1):
        seed = b"bonding-curve" + mint_bytes + bytes([nonce]) + _PUMP_PROG_BYTES + b"ProgramDerivedAddress"
        pda = _b58encode(hashlib.sha256(seed).digest())
        try:
            result = helius_rpc("getAccountInfo", [pda, {"encoding": "base64"}])
            val = (result or {}).get("value")
            if val:
                raw = base64.b64decode(val["data"][0])
                return len(raw) < 49 or raw[48] != 0  # complete byte at offset 48
        except Exception:
            continue
    return True  # no bonding curve account found → graduated (account was closed)


# ============================ STATE ============================

state_lock = threading.Lock()
demo_balance_sol = DEMO_BALANCE_START_SOL
positions: dict = {}
recent_buys: dict = defaultdict(list)
trade_log: list = []
last_sigs = {addr: deque(maxlen=20) for addr in WALLETS.values()}
wallet_activity_log: deque = deque(maxlen=200)

creators_lock = threading.Lock()
creators_data: dict = {}        # creator_addr -> {address, first_seen, last_polled, stats, coins}
mint_to_creator: dict = {}      # mint -> creator_addr
new_launches_log: deque = deque(maxlen=200)
creator_lookup_inflight: set = set()  # mints currently being looked up
skipped_trades_log: deque = deque(maxlen=100)  # confluence-triggered but skipped buys

session = requests.Session()

_ath_cache: dict = {}  # pair_address → (ath_mc, fetched_at_ts)
_ATH_CACHE_TTL = 86400  # re-fetch once per day


# ============================ HELIUS ============================

def helius_rpc(method: str, params: list, timeout: int = 10) -> Optional[dict]:
    try:
        r = session.post(
            HELIUS_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=timeout,
        )
        if r.status_code != 200:
            return None
        return r.json().get("result")
    except (requests.RequestException, ValueError):
        return None


def get_recent_sigs(address: str, limit: int = 5) -> list:
    return helius_rpc("getSignaturesForAddress", [address, {"limit": limit}]) or []


def get_tx(signature: str) -> Optional[dict]:
    return helius_rpc(
        "getTransaction",
        [signature, {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0}],
        timeout=15,
    )


# ============================ BUY DETECTION ============================

def detect_buy(tx_data: Optional[dict], wallet_address: str) -> Optional[str]:
    """
    Returns the mint of a token the wallet bought, or None.
    A 'buy' requires:
      1) wallet's balance of a non-stable mint increased
      2) wallet lost meaningful SOL OR USDC/USDT in the same tx
    Filters out airdrops, transfers, dust, and failed txs.
    """
    if not tx_data:
        return None
    meta = tx_data.get("meta") or {}
    if meta.get("err"):
        return None

    pre_token = meta.get("preTokenBalances") or []
    post_token = meta.get("postTokenBalances") or []
    pre_native = meta.get("preBalances") or []
    post_native = meta.get("postBalances") or []

    raw_keys = (tx_data.get("transaction") or {}).get("message", {}).get("accountKeys") or []
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in raw_keys]

    try:
        wallet_idx = keys.index(wallet_address)
    except ValueError:
        wallet_idx = -1

    sol_lost = False
    if 0 <= wallet_idx < len(pre_native) and wallet_idx < len(post_native):
        delta_lamports = post_native[wallet_idx] - pre_native[wallet_idx]
        if delta_lamports < -5_000_000:
            sol_lost = True

    pre_map = {tb["mint"]: float(tb.get("uiTokenAmount", {}).get("uiAmount") or 0)
               for tb in pre_token if tb.get("owner") == wallet_address}
    post_map = {tb["mint"]: float(tb.get("uiTokenAmount", {}).get("uiAmount") or 0)
                for tb in post_token if tb.get("owner") == wallet_address}

    stable_lost = any(
        post_map.get(mint, 0) < pre_map.get(mint, 0) - 0.01
        for mint in (USDC_MINT, USDT_MINT)
    )

    if not (sol_lost or stable_lost):
        return None

    for mint in set(pre_map) | set(post_map):
        if mint in STABLE_MINTS:
            continue
        if post_map.get(mint, 0) > pre_map.get(mint, 0) + 1e-9:
            return mint

    return None


# ============================ PRICING ============================

_sol_price_cache = {"price": 0.0, "ts": 0.0}
_SOL_PRICE_TTL = 300  # 5 min


def get_sol_price_usd() -> float:
    now = time.time()
    if _sol_price_cache["price"] > 0 and now - _sol_price_cache["ts"] < _SOL_PRICE_TTL:
        return _sol_price_cache["price"]
    try:
        r = session.get(
            f"https://api.dexscreener.com/latest/dex/tokens/{WSOL_MINT}",
            timeout=5,
        )
        if r.status_code == 200:
            pairs = r.json().get("pairs") or []
            best = max(pairs, key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0), default=None)
            if best:
                price = float(best.get("priceUsd") or 0)
                if price > 0:
                    _sol_price_cache["price"] = price
                    _sol_price_cache["ts"] = now
                    return price
    except (requests.RequestException, ValueError):
        pass
    return _sol_price_cache["price"] or 200.0  # last-known or fallback


def get_token_metadata(mint: str) -> Optional[dict]:
    """Helius DAS getAsset — returns {symbol, name} for the mint."""
    try:
        r = session.post(
            HELIUS_URL,
            json={"jsonrpc": "2.0", "id": 1, "method": "getAsset", "params": {"id": mint}},
            timeout=10,
        )
        if r.status_code != 200:
            return None
        result = r.json().get("result") or {}
        content = result.get("content") or {}
        meta = content.get("metadata") or {}
        return {"symbol": meta.get("symbol") or "?", "name": meta.get("name") or ""}
    except (requests.RequestException, ValueError):
        return None


def get_bonding_curve_info(mint: str) -> Optional[dict]:
    """Read pump.fun bonding curve account; compute price + liquidity directly."""
    if not mint.endswith("pump"):
        return None
    mint_bytes = _b58decode(mint)
    raw = None
    for nonce in range(255, 240, -1):
        seed = b"bonding-curve" + mint_bytes + bytes([nonce]) + _PUMP_PROG_BYTES + b"ProgramDerivedAddress"
        pda = _b58encode(hashlib.sha256(seed).digest())
        try:
            result = helius_rpc("getAccountInfo", [pda, {"encoding": "base64"}])
            val = (result or {}).get("value")
            if val:
                raw = base64.b64decode(val["data"][0])
                break
        except Exception:
            continue
    if not raw or len(raw) < 49:
        return None  # account not found / invalid (likely graduated)
    # Layout: 8 disc + virtual_token, virtual_sol, real_token, real_sol, supply (5×u64) + complete bool
    virtual_token = struct.unpack_from("<Q", raw, 8)[0]
    virtual_sol = struct.unpack_from("<Q", raw, 16)[0]
    real_sol = struct.unpack_from("<Q", raw, 32)[0]
    complete = raw[48] != 0
    if complete or virtual_token == 0:
        return None
    sol_usd = get_sol_price_usd()
    if sol_usd <= 0:
        return None
    # SOL has 9 decimals, pump.fun token has 6 decimals
    price_sol = (virtual_sol / 1e9) / (virtual_token / 1e6)
    price_usd = price_sol * sol_usd
    liquidity_usd = (real_sol / 1e9) * sol_usd
    meta = get_token_metadata(mint) or {}
    return {
        "price_usd": price_usd,
        "liquidity_usd": liquidity_usd,
        "symbol": meta.get("symbol") or "?",
        "source": "bonding_curve",
    }


def _get_token_info_dexscreener(token_addr: str) -> Optional[dict]:
    try:
        r = session.get(
            f"https://api.dexscreener.com/latest/dex/tokens/{token_addr}",
            timeout=5,
        )
        if r.status_code != 200:
            return None
        pairs = r.json().get("pairs") or []
        if not pairs:
            return None
        pairs.sort(
            key=lambda p: float((p.get("liquidity") or {}).get("usd") or 0),
            reverse=True,
        )
        top = pairs[0]
        price = float(top.get("priceUsd") or 0)
        liq = float((top.get("liquidity") or {}).get("usd") or 0)
        if price > 0 and liq > 0:
            return {
                "price_usd": price,
                "liquidity_usd": liq,
                "symbol": (top.get("baseToken") or {}).get("symbol") or "?",
                "source": "dexscreener",
            }
    except (requests.RequestException, ValueError, KeyError):
        pass
    return None


def get_token_info(token_addr: str, retries: int = 1, retry_delay: float = 0.0) -> Optional[dict]:
    """DexScreener first; on-chain bonding curve fallback. Optionally retries
    when both fail (useful for brand-new tokens not indexed yet)."""
    for attempt in range(retries):
        info = _get_token_info_dexscreener(token_addr)
        if info:
            return info
        bc = get_bonding_curve_info(token_addr)
        if bc:
            return bc
        if attempt < retries - 1:
            time.sleep(retry_delay)
    return None


def get_price(token_addr: str) -> Optional[float]:
    info = get_token_info(token_addr)
    return info["price_usd"] if info else None


# ============================ STRATEGY ============================

def register_buy(mint: str, wallet_name: str):
    now = time.time()
    with state_lock:
        recent_buys[mint].append((wallet_name, now))
        recent_buys[mint] = [(w, t) for w, t in recent_buys[mint] if now - t <= CONFLUENCE_WINDOW_S]
        unique = list({w for w, _ in recent_buys[mint]})
    return len(unique), unique


def _log_skipped(mint: str, wallets: list, reason: str, detail: str = "") -> None:
    skipped_trades_log.append({
        "time": datetime.now().isoformat(timespec="seconds"),
        "mint": mint,
        "wallets": wallets,
        "reason": reason,
        "detail": detail,
    })


def paper_buy(mint: str, triggering_wallets: list) -> None:
    global demo_balance_sol

    with state_lock:
        if mint in positions:
            return
        if len(positions) >= MAX_OPEN_POSITIONS:
            print(f"  Max open positions ({MAX_OPEN_POSITIONS}) — skipping {mint[:8]}")
            _log_skipped(mint, triggering_wallets, "max_positions", f"{len(positions)}/{MAX_OPEN_POSITIONS}")
            return
        if demo_balance_sol < POSITION_SIZE_SOL:
            print(f"  Demo balance too low — skipping {mint[:8]}")
            _log_skipped(mint, triggering_wallets, "low_balance", f"{demo_balance_sol:.3f} SOL")
            return

    time.sleep(SIM_LATENCY_S)

    # Retry up to 5 times with 8-second gaps (~40s total) for brand-new tokens
    # that DexScreener / pumpswap haven't indexed yet
    info = get_token_info(mint, retries=5, retry_delay=8.0)
    if not info:
        print(f"  No DexScreener / bonding-curve data for {mint[:8]} after retries — skipping")
        _log_skipped(mint, triggering_wallets, "no_dex_data", "no pair after 40s of retries")
        return
    if info["liquidity_usd"] < MIN_LIQ_FOR_BUY_USD:
        print(f"  {info['symbol']} liq ${info['liquidity_usd']:,.0f} < ${MIN_LIQ_FOR_BUY_USD:,} — skipping")
        _log_skipped(mint, triggering_wallets, "low_liquidity", f"${info['liquidity_usd']:,.0f} < ${MIN_LIQ_FOR_BUY_USD:,}")
        return

    fill_price = info["price_usd"] * (1 + BUY_SLIPPAGE_PCT)

    with state_lock:
        if mint in positions:
            return
        demo_balance_sol -= POSITION_SIZE_SOL
        positions[mint] = {
            "symbol": info["symbol"],
            "entry_price": fill_price,
            "quote_at_entry": info["price_usd"],
            "sol_spent": POSITION_SIZE_SOL,
            "remaining_pct": 1.0,
            "tp_hit": [],
            "entry_time": time.time(),
            "triggers": triggering_wallets,
        }
        trade_log.append({
            "time": datetime.now().isoformat(timespec="seconds"),
            "action": "BUY",
            "mint": mint,
            "symbol": info["symbol"],
            "price_quoted": info["price_usd"],
            "price_filled": fill_price,
            "liquidity_usd": info["liquidity_usd"],
            "wallets": triggering_wallets,
            "demo_balance_after": demo_balance_sol,
        })

    save_log()
    print(f"  BUY {info['symbol']} ({mint[:8]}) @ ${fill_price:.8f}")
    print(f"  Triggers: {', '.join(triggering_wallets)}")
    print(f"  Liquidity: ${info['liquidity_usd']:,.0f}")
    print(f"  Demo balance: {demo_balance_sol:.3f} SOL")


def close_partial(mint: str, pct_of_original: float, multiplier: float, reason: str):
    """Caller MUST hold state_lock."""
    global demo_balance_sol
    pos = positions[mint]
    sol_back = pos["sol_spent"] * pct_of_original * multiplier * (1 - SELL_SLIPPAGE_PCT)
    demo_balance_sol += sol_back
    pos["remaining_pct"] -= pct_of_original
    pnl = sol_back - (pos["sol_spent"] * pct_of_original)
    trade_log.append({
        "time": datetime.now().isoformat(timespec="seconds"),
        "action": reason,
        "mint": mint,
        "symbol": pos["symbol"],
        "multiplier": multiplier,
        "pct_sold": pct_of_original,
        "sol_back": sol_back,
        "pnl_sol": pnl,
        "demo_balance_after": demo_balance_sol,
    })
    save_log()
    return pnl, sol_back


def manual_close(mint: str) -> dict:
    """User-initiated full close of an open position at current market price."""
    with state_lock:
        if mint not in positions:
            return {"ok": False, "error": "no such position"}
        pos = positions[mint]
    price = get_price(mint)
    if price is None:
        return {"ok": False, "error": "no price available — try again in a moment"}
    multiplier = price / pos["entry_price"]
    with state_lock:
        if mint not in positions:
            return {"ok": False, "error": "position closed concurrently"}
        remaining = positions[mint]["remaining_pct"]
        pnl, sol_back = close_partial(mint, remaining, multiplier, "MANUAL_CLOSE")
        del positions[mint]
    print(f"  MANUAL_CLOSE {pos['symbol']} ({mint[:8]}) @ {multiplier:.2f}x "
          f"-> {sol_back:.4f} SOL (pnl {pnl:+.4f})")
    return {"ok": True, "multiplier": multiplier, "pnl_sol": pnl, "sol_back": sol_back}


def check_positions() -> None:
    now = time.time()
    for mint in list(positions.keys()):
        with state_lock:
            pos = positions.get(mint)
        if not pos:
            continue
        price = get_price(mint)
        if price is None:
            continue
        multiplier = price / pos["entry_price"]

        with state_lock:
            if mint not in positions:
                continue
            positions[mint]["last_price"] = price
            positions[mint]["last_check_time"] = now

            # Cleanup legacy partial-TP leftovers: any position that already
            # fired a TP under the old ladder shouldn't linger as "open".
            # Close it out at current price so it moves to trade history.
            if positions[mint]["tp_hit"]:
                remaining = positions[mint]["remaining_pct"]
                pnl, sol_back = close_partial(mint, remaining, multiplier, "TP_CLEANUP")
                print(f"  CLEANUP {pos['symbol']} (legacy partial-TP) @ {multiplier:.2f}x -> "
                      f"{sol_back:.4f} SOL (pnl {pnl:+.4f})")
                del positions[mint]
                continue

            if multiplier <= STOP_LOSS_MULT:
                pnl, sol_back = close_partial(mint, positions[mint]["remaining_pct"], multiplier, "STOP_LOSS")
                print(f"  SL {pos['symbol']} @ {multiplier:.2f}x -> {sol_back:.4f} SOL (pnl {pnl:+.4f})")
                del positions[mint]
                continue

            if now - pos["entry_time"] > MAX_HOLD_S:
                pnl, sol_back = close_partial(mint, positions[mint]["remaining_pct"], multiplier, "TIMEOUT")
                print(f"  TIMEOUT {pos['symbol']} @ {multiplier:.2f}x -> {sol_back:.4f} SOL (pnl {pnl:+.4f})")
                del positions[mint]
                continue

            # Close ENTIRE remaining position on first TP threshold crossed
            for tp_mult, _tp_pct in TP_LEVELS:
                if multiplier >= tp_mult and positions[mint]["remaining_pct"] > 0.001:
                    remaining = positions[mint]["remaining_pct"]
                    pnl, sol_back = close_partial(mint, remaining, multiplier, f"TP_{tp_mult}x")
                    print(f"  TP {tp_mult}x {pos['symbol']} (full close @ {multiplier:.2f}x) -> "
                          f"{sol_back:.4f} SOL (pnl {pnl:+.4f})")
                    del positions[mint]
                    break


# ============================ POLLING ============================

def process_wallet(name: str, address: str) -> None:
    sigs = get_recent_sigs(address, limit=5)
    if not sigs:
        return

    seen = set(last_sigs[address])
    new_sigs = [s for s in sigs if s.get("signature") and s["signature"] not in seen]

    for sig_info in reversed(new_sigs):  # oldest first → confluence ordering is right
        sig = sig_info["signature"]
        if sig_info.get("err"):
            last_sigs[address].append(sig)
            continue
        tx = get_tx(sig)
        if tx is None:
            last_sigs[address].append(sig)
            continue
        mint = detect_buy(tx, address)
        if mint:
            print(f"  {name} bought {mint[:8]}")
            with state_lock:
                wallet_activity_log.append({
                    "time": datetime.now().isoformat(timespec="seconds"),
                    "wallet": name,
                    "mint": mint,
                    "signature": sig,
                })
            save_log()
            threading.Thread(target=creator_lookup_worker, args=(mint,), daemon=True).start()
            count, wallets = register_buy(mint, name)
            if count >= CONFLUENCE_THRESHOLD:
                print(f"  CONFLUENCE on {mint[:8]}: {count} wallets ({', '.join(wallets)})")
                threading.Thread(target=paper_buy, args=(mint, wallets), daemon=True).start()
        last_sigs[address].append(sig)


def prime_signature_history() -> None:
    print("Priming signature history (existing trades won't trigger)...")
    with ThreadPoolExecutor(max_workers=80) as exe:
        futures = {addr: exe.submit(get_recent_sigs, addr, 5) for addr in WALLETS.values()}
        for addr, fut in futures.items():
            for s in (fut.result() or []):
                if s.get("signature"):
                    last_sigs[addr].append(s["signature"])
    total = sum(len(v) for v in last_sigs.values())
    print(f"  Primed {total} signatures.\n")


# ============================ STATS / OUTPUT ============================

def print_summary() -> None:
    buys = [t for t in trade_log if t["action"] == "BUY"]
    exits = [t for t in trade_log if t["action"] != "BUY"]
    realized = sum(t["pnl_sol"] for t in exits)
    wins = [t for t in exits if t["pnl_sol"] > 0]
    losses = [t for t in exits if t["pnl_sol"] <= 0]

    print("\n" + "=" * 50)
    print(" SESSION SUMMARY")
    print("=" * 50)
    print(f"Demo balance:        {demo_balance_sol:.4f} SOL  (start: {DEMO_BALANCE_START_SOL})")
    print(f"Net realized PnL:    {realized:+.4f} SOL")
    print(f"Open positions:      {len(positions)}")
    print(f"Buys executed:       {len(buys)}")
    print(f"Exit events:         {len(exits)}  ({len(wins)} wins / {len(losses)} losses)")
    if exits:
        print(f"Win rate (exits):    {100 * len(wins) / len(exits):.1f}%")
        best = max(exits, key=lambda x: x["pnl_sol"])
        worst = min(exits, key=lambda x: x["pnl_sol"])
        print(f"Best exit:           {best['symbol']} {best['action']} {best['pnl_sol']:+.4f} SOL")
        print(f"Worst exit:          {worst['symbol']} {worst['action']} {worst['pnl_sol']:+.4f} SOL")
    print("=" * 50)


def save_log() -> None:
    try:
        with open(LOG_PATH, "w") as f:
            json.dump(
                {
                    "demo_balance_end": demo_balance_sol,
                    "open_positions": positions,
                    "trades": trade_log,
                    "wallet_activity": list(wallet_activity_log),
                    "skipped_trades": list(skipped_trades_log),
                },
                f,
                indent=2,
                default=str,
            )
    except OSError as e:
        print(f"Could not save log: {e}")


def load_log() -> None:
    global demo_balance_sol
    if not os.path.exists(LOG_PATH):
        return
    try:
        with open(LOG_PATH, "r") as f:
            data = json.load(f)
        demo_balance_sol = float(data.get("demo_balance_end") or DEMO_BALANCE_START_SOL)
        for mint, pos in (data.get("open_positions") or {}).items():
            positions[mint] = pos
        for t in data.get("trades") or []:
            trade_log.append(t)
        for a in data.get("wallet_activity") or []:
            wallet_activity_log.append(a)
        for s in data.get("skipped_trades") or []:
            skipped_trades_log.append(s)
        if positions or trade_log or wallet_activity_log:
            print(f"Restored {len(positions)} open position(s), {len(trade_log)} trade(s), {len(wallet_activity_log)} activity entries, balance {demo_balance_sol:.3f} SOL")
    except (OSError, ValueError) as e:
        print(f"Could not load log: {e}")


# ============================ PUMP.FUN / CREATORS ============================

def pumpfun_get(path: str, params: Optional[dict] = None, timeout: int = 12) -> Optional[object]:
    try:
        r = session.get(
            f"{PUMPFUN_API}{path}",
            params=params,
            headers=PUMPFUN_HEADERS,
            timeout=timeout,
        )
        if r.status_code != 200:
            return None
        return r.json()
    except (requests.RequestException, ValueError):
        return None


def fetch_pumpfun_coin(mint: str) -> Optional[dict]:
    data = pumpfun_get(f"/coins/{mint}")
    return data if isinstance(data, dict) else None


def fetch_creator_coins(creator: str, limit: int = 200) -> Optional[list]:
    data = pumpfun_get(
        "/coins",
        params={
            "creator": creator,
            "offset": 0,
            "limit": limit,
            "sort": "created_timestamp",
            "order": "DESC",
        },
    )
    return data if isinstance(data, list) else None


def fetch_token_ath_mc(pair_address: str, current_mc: float) -> float:
    """
    Return ATH market cap for a token using GeckoTerminal daily OHLCV.
    Uses a 24-hour cache per pair to avoid hammering the API.
    Falls back to current_mc if the request fails or returns no candles.
    """
    now = time.time()
    cached = _ath_cache.get(pair_address)
    if cached and now - cached[1] < _ATH_CACHE_TTL:
        return max(current_mc, cached[0])

    if not pair_address or current_mc <= 0:
        return current_mc
    try:
        r = session.get(
            f"https://api.geckoterminal.com/api/v2/networks/solana/pools/{pair_address}/ohlcv/day",
            params={"limit": 365, "currency": "usd", "token": "base"},
            headers={"Accept": "application/json;version=20230302"},
            timeout=15,
        )
        if r.status_code != 200:
            return current_mc
        candles = ((r.json().get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
        if not candles:
            return current_mc
        highs = [float(c[2]) for c in candles if len(c) >= 3 and c[2] and float(c[2]) > 0]
        if not highs:
            return current_mc
        max_high = max(highs)
        last_close = float(candles[-1][4]) if len(candles[-1]) >= 5 and candles[-1][4] else 0
        if last_close > 0:
            ath_mc = current_mc * (max_high / last_close)
        else:
            ath_mc = current_mc
        result = max(current_mc, ath_mc)
        _ath_cache[pair_address] = (result, now)
        return result
    except Exception:
        return current_mc


def fetch_creator_coins_helius(creator: str, source_mint: Optional[str] = None, already_graduated: Optional[set] = None) -> Optional[list]:
    """
    Fallback when pump.fun is blocked: find creator's tokens via Helius Enhanced API
    (type=CREATE, source=PUMP_FUN) and check graduation via DexScreener Raydium pairs.
    """
    try:
        r = session.get(
            f"https://api.helius.xyz/v0/addresses/{creator}/transactions",
            params={
                "api-key": HELIUS_KEY,
                "limit": 100,
                "source": "PUMP_FUN",
                "type": "CREATE",
            },
            timeout=15,
        )
        raw = r.json()
        # Helius returns {"error": "..."} when no events found — treat as empty, not failure
        txs = raw if isinstance(raw, list) else []
    except (requests.RequestException, ValueError):
        return None

    mints: dict = {}
    for tx in txs:
        accs = tx.get("accountData") or []
        fee_payer = accs[0].get("account") if accs else None
        if fee_payer != creator:
            continue
        for tt in (tx.get("tokenTransfers") or []):
            mint = tt.get("mint")
            to_wallet = tt.get("toUserAccount")
            if mint and mint.endswith("pump") and to_wallet == creator:
                mints.setdefault(mint, {
                    "mint": mint, "symbol": "?", "name": "",
                    "created_timestamp": None, "usd_market_cap": 0, "complete": False,
                })

    if source_mint:
        mints.setdefault(source_mint, {
            "mint": source_mint, "symbol": "?", "name": "",
            "created_timestamp": None, "usd_market_cap": 0, "complete": False,
        })

    if not mints:
        return []

    # Enrich with DexScreener data in batches of 20
    mint_list = list(mints.keys())
    for i in range(0, len(mint_list), 20):
        batch = mint_list[i:i + 20]
        try:
            r = session.get(
                f"https://api.dexscreener.com/latest/dex/tokens/{','.join(batch)}",
                timeout=10,
            )
            if r.status_code != 200:
                continue
            pairs = r.json().get("pairs") or []
            for pair in pairs:
                mint = (pair.get("baseToken") or {}).get("address")
                if not mint or mint not in mints:
                    continue
                sym = (pair.get("baseToken") or {}).get("symbol")
                name = (pair.get("baseToken") or {}).get("name")
                if sym:
                    mints[mint]["symbol"] = sym
                if name:
                    mints[mint]["name"] = name
                fdv = float(pair.get("fdv") or 0)
                liq = float((pair.get("liquidity") or {}).get("usd") or 0)
                mc = fdv or liq
                if mc and mc > mints[mint].get("usd_market_cap", 0):
                    mints[mint]["usd_market_cap"] = mc
                pair_addr = pair.get("pairAddress")
                if pair_addr:
                    mints[mint].setdefault("_pair_addrs", []).append(pair_addr)
        except (requests.RequestException, ValueError):
            continue

    # Fetch ATH from GeckoTerminal OHLCV (cached per pair for 24 h)
    for mint, info in mints.items():
        pair_addrs = info.pop("_pair_addrs", [])
        mc = info.get("usd_market_cap", 0)
        if not pair_addrs or mc <= 0:
            continue
        best_ath = mc
        for pa in pair_addrs[:3]:
            best_ath = max(best_ath, fetch_token_ath_mc(pa, mc))
        info["ath_usd"] = best_ath

    # On-chain graduation check — skip mints already known to be graduated (permanent)
    for mint, info in mints.items():
        if mint.endswith("pump"):
            if already_graduated and mint in already_graduated:
                info["complete"] = True
            else:
                info["complete"] = is_pumpfun_graduated(mint)

    return list(mints.values())


LEADERBOARD_ATH_FLOOR = 5_000      # tokens below this ATH don't count toward score
LEADERBOARD_MIN_QUALIFIED = 3      # need at least this many qualifying tokens to rank


def compute_creator_score(coins: list) -> dict:
    qualifying = [c for c in coins if (c.get("ath_usd") or c.get("usd_market_cap") or 0) >= LEADERBOARD_ATH_FLOOR]
    if len(qualifying) < LEADERBOARD_MIN_QUALIFIED:
        return {"score": 0, "qualifying": len(qualifying), "best_ath": 0, "avg_ath": 0}
    aths = [c.get("ath_usd") or c.get("usd_market_cap") or 0 for c in qualifying]
    score = sum(math.log10(a) for a in aths)
    return {
        "score": round(score, 2),
        "qualifying": len(qualifying),
        "best_ath": max(aths),
        "avg_ath": sum(aths) / len(aths),
    }


def analyze_creator(coins: list) -> dict:
    total = len(coins)
    graduated = sum(1 for c in coins if c.get("complete"))
    dust = sum(
        1 for c in coins
        if not c.get("complete") and (c.get("usd_market_cap") or 0) < DUST_MCAP_USD
    )
    active = total - graduated - dust
    rate = (graduated / total) if total else 0.0
    return {
        "total": total,
        "graduated": graduated,
        "dust": dust,
        "active": active,
        "graduation_rate": rate,
    }


def _slim_coin(c: dict, existing_ath: float = 0.0) -> dict:
    mc = c.get("usd_market_cap") or 0
    return {
        "mint": c.get("mint"),
        "name": c.get("name"),
        "symbol": c.get("symbol"),
        "created_timestamp": c.get("created_timestamp"),
        "usd_market_cap": mc,
        "ath_usd": max(existing_ath, c.get("ath_usd") or mc),
        "complete": bool(c.get("complete")),
    }


def get_creator_from_chain(mint: str) -> Optional[str]:
    """
    Resolve a token's creator using Helius only — no pump.fun needed.
    Fetches up to 1000 signatures for the mint and reads the fee payer
    of the oldest transaction, which is always the creator wallet.
    """
    sigs = helius_rpc("getSignaturesForAddress", [mint, {"limit": 1000}]) or []
    if not sigs:
        return None
    creation_sig = sigs[-1].get("signature")
    if not creation_sig:
        return None
    tx = get_tx(creation_sig)
    if not tx:
        return None
    raw_keys = (tx.get("transaction") or {}).get("message", {}).get("accountKeys") or []
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in raw_keys]
    return keys[0] if keys else None  # account index 0 is always the fee payer / creator


def update_creator(creator: str, *, source_mint: Optional[str] = None) -> None:
    """
    Re-poll the creator's full coin list. Tries pump.fun first; if blocked falls
    back to Helius Enhanced API + DexScreener for graduation data.
    Detects new launches since last poll and pushes them to new_launches_log.
    """
    now = time.time()
    coins = fetch_creator_coins(creator, limit=200)

    new_mints: list = []
    with creators_lock:
        existing = creators_data.get(creator)

    if coins is None:
        # pump.fun blocked — always use Helius so graduation/ATH stay current
        with creators_lock:
            existing_snap = creators_data.get(creator)
        # Fall back to stored source_mint so monitor-loop re-polls don't lose the token
        effective_source_mint = source_mint or (existing_snap or {}).get("source_mint")
        already_grad = {
            ec["mint"] for ec in (existing_snap or {}).get("coins") or []
            if ec.get("complete") and ec.get("mint")
        }
        coins = fetch_creator_coins_helius(creator, source_mint=effective_source_mint, already_graduated=already_grad)

    with creators_lock:
        existing = creators_data.get(creator)

        if coins is None:
            # Both APIs failed — register creator address only
            if not existing:
                creators_data[creator] = {
                    "address": creator,
                    "first_seen": now,
                    "last_polled": now,
                    "source_mint": source_mint,
                    "stats": None,
                    "coins": [],
                }
            return

        # Build ATH lookup from existing coin data so we never lose a high watermark
        existing_ath: dict = {}
        for ec in (existing.get("coins") or []) if existing else []:
            m = ec.get("mint")
            if m:
                existing_ath[m] = ec.get("ath_usd") or ec.get("usd_market_cap") or 0

        existing_mints = set(existing_ath.keys())
        for c in coins:
            m = c.get("mint")
            if not m:
                continue
            if existing and m not in existing_mints:
                new_mints.append(c)

        creators_data[creator] = {
            "address": creator,
            "first_seen": (existing or {}).get("first_seen", now),
            "last_polled": now,
            "source_mint": (existing or {}).get("source_mint", source_mint),
            "stats": analyze_creator(coins),
            "coins": [_slim_coin(c, existing_ath.get(c.get("mint"), 0)) for c in coins],
        }

        for nm in new_mints:
            entry = {
                "time": datetime.now().isoformat(timespec="seconds"),
                "creator": creator,
                "mint": nm.get("mint"),
                "name": nm.get("name"),
                "symbol": nm.get("symbol"),
                "usd_market_cap": nm.get("usd_market_cap"),
            }
            new_launches_log.append(entry)
            mint_to_creator[nm["mint"]] = creator

    save_creators()
    if new_mints:
        for nm in new_mints:
            print(f"  NEW LAUNCH by tracked creator {creator[:8]}: "
                  f"{nm.get('symbol') or '?'} ({(nm.get('mint') or '')[:8]})")


def creator_lookup_worker(mint: str) -> None:
    """
    Resolve a mint to its creator using Helius on-chain data.
    pump.fun is used for stats only and is optional (gracefully skipped if blocked).
    Works for all token types, not just pump.fun.
    """
    with creators_lock:
        if mint in mint_to_creator:
            return
        if mint in creator_lookup_inflight:
            return
        creator_lookup_inflight.add(mint)
    try:
        creator = get_creator_from_chain(mint)
        if not creator:
            return
        with creators_lock:
            mint_to_creator[mint] = creator
        update_creator(creator, source_mint=mint)
    finally:
        with creators_lock:
            creator_lookup_inflight.discard(mint)


PRICE_REFRESH_INTERVAL_S = 20  # how often to refresh creator coin MCs from DexScreener


def creator_price_refresh_loop() -> None:
    """
    Lightweight loop: every PRICE_REFRESH_INTERVAL_S, refresh usd_market_cap and
    running-max ath_usd for every known creator coin via DexScreener batch.
    No Helius, no graduation re-check — just keeps the dashboard MCs near-live.
    """
    while True:
        time.sleep(PRICE_REFRESH_INTERVAL_S)
        with creators_lock:
            all_mints: list = []
            mint_to_creators: dict = {}
            for addr, c in creators_data.items():
                for coin in c.get("coins") or []:
                    m = coin.get("mint")
                    if m:
                        all_mints.append(m)
                        mint_to_creators.setdefault(m, []).append(addr)
        if not all_mints:
            continue
        # DexScreener accepts up to 30 addresses per call
        new_mc: dict = {}
        for i in range(0, len(all_mints), 30):
            batch = all_mints[i:i + 30]
            try:
                r = session.get(
                    f"https://api.dexscreener.com/latest/dex/tokens/{','.join(batch)}",
                    timeout=10,
                )
                if r.status_code != 200:
                    continue
                for pair in r.json().get("pairs") or []:
                    m = (pair.get("baseToken") or {}).get("address")
                    if not m:
                        continue
                    fdv = float(pair.get("fdv") or 0)
                    liq = float((pair.get("liquidity") or {}).get("usd") or 0)
                    mc = fdv or liq
                    if mc > new_mc.get(m, 0):
                        new_mc[m] = mc
            except (requests.RequestException, ValueError):
                continue
        if not new_mc:
            continue
        with creators_lock:
            for m, mc in new_mc.items():
                for addr in mint_to_creators.get(m, []):
                    creator = creators_data.get(addr)
                    if not creator:
                        continue
                    for coin in creator.get("coins") or []:
                        if coin.get("mint") == m:
                            coin["usd_market_cap"] = mc
                            coin["ath_usd"] = max(coin.get("ath_usd") or 0, mc)


def creator_monitor_loop() -> None:
    """
    Background: every CREATOR_POLL_INTERVAL_S, re-poll every known creator
    (staggered) and emit new launches. Also retries unresolved pump.fun mints.
    """
    while True:
        time.sleep(CREATOR_POLL_INTERVAL_S)
        with creators_lock:
            to_poll = list(creators_data.keys())
        for creator in to_poll:
            try:
                update_creator(creator)
            except Exception as e:
                print(f"  creator monitor error {creator[:8]}: {type(e).__name__}: {e}")
            time.sleep(2)  # stagger to be polite to pump.fun

        # Retry any pump.fun mints from activity log that still have no creator
        with creators_lock:
            unresolved = [
                a["mint"] for a in wallet_activity_log
                if a.get("mint")
                and a["mint"].endswith("pump")
                and a["mint"] not in mint_to_creator
                and a["mint"] not in creator_lookup_inflight
            ]
        for mint in unresolved:
            threading.Thread(target=creator_lookup_worker, args=(mint,), daemon=True).start()
            time.sleep(1)


def save_creators() -> None:
    try:
        with creators_lock:
            payload = {
                "creators": creators_data,
                "mint_to_creator": mint_to_creator,
                "new_launches": list(new_launches_log),
            }
        with open(CREATORS_PATH, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, default=str)
    except OSError:
        pass


def load_creators() -> None:
    if not os.path.exists(CREATORS_PATH):
        return
    try:
        with open(CREATORS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        with creators_lock:
            creators_data.update(data.get("creators") or {})
            mint_to_creator.update(data.get("mint_to_creator") or {})
            for nl in data.get("new_launches") or []:
                new_launches_log.append(nl)
        print(f"  Loaded {len(creators_data)} tracked creators from {CREATORS_PATH}")
    except (OSError, ValueError) as e:
        print(f"  Could not load {CREATORS_PATH}: {e}")


# ============================ DASHBOARD ============================

def _creator_brief(mint: str) -> Optional[dict]:
    """Cheap inline creator summary by mint (reads under creators_lock)."""
    with creators_lock:
        creator = mint_to_creator.get(mint)
        if not creator:
            return None
        c = creators_data.get(creator)
        if not c:
            return {"address": creator}
        return {
            "address": creator,
            "stats": c.get("stats"),
            "last_polled": c.get("last_polled"),
        }


def build_state_snapshot() -> dict:
    now = time.time()
    with state_lock:
        positions_snap = [
            {
                "mint": mint,
                "symbol": p["symbol"],
                "entry_price": p["entry_price"],
                "last_price": p.get("last_price"),
                "last_check_time": p.get("last_check_time"),
                "sol_spent": p["sol_spent"],
                "remaining_pct": p["remaining_pct"],
                "tp_hit": p["tp_hit"],
                "entry_time": p["entry_time"],
                "age_seconds": now - p["entry_time"],
                "triggers": p["triggers"],
                "creator": _creator_brief(mint),
            }
            for mint, p in positions.items()
        ]
        trades_snap = [
            {**t, "creator": _creator_brief(t.get("mint"))} if t.get("mint") else t
            for t in trade_log
        ]
        wallet_activity_snap = [
            {**a, "creator": _creator_brief(a.get("mint"))} for a in wallet_activity_log
        ]
        pending_snap = []
        for mint, raw_entries in list(recent_buys.items()):
            fresh = [(w, t) for w, t in raw_entries if now - t <= CONFLUENCE_WINDOW_S]
            if not fresh:
                continue
            pending_snap.append({
                "mint": mint,
                "wallets": list({w for w, _ in fresh}),
                "count": len({w for w, _ in fresh}),
                "age_seconds": now - min(t for _, t in fresh),
                "creator": _creator_brief(mint),
            })

    with creators_lock:
        creators_summary = []
        for addr, c in creators_data.items():
            stats = c.get("stats") or {}
            coins = c.get("coins") or []
            last_launch_ts = max((co.get("created_timestamp") or 0) for co in coins) if coins else 0
            creators_summary.append({
                "address": addr,
                "first_seen": c.get("first_seen"),
                "last_polled": c.get("last_polled"),
                "source_mint": c.get("source_mint"),
                "stats": stats,
                "score": compute_creator_score(coins),
                "last_launch_timestamp": last_launch_ts,
                "total_coins": len(coins),
            })
        leaderboard_scores = {
            addr: compute_creator_score(c.get("coins") or [])
            for addr, c in creators_data.items()
        }
        ranked_addrs = sorted(
            (addr for addr, sc in leaderboard_scores.items() if sc.get("score", 0) > 0),
            key=lambda a: leaderboard_scores[a]["score"],
            reverse=True,
        )
        creator_rank = {addr: i + 1 for i, addr in enumerate(ranked_addrs)}
        new_launches_snap = []
        for nl in new_launches_log:
            addr = nl.get("creator")
            sc = leaderboard_scores.get(addr)
            if not sc or sc.get("score", 0) <= 0:
                continue
            new_launches_snap.append({
                **nl,
                "creator_score": sc,
                "creator_rank": creator_rank.get(addr),
            })

    return {
        "demo_balance_sol": demo_balance_sol,
        "start_balance_sol": DEMO_BALANCE_START_SOL,
        "wallets": list(WALLETS.keys()),
        "config": {
            "wallets_count": len(WALLETS),
            "confluence_threshold": CONFLUENCE_THRESHOLD,
            "confluence_window_s": CONFLUENCE_WINDOW_S,
            "position_size_sol": POSITION_SIZE_SOL,
            "max_open_positions": MAX_OPEN_POSITIONS,
            "buy_slippage_pct": BUY_SLIPPAGE_PCT,
            "sell_slippage_pct": SELL_SLIPPAGE_PCT,
            "sim_latency_s": SIM_LATENCY_S,
            "stop_loss_drawdown_pct": (1 - STOP_LOSS_MULT) * 100,
            "stop_loss_enabled": STOP_LOSS_MULT > 0,
            "tp_levels": [{"mult": m, "sell_pct": p} for m, p in TP_LEVELS],
            "min_liq_usd": MIN_LIQ_FOR_BUY_USD,
            "max_hold_hours": MAX_HOLD_S / 3600,
            "creator_poll_interval_s": CREATOR_POLL_INTERVAL_S,
        },
        "positions": positions_snap,
        "trades": trades_snap,
        "wallet_activity": wallet_activity_snap,
        "pending_confluence": pending_snap,
        "creators_summary": creators_summary,
        "new_launches": new_launches_snap,
        "skipped_trades": list(skipped_trades_log),
    }


def build_creator_detail(addr: str) -> Optional[dict]:
    with creators_lock:
        c = creators_data.get(addr)
        if not c:
            return None
        return {
            "address": addr,
            "first_seen": c.get("first_seen"),
            "last_polled": c.get("last_polled"),
            "source_mint": c.get("source_mint"),
            "stats": c.get("stats"),
            "coins": c.get("coins") or [],
        }


class DashboardHandler(BaseHTTPRequestHandler):
    def log_message(self, *_args, **_kwargs):
        pass  # silence access logs

    def _send_bytes(self, status: int, content_type: str, data: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        try:
            if self.path in ("/", "/index.html"):
                full = os.path.join(os.path.dirname(os.path.abspath(__file__)), DASHBOARD_FILE)
                try:
                    with open(full, "rb") as f:
                        self._send_bytes(200, "text/html; charset=utf-8", f.read())
                except FileNotFoundError:
                    self._send_bytes(
                        404,
                        "text/plain; charset=utf-8",
                        f"{DASHBOARD_FILE} not found next to copyTrading.py".encode(),
                    )
            elif self.path == "/api/state":
                payload = json.dumps(build_state_snapshot(), default=str).encode()
                self._send_bytes(200, "application/json", payload)
            elif self.path.startswith("/api/creator/"):
                addr = self.path[len("/api/creator/"):].split("?", 1)[0]
                detail = build_creator_detail(addr)
                if detail is None:
                    self._send_bytes(404, "application/json", b'{"error":"unknown creator"}')
                else:
                    self._send_bytes(
                        200,
                        "application/json",
                        json.dumps(detail, default=str).encode(),
                    )
            else:
                self._send_bytes(404, "text/plain; charset=utf-8", b"not found")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self) -> None:
        try:
            if self.path.startswith("/api/positions/") and self.path.endswith("/close"):
                # /api/positions/<mint>/close
                mint = self.path[len("/api/positions/"):-len("/close")]
                result = manual_close(mint)
                status = 200 if result.get("ok") else 400
                self._send_bytes(status, "application/json", json.dumps(result, default=str).encode())
            else:
                self._send_bytes(404, "text/plain; charset=utf-8", b"not found")
        except (BrokenPipeError, ConnectionResetError):
            pass


def start_dashboard_server(port: int = DASHBOARD_PORT) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("0.0.0.0", port), DashboardHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    print(f"Dashboard:              http://0.0.0.0:{port}")
    return server


# ============================ MAIN ============================

def main() -> None:
    print("=" * 50)
    print(" CONFLUENCE PAPER TRADER")
    print("=" * 50)
    print(f"Wallets watched:        {len(WALLETS)}")
    print(f"Confluence threshold:   {CONFLUENCE_THRESHOLD} wallets / {CONFLUENCE_WINDOW_S}s")
    print(f"Position size:          {POSITION_SIZE_SOL} SOL")
    print(f"Max open positions:    {MAX_OPEN_POSITIONS}")
    print(f"Slippage:               {BUY_SLIPPAGE_PCT*100:.0f}% buy, {SELL_SLIPPAGE_PCT*100:.0f}% sell")
    print(f"Sim latency:            {SIM_LATENCY_S}s")
    print(f"Stop loss:              {(1-STOP_LOSS_MULT)*100:.0f}% drawdown")
    print(f"Min liquidity at entry: ${MIN_LIQ_FOR_BUY_USD:,}")
    print(f"Demo balance:           {DEMO_BALANCE_START_SOL} SOL")
    print(f"Creator re-poll:        every {CREATOR_POLL_INTERVAL_S}s")
    load_creators()
    load_log()
    start_dashboard_server()
    threading.Thread(target=creator_monitor_loop, daemon=True).start()
    threading.Thread(target=creator_price_refresh_loop, daemon=True).start()
    print()

    prime_signature_history()

    last_check = 0.0
    try:
        with ThreadPoolExecutor(max_workers=80) as exe:
            while True:
                futures = [exe.submit(process_wallet, name, addr)
                           for name, addr in WALLETS.items()]
                for f in futures:
                    try:
                        f.result(timeout=20)
                    except Exception as e:
                        print(f"  wallet poll error: {type(e).__name__}: {e or '(no message)'}")

                now = time.time()
                if now - last_check >= POSITION_CHECK_INTERVAL_S:
                    check_positions()
                    last_check = now

                time.sleep(SIG_POLL_INTERVAL_S)
    except KeyboardInterrupt:
        pass
    finally:
        print_summary()
        save_log()


if __name__ == "__main__":
    main()
