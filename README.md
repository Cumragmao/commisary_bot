## Workplan

### ✅ Done
- Google Sheets integration via `gspread` (service account).
- New workbook schema: **Inventory**, **Storefront**, **Requests_Active**, **Requests_Log**, **RecipeData**, **Materials**, **Config**.
- Storefront UI: `/shop` with dropdown built from **Storefront** (cached, fast).
- Quantity modal + weekly-cap + stock validation (7-day window).
- Per-user cart, formatted prices, cart summary.
- Checkout: creates message + thread in `ORDERS_CHANNEL_ID`.
- Writes each cart line to **Requests_Active** with `Ticket ID` = thread id.
- Shopkeeper actions in ticket: **Fulfill** (moves to Log + decrements stock), **Cancel** (moves to Log).

### 🔜 Next
- Persistent TicketActions view across restarts.
- Cart editing (remove line / change qty) before checkout.
- Category filter + pagination if >25 items.
- Auto-price from RecipeData + Materials (cost calc + markup).
- Staff notifications (ping Shopkeeper role on new tickets).
- Admin commands: set weekly max, toggle for sale, edit note, set price.
- Observability: error logging to a staff channel.
