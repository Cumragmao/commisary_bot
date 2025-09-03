## Workplan

### ✅ Done
- Single “shop panel” per user (edits in-place; no message spam).
- Cart lives in the panel with add/remove/quantity controls.
- Orders channel: single message per order (no threads), created only when “Order Items” is clicked.
- Basic fulfill/cancel buttons.

### 🚧 In Progress
- Switch panel data to **SQLite** (fast local store).
- Add `/shopkeeper sync_prices` to pull price list from Sheets (no stock).
- Keep active orders entirely in SQLite; append lines when users return later.

### 🔜 Next
- Fulfill: one-shot Google call → write to `Requests_Log` (+ decrement stock), then close local order.
- Cancel: write cancelled row (or local-only if we decide).
- Soft weekly caps from local DB; hard caps validated at fulfill.
- `/shopkeeper set_price`, optional `/shopkeeper push_prices`.
- Error retries + `/shopkeeper retry_fulfill`.
- Observability: log channel for errors/sync results.
