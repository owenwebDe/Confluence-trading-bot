# Smart Wallet Finder

One-shot tool that finds candidate wallets to add to the copy-trading watch list.

## How it works

1. Reads `../creators.json` from the main bot
2. Picks the highest-scoring leaderboard creators
3. For each, walks back through the earliest pump.fun swap transactions on each of their best tokens
4. Aggregates the early buyers — wallets that show up in MULTIPLE early-buy lists are smart money
5. Scores each wallet: `log2(early_hits + 1) × log10(avg_ATH_of_hits)`
6. Writes the top 100 to `candidates.csv`

## Usage

```powershell
$env:HELIUS_KEY = "9f064f77-6ae0-48af-b0af-c08e30ea02ee"
cd C:\Users\Administrator\Documents\copy-trading\smart_wallet_finder
python find_wallets.py
```

Then open `candidates.csv` in Excel and review. Each row has Solscan + GMGN links so you can check the wallet's history before adding it.

## Tunables (top of `find_wallets.py`)

| Knob | Default | What it does |
|---|---|---|
| `MIN_LEADERBOARD_SCORE` | 10.0 | Only mine creators above this score |
| `MAX_CREATORS` | 25 | Top N creators to process |
| `MAX_TOKENS_PER_CREATOR` | 5 | Best N tokens per creator |
| `MIN_TOKEN_ATH` | 30,000 | Skip tokens that never hit this ATH |
| `EARLY_BUYERS_PER_TOKEN` | 30 | First N buyers to capture per token |
| `MAX_PAGES_PER_TOKEN` | 8 | Pagination cap (8×100 = 800 swaps) |
| `MIN_HITS_TO_RANK` | 2 | Wallet needs ≥N early-hits to appear |

## Cost / runtime

~25 creators × 5 tokens × 8 pages = up to 1,000 Helius Enhanced API calls. Takes 5-10 minutes. Helius free tier handles this fine.

## Adding wallets to the bot

After review, add chosen wallets to `WALLETS` dict in `../copyTrading.py`:

```python
WALLETS = {
    ...existing...
    "NewWallet1": "abc123...",
}
```

Then restart the bot.
