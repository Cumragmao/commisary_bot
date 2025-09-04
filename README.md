# Commisary Bot

Discord bot for an in-server shop with carts and orders, backed by SQLite and synced with Google Sheets for pricing and logging.

## Quick Start
- Create `.env` from `.env.example` and fill values.
- Put your Google service account JSON at `credentials.json`.
- Share your Google Sheet with that service account email.
- Install deps: `pip install -r requirements.txt`
- Run the bot: `python bot.py`

## Environment Variables (`.env`)
- `DISCORD_TOKEN`: Bot token from Discord Developer Portal.
- `GUILD_ID`: Optional. If set, syncs slash commands to this guild instantly.
- `ORDERS_CHANNEL_ID`: Channel ID where order tickets are posted.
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
   - `Requests_Active` (legacy)
   - `Requests_Log` (append fulfilled/cancelled lines)
   - `Config` (Key/Value, e.g., `CopperPerGold`)

## Commands
- `/shop`: Opens a personal, ephemeral shop panel with selectable items, inline cart, and order button.
- `/shopkeeper_sync_prices`: Pulls storefront data from Sheets into SQLite (names/prices/weeklies; no stock).
 - `/shop_factoryreset` (debug + shopkeeper only): Wipes local SQLite tables (items, carts, orders, characters).

Planned admin helpers (pending):
- `/shopkeeper set_price`, optional `/shopkeeper push_prices`.
- Retry workflow: `/shopkeeper retry_fulfill`.
- Observability: log channel with error/sync results.

## Data & Behavior
- **SQLite**: `data/commisary.db` stores items, carts, and orders.
- **WAL mode**: journal files are ignored by Git.
- **Weekly caps**: enforced using the local DB; pending = cart + open orders.
- **Orders**: one Discord message per order with Fulfill/Cancel buttons; actions log to Sheets and optionally decrement stock.
 - **Character required**: adding to cart and ordering require an active character. Use Manage Characters to add/select.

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
