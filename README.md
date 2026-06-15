# PolyLiquidBot

A production-ready **Polymarket liquidity analysis, paper-trading, manual-mainnet
execution, and content bot**.

PolyLiquidBot scans real Polymarket markets, ranks liquidity / reward
opportunities, simulates trades safely in **paper mode**, allows only
**tiny, manually-approved mainnet orders**, and generates honest X / Typefully
content drafts from real market opportunities.

> ⚠️ **Safety posture.** The default and only safe mode is `paper`. Mainnet
> execution is **manual approval only** — one armed approval id, one tiny
> post-only GTC order, then the bot disarms itself. There is **no full-auto
> mainnet trading**, and the scanner can never place a real order.

---

## Features

- **Market scanner** — fetches active markets from the Gamma API, pulls CLOB
  orderbooks, computes spread / midpoint / depth / estimated fill / reward,
  and rejects bad data (missing token, zero liquidity, invalid price,
  suspicious reward, risky title keywords).
- **Scoring (1–10)** — combines spread tightness, reward/day sanity, liquidity
  depth, market quality, and topic risk. Anything below 7 is rejected for
  execution.
- **Allocation** — paper size ladder by score (capped by `MAX_TOTAL_CAPITAL_USDC`
  and `MAX_ORDER_USDC`); mainnet always capped to `MAX_ORDER_USDC` (default $5).
- **Paper trading** — `/trade`, `/orders`, `/pnl`, `/portfolio`, persisted in
  SQLite.
- **Manual mainnet flow** — `/mainnet_preflight` → `/mainnet_preview` (creates
  approval row, no order) → `/arm <id>` → `/approve <id>` (one post-only GTC
  order) → auto-disarm.
- **Content bot** — `/x_preview` generates 3–5 honest X drafts; `/x_queue`
  sends to Typefully **as drafts by default** (never auto-publishes).
- **FastAPI** — read-only `/health`, `/status`, `/latest-opportunities`,
  `/approvals`.
- **SQLite persistence** — `paper_orders`, `paper_pnl`, `mainnet_approvals`,
  `content_drafts`, `scan_snapshots`.
- **Safe logging** — private keys and wallets are masked / redacted everywhere.

---

## Tech stack

Python 3.11 · python-telegram-bot · httpx · pydantic / pydantic-settings ·
python-dotenv · SQLAlchemy · APScheduler · py-clob-client · pandas · numpy ·
rich · uvicorn · FastAPI · tenacity.

---

## Project structure

```
PolyLiquidBot/
  docker-compose.yml
  Dockerfile
  requirements.txt
  .env.example
  README.md
  data/                       # SQLite DBs live here (git-kept)
  polymarket_lp_bot/
    __init__.py
    main.py                   # entry point: logging + DB + API + scheduler + Telegram
    config.py                 # typed settings, masking helpers
    models.py                 # shared dataclasses
    logging_utils.py          # secret-redacting log filter
    scanner.py                # orchestrates gamma+clob+rewards+scoring
    storage/
      db.py                   # SQLAlchemy engines (paper + approvals)
      schema.py               # DDL
    polymarket/
      gamma.py                # Gamma markets client
      clob.py                 # public CLOB client (book/price/midpoint)
      rewards.py              # liquidity rewards + sanity checks
      orderbook.py            # spread/depth/fill math
    strategy/
      scorer.py               # 1–10 opportunity scoring
      allocator.py            # paper + mainnet sizing
      risk.py                 # topic/keyword + reward sanity gates
      paper_engine.py         # paper orders + PnL
    execution/
      mainnet_executor.py     # py_clob_client order placement (post-only GTC)
      approvals.py            # approval ledger + arm/disarm state machine
    monitoring/
      telegram.py             # Application builder + polling
      commands.py             # all /command handlers
    content/
      x_writer.py             # draft generation + persistence
      typefully.py            # Typefully (draft-only by default)
      templates.py            # post templates + risk note
    api/
      server.py               # FastAPI health/status/opportunities/approvals
```

---

## Setup (Ubuntu VPS)

```bash
cd ~/PolyLiquidBot
python3.11 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

cp .env.example .env
nano .env              # fill in TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, wallet…
```

Compile-check every module:

```bash
python -m py_compile polymarket_lp_bot/main.py
```

### Run with Docker Compose

```bash
docker compose build --no-cache
docker compose up -d --force-recreate
docker logs --tail=150 polyliquidbot
```

Inspect:

```bash
docker compose ps
docker logs --tail=150 polyliquidbot
```

The FastAPI health endpoints are exposed on `http://<host>:8080`
(`/health`, `/status`, `/latest-opportunities`, `/approvals`).

---

## `.env` explanation

| Variable | Purpose |
|---|---|
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | Bot token + the single chat allowed to control the bot. |
| `POLYMARKET_PRIVATE_KEY` | EOA key that signs orders. **Never logged / sent / stored in plaintext.** |
| `POLYMARKET_FUNDER` | Your **Polymarket proxy / deposit wallet** (often ≠ signer). Must be a valid `0x` address. |
| `POLYMARKET_SIGNATURE_TYPE` | `2` = normal Polymarket proxy/deposit flow. |
| `CLOB_BASE_URL` / `GAMMA_BASE_URL` / `DATA_API_BASE_URL` | Public Polymarket endpoints. |
| `CHAIN_ID` | `137` (Polygon). |
| `TRADING_MODE` | `paper` (default) or `live`. Live only relaxes paper guards; **mainnet still needs manual approval.** |
| `LIVE_TRADING_ENABLED` / `MAINNET_ENABLED` | Informational safety flags (forced `false` at startup). |
| `MAINNET_EXECUTION_ARMED` / `MAINNET_APPROVE_ID` / `MAINNET_APPROVE_LIVE_ORDER` | Runtime arm state mirrors — managed by `/arm` & `/disarm`, **reset to safe on boot.** |
| `MAINNET_MANUAL_APPROVAL_ONLY` | Must stay `true`. |
| `MAX_TOTAL_CAPITAL_USDC` / `MAX_ORDER_USDC` / `MIN_ORDER_USDC` | Hard capital caps. |
| `PAPER_DB_PATH` / `APPROVAL_DB_PATH` | SQLite files (kept separate so paper wipes can't touch approvals). |
| `MAINNET_BLOCK_SUSPICIOUS_REWARD` | Reject fake/impossible reward values. |
| `MAINNET_MAX_EXPECTED_DAILY_PCT` | Max credible daily yield % (e.g. `15`). |
| `MAINNET_MAX_EXPECTED_REWARD_USDC` / `MAINNET_MIN_EXPECTED_REWARD_USDC` | Reward band (e.g. `0.03`–`0.75`). |
| `MAINNET_BLOCK_TOPIC_RISK` / `MAINNET_BLOCK_TITLE_KEYWORDS` | Refuse risky markets (politics / religion / war / death / …). |
| `CONTENT_MODE` / `TYPEFULLY_MODE` | `draft` (default) or `publish`. Publishing still needs an explicit command. |
| `TYPEFULLY_API_KEY` | Optional Typefully API key. |

---

## Telegram command list

**Analysis**
- `/status` — safe-mode + arm status (no secrets)
- `/scan` — scan Polymarket and rank opportunities
- `/trade` — place one paper order on the best opportunity
- `/orders` — list open paper orders
- `/pnl` — paper PnL summary
- `/portfolio` — paper exposure + remaining cap

**Mainnet (manual, single-id approval)**
- `/mainnet_preflight` — check config / wallet / SDK safely
- `/mainnet_preview` — create an approval row (**no order**)
- `/arm <id>` — arm the executor for **one** approval id only
- `/approve <id>` — place one tiny post-only GTC order (disarms after)
- `/disarm` — disarm immediately

**Content**
- `/x_preview` — generate 3–5 X draft posts
- `/x_queue` — queue drafts to Typefully (draft by default)
- `/x_settings` — show content settings

**Control**
- `/help` — command help
- `/pause` / `/resume` — pause / resume background scans (never disarms mainnet)

---

## Mainnet safety explanation

The bot can **never** auto-trade mainnet. The flow is deliberately multi-step
and single-use:

1. **`/mainnet_preview`** finds the best *safe* market (risky topics and
   suspicious rewards are excluded) and creates an approval row with status
   `quality_preview_ready` and result `no_order_placed`. It returns an
   **approval ID**. No order is placed.
2. **`/arm <id>`** arms the executor for **that exact approval id only**. There
   is no "arm globally" — arming one id never enables live trading broadly.
3. **`/approve <id>`** is the only path to a real order. Before any SDK call it
   verifies: armed-for-this-id, approval not already used, spend within cap,
   not a risky market. It then posts **exactly one post-only GTC order**.
4. **Disarm is unconditional.** A `finally` block calls `disarm()` after every
   attempt — success or failure. On startup the bot also force-disarms and
   resets the dangerous env mirrors, so a stale container can't auto-arm.

The scanner, scheduler, and API have **no** code path that places orders.

### Polymarket deposit wallet note

Polymarket uses a **proxy / deposit wallet** model:

- `POLYMARKET_PRIVATE_KEY` is the EOA that *signs*.
- `POLYMARKET_FUNDER` is the **proxy/deposit wallet** that actually holds USDC
  and is the maker on the CLOB. It is frequently **different** from the signer.
- Use `POLYMARKET_SIGNATURE_TYPE=2` for the normal Polymarket proxy/deposit flow.

If your order is rejected with **“maker address not allowed”**, it almost
always means your signer is not recognized as the deposit wallet. Complete the
Polymarket deposit-wallet onboarding, set `POLYMARKET_FUNDER` to your proxy
wallet, and keep `SIGNATURE_TYPE=2`. The bot surfaces this hint automatically
on failure and stores the exact error in the `mainnet_approvals` table.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| **`Invalid order inputs`** | Price not in `(0,1)`, zero size, or size below the market minimum. Re-run `/mainnet_preview`; the allocator recomputes size from `MAX_ORDER_USDC`. |
| **`maker address not allowed, please use the deposit wallet flow`** | Your signer isn't your Polymarket deposit wallet. Finish the deposit-wallet flow, set `POLYMARKET_FUNDER` to your proxy wallet, use `SIGNATURE_TYPE=2`. |
| **Wrong signature type / signing errors** | Confirm `POLYMARKET_SIGNATURE_TYPE` is `2` (proxy/deposit) for normal accounts, `1` for pure proxy, `0` for raw EOA. Most users want `2`. |
| **Funder vs signer mismatch** | `POLYMARKET_FUNDER` (proxy/deposit wallet) ≠ `POLYMARKET_PRIVATE_KEY` (signer). That is expected. Both must be set; the funder must be a valid `0x` 42-char address. `/mainnet_preflight` checks this and shows masked values. |
| **Order size below minimum** | Increase `MAX_ORDER_USDC` or pick a cheaper token so `MAX_ORDER_USDC / price` clears the CLOB minimum share size. |
| **Docker stale env / old container behaviour** | `docker compose build --no-cache && docker compose up -d --force-recreate`. Remember `.env` is read at container start — edit it *then* recreate. |
| **Bot ignores commands from a chat** | `TELEGRAM_CHAT_ID` is set and your chat differs. Set it to your real chat id or leave empty (not recommended in prod). |
| **No opportunities found** | Real market conditions may yield no score-≥-7 setups. Lower `scan_top_n`/scoring thresholds only if you understand the risk; do **not** lower reward sanity caps to manufacture opportunities. |

---

## Acceptance checklist

- [x] `python -m py_compile` passes for all modules
- [x] Docker Compose builds and starts
- [x] `/help` works
- [x] `/status` works
- [x] `/mainnet_preflight` shows config safely (masked)
- [x] `/mainnet_preview` creates an approval row
- [x] `/approve <id>` refuses when disarmed
- [x] Mainnet order only runs when armed for the exact id
- [x] Bot disarms after every attempt
- [x] `/x_preview` generates content drafts
- [x] No fake data (real Gamma/CLOB/Data-API only)
- [x] No private keys exposed (masked + secret log filter)
- [x] No automatic mainnet trading

---

## Disclaimer

This software is for education and personal liquidity research on Polymarket.
Prediction-market trading and liquidity provision carry real risk of loss.
Nothing the bot outputs is financial advice. Always verify orders and reward
data manually before approving any mainnet trade.
