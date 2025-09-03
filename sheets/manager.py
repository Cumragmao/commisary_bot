import os
import re
import time
import gspread
import asyncio
from datetime import date, datetime, timedelta
from typing import List, Dict, Any
from gspread.utils import rowcol_to_a1

def _slugify(text: str) -> str:
    text = re.sub(r'[^a-zA-Z0-9]+', '-', text.strip().lower()).strip('-')
    return text or "item"

class SheetManager:
    def __init__(self, sheet_name: str, credentials_file: str = None):
        creds = credentials_file or os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
        self.gc = gspread.service_account(filename=creds)
        self.sh = self.gc.open(sheet_name)
        self.storefront_ws = self.sh.worksheet(os.getenv("STOREFRONT_SHEET","Storefront"))
        self.inventory_ws = self.sh.worksheet(os.getenv("INVENTORY_SHEET","Inventory"))
        self.req_active_ws = self.sh.worksheet(os.getenv("REQUESTS_ACTIVE_SHEET","Requests_Active"))
        self.req_log_ws = self.sh.worksheet(os.getenv("REQUESTS_LOG_SHEET","Requests_Log"))
        self.config_ws = self.sh.worksheet("Config")
        self.lock = asyncio.Lock()

        # Simple cache for speed
        self._storefront_cache: List[Dict[str,Any]] | None = None
        self._storefront_cached_at: float = 0.0
        self._storefront_ttl = int(os.getenv("STOREFRONT_CACHE_TTL", "60"))  # seconds

    # ---------- CONFIG / FORMAT ----------
    def _cfg_cpg(self) -> int:
        rows = self.config_ws.get_all_records()
        for r in rows:
            if str(r.get("Key")).strip() == "CopperPerGold":
                try:
                    return int(r.get("Value"))
                except Exception:
                    pass
        return 10000

    def format_cp(self, cp:int) -> str:
        cpg = self._cfg_cpg()
        g = cp // cpg
        s = (cp % cpg) // 100
        return f"{g}g {s}s"

    # ---------- READS ----------
    def get_storefront(self) -> List[Dict[str, Any]]:
        """Live read (no cache)."""
        rows = self.storefront_ws.get_all_records()
        items = []
        for r in rows:
            name = str(r.get("Name") or "").strip()
            if not name:
                continue
            try:
                price_cp = int(float(r.get("Price (cp)") or 0))
            except Exception:
                price_cp = 0
            try:
                stock = int(float(r.get("Stock") or 0))
            except Exception:
                stock = 0
            try:
                weekly_max = int(float(r.get("Weekly Max") or 0))
            except Exception:
                weekly_max = 0

            items.append({
                "item_id": str(r.get("Item ID") or "").strip(),
                "name": name,
                "price_cp": price_cp,
                "stock": stock,
                "weekly_max": weekly_max,
                "note": str(r.get("Note") or "").strip(),
                "category": str(r.get("Category") or "").strip(),
            })
        return items

    def get_storefront_cached(self) -> List[Dict[str, Any]]:
        """Cached read with TTL (default 60s)."""
        now = time.time()
        if self._storefront_cache is not None and (now - self._storefront_cached_at) < self._storefront_ttl:
            return self._storefront_cache
        data = self.get_storefront()
        self._storefront_cache = data
        self._storefront_cached_at = now
        return data

    def get_user_item_qty_last_7d(self, discord_id: str, item_id: str) -> int:
        now = datetime.utcnow().date()
        week_ago = now - timedelta(days=7)
        total = 0
        for ws in (self.req_active_ws, self.req_log_ws):
            for r in ws.get_all_records():
                try:
                    d = datetime.fromisoformat(str(r.get("Date"))).date()
                except Exception:
                    continue
                if d >= week_ago and str(r.get("Discord ID")) == str(discord_id) and str(r.get("Item ID")) == str(item_id):
                    try:
                        total += int(r.get("Quantity", 0))
                    except Exception:
                        pass
        return total

    # ---------- INVENTORY WRITES ----------
    async def add_inventory_item(self, name: str, category: str, price_cp: int, weekly_max: int, stock: int, note: str, for_sale: bool, recipe_id: str = "") -> str:
        item_id = await asyncio.to_thread(self._ensure_unique_item_id, _slugify(name))
        row = [item_id, name, category, bool(for_sale), int(price_cp), int(weekly_max), int(stock), note, recipe_id]
        async with self.lock:
            self.inventory_ws.append_row(row)
            # invalidate storefront cache (Storefront query depends on Inventory)
            self._storefront_cache = None
        return item_id

    def _ensure_unique_item_id(self, base: str) -> str:
        rows = self.inventory_ws.get_all_records()
        ids = {str(r.get("Item ID")).strip() for r in rows if str(r.get("Item ID")).strip()}
        candidate = base
        i = 1
        while candidate in ids:
            candidate = f"{base}-{i:02d}"
            i += 1
        return candidate

    async def restock_item(self, item_id_or_name: str, qty: int) -> int:
        """Increase Current Stock by qty. Returns new stock."""
        async with self.lock:
            header = self.inventory_ws.row_values(1)
            stock_col = header.index("Current Stock")+1
            try:
                cell = self.inventory_ws.find(item_id_or_name)
            except Exception:
                cell = None
            if not cell:
                raise ValueError("Item not found in Inventory")
            a1 = rowcol_to_a1(cell.row, stock_col)
            current = int(self.inventory_ws.acell(a1).value or 0)
            new_stock = current + int(qty)
            self.inventory_ws.update(a1, new_stock)
            # bust cache so storefront reflects new stock
            self._storefront_cache = None
            return new_stock

    # ---------- ORDERS ----------
    async def append_active_request(self, discord_id, discord_name, item, qty, purpose, ticket_id):
        total = int(item["price_cp"]) * int(qty)
        row = [
            date.today().isoformat(),
            str(discord_id),
            str(discord_name),
            item["item_id"],
            item["name"],
            int(qty),
            int(item["price_cp"]),
            total,
            purpose,
            str(ticket_id),
            "Active",
            ""
        ]
        async with self.lock:
            self.req_active_ws.append_row(row)

    async def fulfill_request_and_decrement_stock(self, active_row_index: int, assigned_to: str):
        async with self.lock:
            row_vals = self.req_active_ws.row_values(active_row_index)
            while len(row_vals) < 12:
                row_vals.append("")
            row_vals[10] = "Fulfilled"   # Status
            row_vals[11] = assigned_to   # Assigned To
            self.req_log_ws.append_row(row_vals)
            self.req_active_ws.delete_rows(active_row_index)

            # decrement stock by Quantity for Item ID
            item_id = row_vals[3]
            qty = int(row_vals[5])
            header = self.inventory_ws.row_values(1)
            id_col = header.index("Item ID")+1
            stock_col = header.index("Current Stock")+1
            cell = self.inventory_ws.find(item_id)
            if cell:
                a1 = rowcol_to_a1(cell.row, stock_col)
                current = int(self.inventory_ws.acell(a1).value or 0)
                self.inventory_ws.update_acell(a1, max(0, current - qty))
                self._storefront_cache = None  # stock changed

    async def move_request_to_log(self, active_row_index: int, new_status: str, assigned_to: str):
        async with self.lock:
            row_vals = self.req_active_ws.row_values(active_row_index)
            while len(row_vals) < 12:
                row_vals.append("")
            row_vals[10] = new_status
            row_vals[11] = assigned_to
            self.req_log_ws.append_row(row_vals)
            self.req_active_ws.delete_rows(active_row_index)

    async def fulfill_all_by_ticket(self, ticket_id: str, assigned_to: str) -> int:
        """Fulfill all Active rows for a given ticket id. Returns count."""
        records = self.req_active_ws.get_all_records()
        # Collect row indices (2-based) then process descending to keep indices valid
        targets = [idx for idx, r in enumerate(records, start=2)
                   if str(r.get("Ticket ID")) == str(ticket_id) and str(r.get("Status")).lower() == "active"]
        for row_index in sorted(targets, reverse=True):
            await self.fulfill_request_and_decrement_stock(row_index, assigned_to)
        return len(targets)

    async def cancel_all_by_ticket(self, ticket_id: str, assigned_to: str) -> int:
        """Cancel all Active rows for a given ticket id. Returns count."""
        records = self.req_active_ws.get_all_records()
        targets = [idx for idx, r in enumerate(records, start=2)
                   if str(r.get("Ticket ID")) == str(ticket_id) and str(r.get("Status")).lower() == "active"]
        for row_index in sorted(targets, reverse=True):
            await self.move_request_to_log(row_index, "Cancelled", assigned_to)
        return len(targets)
