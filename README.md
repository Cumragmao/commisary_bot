# Commisary Bot

Discord bot for an in-server shop with carts and orders, backed by SQLite and synced with Google Sheets for pricing and logging.

## Quick Start
- Create `.env` from `.env.example` and fill values.
- Put your Google service account JSON at `credentials.json`.
- Share your Google Sheet with that service account email.
- Install deps: `pip install -r requirements.txt`
- Run the bot: `python bot.py`
- As a Shopkeeper, run `/shopkeeper_setup_shop` to pick the permanent shop channel (pins the static shop window).
- As a Shopkeeper, run `/shopkeeper_set_orders_channel` to pick the channel where order tickets post.

## Environment Variables (`.env`)
- `DISCORD_TOKEN`: Bot token from Discord Developer Portal.
- `GUILD_ID`: Optional. If set, syncs slash commands to this guild instantly.
- `ORDERS_CHANNEL_ID`: Optional fallback orders channel (use `/shopkeeper_set_orders_channel` instead).
- `SHOPKEEPER_ROLE_ID`: Role ID allowed to fulfill/cancel orders and sync prices.
- `GOOGLE_SHEET_NAME`: Sheet to open (default `Stonewall_Commisary`).
- `GOOGLE_CREDENTIALS_FILE`: Path to service account JSON (default `credentials.json`).
- `DB_PATH`: SQLite database path (default `data/commisary.db`).
- `DEBUG_MODE`: If `true`, enables debug-only commands like `/shop_factoryreset`.
- `COPPER_PER_GOLD`: Optional override for price formatting (default `10000`).

## Google Sheets Setup
1. Create a Google Cloud project and a Service Account with the Sheets API enabled.
2. Download the service account JSON and save it as `credentials.json` (ignored by Git).
3. Share your target Sheet with the service account email.
4. Tabs expected:
   - `Storefront` (read prices/weeklies/categories)
   - `Inventory` (optional stock updates on fulfill)
   - `Requests_Log` (append fulfilled lines)
   - `Config` (Key/Value, e.g., `CopperPerGold`)

## Commands
- Static shop window: a pinned message in your chosen shop channel. Click "Open Shop" to get your personal, ephemeral shop panel.
 - `/shopkeeper_setup_shop`: Selects the permanent shop channel and pins the static shop window there.
  - `/shopkeeper_set_orders_channel`: Selects the channel where order tickets are posted.
  - `/shopkeeper_sync_prices`: Pulls storefront data from Sheets into SQLite (names/prices/weeklies; no stock).
  - `/shopkeeper_reset_week`: Clears local weekly totals and sets `Config.LastResetDate` in Sheets.
  - `/shop_factoryreset` (debug + shopkeeper only): Wipes local SQLite tables (items, carts, orders, characters).

Planned admin helpers (pending):
- `/shopkeeper set_price`, optional `/shopkeeper push_prices`.
- Retry workflow: `/shopkeeper retry_fulfill`.
- Observability: log channel with error/sync results.

## Data & Behavior
- **SQLite**: `data/commisary.db` stores items, carts, and orders.
- **WAL mode**: journal files are ignored by Git.
- **Weekly caps**: enforced using the local DB; counts = fulfilled since last reset + cart + open orders. Reset via `/shopkeeper_reset_week`.
- **Orders**: one Discord message per order with Fulfill/Cancel buttons; fulfilled lines log to Sheets and may decrement stock; cancelled orders are not logged to Sheets.
 - **Character required**: adding to cart and ordering require an active character. Use Manage Characters to add/select.
- **Static Shop Window**: A pinned message in the configured shop channel with a persistent "Open Shop" button. Each user gets an isolated ephemeral UI; multiple users can interact simultaneously. The message persists across restarts (persistent views) and is recreated/pinned automatically if missing.
- **Receipt Threads**: Receipt threads are created in the chosen shop channel so users can find their order receipts in one place.

## Security
- Secrets are ignored by Git: `credentials.json` and `.env`.
- If secrets were previously committed, rotate them (new service account key, new Discord token).

## Workplan
### Done
- Merge cleanup, secrets ignore, `.env.example`.
- Shop subviews (Manage Cart/Characters); removed inline cart buttons.
- Ticket embed updates and button removal on Fulfill/Cancel.
- Characters: add/select/rename/delete; active shown + added to ticket.
- SQLite-backed items/carts/orders; weekly caps enforced.

### In Progress
- UI text cleanup (remove mojibake; emoji+text labels).
- Row layout hardening (fixed rows, consistent controls).

### Next
- Add character to Sheets logs.
- Pagination for long carts/character lists.
- Observability channel + error reporting.
- `/shopkeeper set_price` and `push_prices`.


