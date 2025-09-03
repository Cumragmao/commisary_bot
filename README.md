## Workplan

### ✅ Done
- Single “shop panel” per user (edits in-place; no message spam).
- Cart lives in the panel with add/remove/quantity controls.
- Orders channel: single message per order (no threads), created only when “Order Items” is clicked.
- Basic fulfill/cancel buttons.
- Fulfill/Cancel log to Sheets and adjust stock.
- SQLite-backed storefront with `/shopkeeper_sync_prices`.
- Soft weekly caps enforced from local DB.

### 🚧 In Progress
- Keep active orders entirely in SQLite; append lines when users return later.

### 🔜 Next
- `/shopkeeper set_price`, optional `/shopkeeper push_prices`.
- Error retries + `/shopkeeper retry_fulfill`.
- Observability: log channel for errors/sync results.
