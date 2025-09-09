# sheets/manager.py
import os
import gspread
import asyncio
from datetime import date, datetime, timedelta
from typing import List, Dict, Any
from gspread.utils import rowcol_to_a1


class SheetManager:
    """
    Google Sheets helper.

    Tabs expected (configurable via env):
      - Storefront (read-only for sync)
      - Inventory  (for stock updates on fulfill)
      - Requests_Active (legacy helpers kept)
      - Requests_Log    (final log writes on fulfill/cancel)
      - Config (Key/Value; CopperPerGold used for price formatting)
    """

    def __init__(self, sheet_name: str, credentials_file: str | None = None):
        creds_file = credentials_file or os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
        self.gc = gspread.service_account(filename=creds_file)
        self.sh = self.gc.open(sheet_name)

        # Tab names (can be overridden with env)
        storefront_name = os.getenv("STOREFRONT_SHEET", "Storefront")
        inventory_name = os.getenv("INVENTORY_SHEET", "Inventory")
        rl_name = os.getenv("REQUESTS_LOG_SHEET", "Requests_Log")

        # Worksheets
        self.storefront_ws = self.sh.worksheet(storefront_name)
        self.inventory_ws = self.sh.worksheet(inventory_name)
        self.req_log_ws = self.sh.worksheet(rl_name)
        self.config_ws = self.sh.worksheet("Config")
        # Optional recipes worksheet (created on demand)
        try:
            self.recipes_ws = self.sh.worksheet(os.getenv("RECIPES_SHEET", "Recipes"))
        except Exception:
            self.recipes_ws = None

        # Concurrency guard for write ops
        self.lock = asyncio.Lock()
        # Cache for CopperPerGold to avoid frequent network calls during UI rendering
        # Default to 10000 or env override so UI doesn't block on first call
        try:
            self._cpg_cache: int | None = int(os.getenv("COPPER_PER_GOLD", "10000"))
        except Exception:
            self._cpg_cache = 10000

    # ---------------- Config / formatting ----------------

    def _cfg_cpg(self) -> int:
        """CopperPerGold from Config (defaults to 10000). Uses a simple in-process cache."""
        # Allow env override for testing
        try:
            env_cpg = os.getenv("COPPER_PER_GOLD")
            if env_cpg:
                return int(env_cpg)
        except Exception:
            pass
        if self._cpg_cache is not None:
            return self._cpg_cache
        try:
            rows = self.config_ws.get_all_records()
            for r in rows:
                if str(r.get("Key")).strip() == "CopperPerGold":
                    self._cpg_cache = int(r.get("Value"))
                    return self._cpg_cache
        except Exception:
            # Cache the default to avoid repeated network attempts during UI building
            self._cpg_cache = 10000
            return self._cpg_cache
        self._cpg_cache = 10000
        return self._cpg_cache

    def format_cp(self, cp: int) -> str:
        """Format copper (int) -> 'Xg Ys' using CopperPerGold."""
        cpg = self._cfg_cpg()
        g = cp // cpg
        s = (cp % cpg) // 100
        return f"{g}g {s}s"

    # ---------------- Reads ----------------

    def get_storefront(self) -> List[Dict[str, Any]]:
        """
        Read the Storefront tab into a normalized list.
        Expected visible headers include at least:
          Name | Price (cp) | Weekly Max | Stock | Note
        Hidden (or right-hand) helper headers:
          Item ID | Category
        """
        rows = self.storefront_ws.get_all_records()
        out: List[Dict[str, Any]] = []
        for r in rows:
            name = str(r.get("Name") or "").strip()
            if not name:
                continue
            # Robust numeric casts
            def as_int(v, default=0):
                try:
                    return int(float(v))
                except Exception:
                    return default

            out.append(
                {
                    "item_id": str(r.get("Item ID") or "").strip(),
                    "name": name,
                    "price_cp": as_int(r.get("Price (cp)")),
                    "weekly_max": as_int(r.get("Weekly Max")),
                    "stock": as_int(r.get("Stock")),
                    "note": str(r.get("Note") or "").strip(),
                    "category": str(r.get("Category") or "").strip(),
                }
            )
        return out

    def get_user_item_qty_last_7d(self, discord_id: str, item_id: str) -> int:
        """
        Helper kept for legacy flows: sum quantity across Active+Log for the last 7 days.
        (Not required in the new SQLite flow unless you want to hard-check via Sheets.)
        """
        today = datetime.utcnow().date()
        week_ago = today - timedelta(days=7)
        total = 0
        for ws in (self.req_active_ws, self.req_log_ws):
            for r in ws.get_all_records():
                try:
                    d = datetime.fromisoformat(str(r.get("Date"))).date()
                except Exception:
                    continue
                if d < week_ago:
                    continue
                if str(r.get("Discord ID")) != str(discord_id):
                    continue
                if str(r.get("Item ID")) != str(item_id):
                    continue
                try:
                    total += int(r.get("Quantity", 0))
                except Exception:
                    pass
        return total

    # ---------------- Writes used by admin helpers (optional) ----------------

    async def add_inventory_item(
        self,
        name: str,
        category: str,
        price_cp: int,
        weekly_max: int,
        stock: int,
        note: str,
        for_sale: bool,
        recipe_id: str = "",
    ) -> str:
        """
        Legacy helper: append a new row to Inventory.
        Not used in the new price-sync flow, but kept for convenience.
        """
        # Make a simple slug id (ensure unique by appending -NN if needed)
        base = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-") or "item"
        rows = self.inventory_ws.get_all_records()
        existing = {str(r.get("Item ID") or "").strip() for r in rows}
        candidate = base
        n = 1
        while candidate in existing:
            candidate = f"{base}-{n:02d}"
            n += 1

        row = [
            candidate,
            name,
            category,
            bool(for_sale),
            int(price_cp),
            int(weekly_max),
            int(stock),
            note,
            recipe_id,
        ]
        async with self.lock:
            self.inventory_ws.append_row(row)
        return candidate

    async def add_or_update_storefront_item(
        self,
        *,
        item_id: str,
        name: str,
        price_cp: int,
        weekly_max: int,
        note: str = "",
        category: str = "",
        for_sale: bool = True,
    ) -> None:
        """Append or update a row in Storefront by Item ID.
        Safe for setups where Storefront is manually maintained. No-op on failure.
        """
        async with self.lock:
            try:
                header = self.storefront_ws.row_values(1)
                # Minimal set of columns we try to update
                id_col = header.index("Item ID") + 1 if "Item ID" in header else None
                name_col = header.index("Name") + 1 if "Name" in header else None
                price_col = header.index("Price (cp)") + 1 if "Price (cp)" in header else None
                wm_col = header.index("Weekly Max") + 1 if "Weekly Max" in header else None
                note_col = header.index("Note") + 1 if "Note" in header else None
                cat_col = header.index("Category") + 1 if "Category" in header else None

                # Try find row by Item ID; if not present, append a new one using known columns
                row = None
                if id_col is not None:
                    try:
                        cell = self.storefront_ws.find(item_id)
                        row = cell.row if cell else None
                    except Exception:
                        row = None
                if row:
                    # Update scalar cells we know about
                    def upd(cidx, val):
                        if cidx is None:
                            return
                        a1 = rowcol_to_a1(row, cidx)
                        self.storefront_ws.update_acell(a1, val)
                    upd(name_col, name)
                    upd(price_col, int(price_cp))
                    upd(wm_col, int(weekly_max))
                    if note_col:
                        upd(note_col, note)
                    if cat_col:
                        upd(cat_col, category)
                else:
                    values = []
                    # Construct a row aligned to expected header order (fallback order)
                    # Name | Price (cp) | Weekly Max | Stock | Note | Item ID | Category
                    # We'll leave Stock blank (formulas may fill it)
                    values_map = {
                        "Name": name,
                        "Price (cp)": int(price_cp),
                        "Weekly Max": int(weekly_max),
                        "Stock": "",
                        "Note": note,
                        "Item ID": item_id,
                        "Category": category,
                    }
                    for col in header:
                        values.append(values_map.get(col, ""))
                    if not values:
                        # If header unknown, append a minimal row
                        values = [name, int(price_cp), int(weekly_max), "", note, item_id, category]
                    self.storefront_ws.append_row(values)
            except Exception:
                # If Storefront layout is unexpected, do not break the flow.
                pass

    # ---------- Recipes sheet management ----------

    def _ensure_recipes_ws(self):
        if self.recipes_ws is not None:
            return self.recipes_ws
        try:
            ws_name = os.getenv("RECIPES_SHEET", "Recipes")
            self.recipes_ws = self.sh.add_worksheet(ws_name, rows=1000, cols=4)
            self.recipes_ws.update("A1:D1", [["Item ID", "Reagent Name", "Reagent ID", "Qty"]])
        except Exception:
            self.recipes_ws = None
        return self.recipes_ws

    def find_inventory_item_id_by_name(self, name: str) -> str:
        """Try to find an Item ID in Inventory by Name; return '' if not found."""
        try:
            rows = self.inventory_ws.get_all_records()
            for r in rows:
                if str(r.get("Name") or "").strip().lower() == str(name).strip().lower():
                    return str(r.get("Item ID") or "").strip()
        except Exception:
            pass
        return ""

    async def upsert_recipe(self, item_id: str, reagents: list[dict]) -> None:
        """Replace any existing recipe rows for item_id with provided reagents.
        Reagents items: {name: str, qty: int, item_id?: str}
        """
        async with self.lock:
            ws = self._ensure_recipes_ws()
            if ws is None:
                return
            try:
                # Fetch all rows to find/delete existing entries for this item_id
                records = ws.get_all_records()
                # Rows start at 2 (after headers)
                rows_to_delete = [idx for idx, r in enumerate(records, start=2) if str(r.get("Item ID")) == str(item_id)]
                for idx in sorted(rows_to_delete, reverse=True):
                    try:
                        ws.delete_rows(idx)
                    except Exception:
                        pass
                # Append new rows
                rows = []
                for rg in reagents:
                    nm = str(rg.get("name") or "").strip()
                    if not nm:
                        continue
                    q = int(rg.get("qty") or 0)
                    rid = str(rg.get("item_id") or "").strip() or self.find_inventory_item_id_by_name(nm)
                    rows.append([item_id, nm, rid, q])
                if rows:
                    ws.append_rows(rows)
            except Exception:
                pass

    async def restock_item(self, item_id_or_name: str, qty: int) -> int:
        """
        Increment Current Stock by qty for a given Item ID or Name.
        Uses update_acell for scalar-safe write.
        """
        async with self.lock:
            header = self.inventory_ws.row_values(1)
            stock_col = header.index("Current Stock") + 1
            try:
                cell = self.inventory_ws.find(item_id_or_name)  # Item ID or Name
            except Exception:
                cell = None
            if not cell:
                raise ValueError("Item not found in Inventory")

            a1 = rowcol_to_a1(cell.row, stock_col)
            try:
                current = int(self.inventory_ws.acell(a1).value or 0)
            except Exception:
                current = 0
            new_val = max(0, current + int(qty))
            # IMPORTANT: scalar write uses update_acell to avoid APIError "Invalid value at 'data.values'"
            self.inventory_ws.update_acell(a1, new_val)
            return new_val

    # ---------------- New flow: write on fulfill/cancel only ----------------

    async def log_lines_to_requests(
        self,
        *,
        lines: List[Dict[str, Any]],
        discord_id: int,
        discord_name: str,
        ticket_id: int,
        status: str,
        assigned_to: str,
        decrement_stock: bool,
    ) -> None:
        """
        Append order lines to Requests_Log with given status (Fulfilled/Cancelled),
        and optionally decrement Inventory.Current Stock. All operations are done
        under a single async lock.
        Each line dict is expected to contain: item_id, name, qty, price_cp.
        """
        # Do not log cancelled tickets at all per requirements
        try:
            if str(status).strip().lower() == "cancelled":
                return
        except Exception:
            pass
        async with self.lock:
            for ln in lines:
                name = str(ln.get("name") or "")
                item_id = str(ln.get("item_id") or "")
                qty = int(ln.get("qty") or 0)
                price_cp = int(ln.get("price_cp") or 0)
                total_cp = qty * price_cp

                # 1) Append a log row
                self.req_log_ws.append_row(
                    [
                        date.today().isoformat(),  # Date
                        str(discord_id),  # Discord ID
                        str(discord_name),  # Discord Name
                        item_id,  # Item ID
                        name,  # Name
                        qty,  # Quantity
                        price_cp,  # Price (cp)
                        total_cp,  # Total (cp)
                        "",  # Purpose (left blank here)
                        str(ticket_id),  # Ticket ID (order message id)
                        status,  # Status
                        assigned_to,  # Assigned To
                    ]
                )

                # 2) Update stock if requested
                if decrement_stock and item_id:
                    try:
                        cell = self.inventory_ws.find(item_id)  # find by Item ID
                        header = self.inventory_ws.row_values(1)
                        stock_col = header.index("Current Stock") + 1
                        a1 = gspread.utils.rowcol_to_a1(cell.row, stock_col)
                        try:
                            current = int(self.inventory_ws.acell(a1).value or 0)
                        except Exception:
                            current = 0
                        new_val = max(0, current - qty)
                        # IMPORTANT: scalar-safe write
                        self.inventory_ws.update_acell(a1, new_val)
                    except Exception:
                        # If an item isn't found or update fails, continue processing other lines.
                        pass

    # ---------------- Legacy helpers kept (not used in new SQLite flow) ----------------

    async def append_active_request(
        self, discord_id, discord_name, item, qty, purpose, ticket_id
    ):
        """
        Legacy helper to append to Requests_Active; not used in the new design.
        Kept for compatibility with earlier cogs.
        """
        total = int(item.get("price_cp", 0)) * int(qty)
        row = [
            date.today().isoformat(),  # Date
            str(discord_id),  # Discord ID
            str(discord_name),  # Discord Name
            item.get("item_id", ""),  # Item ID
            item.get("name", ""),  # Name
            int(qty),  # Quantity
            int(item.get("price_cp", 0)),  # Price (cp)
            total,  # Total (cp)
            purpose or "",  # Purpose
            str(ticket_id),  # Ticket ID
            "Active",  # Status
            "",  # Assigned To
        ]
        async with self.lock:
            self.req_active_ws.append_row(row)

    async def fulfill_all_by_ticket(self, ticket_id: str, assigned_to: str) -> int:
        """
        Legacy helper: move all Active rows with Ticket ID -> Log with Status=Fulfilled
        AND decrement stock per line. Kept for compatibility.
        """
        records = self.req_active_ws.get_all_records()
        # row indices in sheet start at 2 (after headers)
        targets = [
            idx
            for idx, r in enumerate(records, start=2)
            if str(r.get("Ticket ID")) == str(ticket_id)
            and str(r.get("Status")).lower() == "active"
        ]
        count = 0
        for row_index in sorted(targets, reverse=True):
            await self._fulfill_row_index(row_index, assigned_to)
            count += 1
        return count

    async def cancel_all_by_ticket(self, ticket_id: str, assigned_to: str) -> int:
        """
        Legacy helper: move all Active rows with Ticket ID -> Log with Status=Cancelled (no stock change).
        """
        records = self.req_active_ws.get_all_records()
        targets = [
            idx
            for idx, r in enumerate(records, start=2)
            if str(r.get("Ticket ID")) == str(ticket_id)
            and str(r.get("Status")).lower() == "active"
        ]
        count = 0
        for row_index in sorted(targets, reverse=True):
            await self._move_row_to_log(row_index, "Cancelled", assigned_to)
            count += 1
        return count

    async def _fulfill_row_index(self, active_row_index: int, assigned_to: str) -> None:
        """Move a single Active row to Log as Fulfilled and decrement stock."""
        async with self.lock:
            row_vals = self.req_active_ws.row_values(active_row_index)
            # Ensure columns exist
            while len(row_vals) < 12:
                row_vals.append("")
            row_vals[10] = "Fulfilled"
            row_vals[11] = assigned_to
            self.req_log_ws.append_row(row_vals)
            self.req_active_ws.delete_rows(active_row_index)

            # Decrement stock by Quantity for Item ID
            item_id = row_vals[3]
            try:
                qty = int(row_vals[5])
            except Exception:
                qty = 0
            if item_id and qty:
                try:
                    header = self.inventory_ws.row_values(1)
                    stock_col = header.index("Current Stock") + 1
                    cell = self.inventory_ws.find(item_id)
                    if cell:
                        a1 = rowcol_to_a1(cell.row, stock_col)
                        try:
                            current = int(self.inventory_ws.acell(a1).value or 0)
                        except Exception:
                            current = 0
                        self.inventory_ws.update_acell(a1, max(0, current - qty))
                except Exception:
                    pass

    async def _move_row_to_log(self, active_row_index: int, new_status: str, assigned_to: str) -> None:
        """Move a single Active row to Log with the provided status string."""
        async with self.lock:
            row_vals = self.req_active_ws.row_values(active_row_index)
            while len(row_vals) < 12:
                row_vals.append("")
            row_vals[10] = new_status
            row_vals[11] = assigned_to
            self.req_log_ws.append_row(row_vals)
            self.req_active_ws.delete_rows(active_row_index)
