# Commisary Bot

Discord bot for an in-server shop with carts and orders, backed by SQLite and synced with Google Sheets for pricing and logging.

## Quick Start
- Create `.env` from `.env.example` and fill values.
- Put your Google service account JSON at `credentials.json`.
- Share your Google Sheet with that service account email.
- Install deps: `pip install -r requirements.txt`
- Run the bot: `python bot.py`
- Open `/shop_admin` (requires an admin role or Manage Server) to choose the shop window channel, orders channel, and which roles count as shopkeepers or admins.

## Environment Variables (`.env`)
- `DISCORD_TOKEN`: Bot token from Discord Developer Portal.
- `GOOGLE_SHEET_NAME`: Sheet to open (default `Stonewall_Commisary`).
- `INVENTORY_SHEET`: Optional worksheet for stock updates (default `Inventory`); leave blank to reuse the storefront tab.
- `GOOGLE_CREDENTIALS_FILE`: Path to service account JSON (default `credentials.json`).
- `DB_PATH`: SQLite database path (default `data/commisary.db`).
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

## Admin Controls
- `/shop_admin` opens an admin panel with two sections:
  - **Setup** lets you pick the shop window channel (pinned home message), the orders/tickets channel, and assign shopkeeper/admin roles.
  - **Configure Database** manages weekly reset scheduling, manual resets, syncing storefront items from Sheets, and factory reset (with confirmation).

## Shop Experience
- The bot maintains a pinned "Open Shop" message in the configured channel.
- Players click the button to open their personal shop panel, build carts, and submit orders.
- Shopkeepers fulfill or cancel tickets directly from the orders channel using the built-in buttons.
