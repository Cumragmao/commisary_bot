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
      - Inventory  (source of truth for storefront + stock updates)
      - Requests_Log    (final log writes on fulfill/cancel)
      - Config (Key/Value; CopperPerGold + LastResetDate)
      - Recipes (for crafting planner)
    """

    def __init__(self, sheet_name: str, credentials_file: str | None = None):
        creds_file = credentials_file or os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
        self.gc = gspread.service_account(filename=creds_file)
        self.sh = self.gc.open(sheet_name)

        # Tab names (can be overridden with env)
        inventory_name = os.getenv("INVENTORY_SHEET", "Inventory")
        rl_name = os.getenv("REQUESTS_LOG_SHEET", "Requests_Log")

        # Worksheets
        self.inventory_ws = self.sh.worksheet(inventory_name)
        self.req_log_ws = self.sh.worksheet(rl_name)
        self.config_ws = self.sh.worksheet("Config")
        try:
            self.recipes_ws = self.sh.worksheet("Recipes")
        except Exception:
            # Optional; some sheets may not have it yet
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
        New behavior: Read from the Inventory tab and filter rows with For Sale = TRUE.
        Expected headers:
          Item ID | Name | Category | For Sale | Price (cp) | Weekly Max | Current Stock | Preferred Stock | Restock Needed | Sold This Week
        Returns a normalized list suitable for DB sync.
        """
        rows = self.inventory_ws.get_all_records()
        out: List[Dict[str, Any]] = []
        def as_int(v, default=0):
            try:
                return int(float(v))
            except Exception:
                return default
        def as_bool(v) -> bool:
            s = str(v).strip().lower()
            return s in ("true", "1", "yes", "y", "t")

        for r in rows:
            name = str(r.get("Name") or "").strip()
            if not name:
                continue
            for_sale = as_bool(r.get("For Sale", False))
            if not for_sale:
                continue
            out.append(
                {
                    "item_id": str(r.get("Item ID") or "").strip(),
                    "name": name,
                    "price_cp": as_int(r.get("Price (cp)")),
                    "weekly_max": as_int(r.get("Weekly Max")),
                    "stock": as_int(r.get("Current Stock")),
                    "note": str(r.get("Note") or "").strip(),
                    "category": str(r.get("Category") or "").strip(),
                    "for_sale": 1,
                }
            )
        return out

    def get_user_item_qty_last_7d(self, discord_id: str, item_id: str) -> int:
        """
        Deprecated: previously aggregated across Requests_Active + Requests_Log.
        In the new SQLite-driven flow, this limit check should be handled by the DB.
        This method now looks only at Requests_Log to avoid using legacy sheets.
        """
        today = datetime.utcnow().date()
        week_ago = today - timedelta(days=7)
        total = 0
        try:
            for r in self.req_log_ws.get_all_records():
                try:
                    d = datetime.fromisoformat(str(r.get("Date")).strip()).date()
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
        except Exception:
            # If the sheet can't be read, return 0 to avoid blocking
            return 0
        return total

    # ---------------- Writes used by admin helpers (removed legacy) ----------------
    # add_inventory_item / restock_item helpers manipulated the Inventory sheet directly.
    # In the new workflow, add/restock should be managed via Google Sheets editing or
    # via dedicated admin tooling that updates the DB and syncs outward when needed.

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
        The Requests_Log layout is detected from its header so columns align.
        """
        # Do not log cancelled tickets at all per requirements
        try:
            if str(status).strip().lower() == "cancelled":
                return
        except Exception:
            pass
        async with self.lock:
            # Capture header and build a name->index map once
            try:
                header = [str(h).strip() for h in self.req_log_ws.row_values(1)]
            except Exception:
                header = []
            name_aliases = {
                # Buyer identity columns
                "Buyer Discord ID": "Discord ID",
                "Discord ID": "Discord ID",
                "Buyer Name": "Discord Name",
                "Discord Name": "Discord Name",
                # Item name column
                "Item Name": "Item Name",
                "Name": "Item Name",
                # Staff identity
                "Fulfilled By": "Fulfilled By",
                "Assigned To": "Fulfilled By",
            }

            def norm_col(col: str) -> str:
                col = str(col).strip()
                return name_aliases.get(col, col)

            normalized_header = [norm_col(h) for h in header]

            for ln in lines:
                name = str(ln.get("name") or "")
                item_id = str(ln.get("item_id") or "")
                qty = int(ln.get("qty") or 0)
                price_cp = int(ln.get("price_cp") or 0)
                total_cp = qty * price_cp

                # Build a row dict keyed by normalized column names
                row_map = {
                    "Date": date.today().isoformat(),
                    "Discord ID": str(discord_id),
                    "Discord Name": str(discord_name or ""),
                    "Item ID": item_id,
                    "Item Name": name,
                    "Quantity": qty,
                    "Price (cp)": price_cp,
                    "Total (cp)": total_cp,
                    "Ticket ID": str(ticket_id),
                    "Status": status,
                    "Fulfilled By": assigned_to,
                }

                if normalized_header:
                    # Emit values in the sheet's header order, filling blanks for unknowns
                    row_vals = [row_map.get(col, "") for col in normalized_header]
                else:
                    # Fallback to a sensible default order if header can't be read
                    row_vals = [
                        row_map["Date"],
                        row_map["Discord ID"],
                        row_map["Discord Name"],
                        row_map["Item ID"],
                        row_map["Item Name"],
                        row_map["Quantity"],
                        row_map["Price (cp)"],
                        row_map["Total (cp)"],
                        row_map["Ticket ID"],
                        row_map["Status"],
                        row_map["Fulfilled By"],
                    ]

                # 1) Append a log row
                self.req_log_ws.append_row(row_vals)

                # 2) Update stock if requested
                if decrement_stock and item_id:
                    try:
                        cell = self.inventory_ws.find(item_id)  # find by Item ID
                        header_inv = self.inventory_ws.row_values(1)
                        stock_col = header_inv.index("Current Stock") + 1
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

    # ---------------- Config helpers ----------------

    async def set_config_value(self, key: str, value: str) -> None:
        async with self.lock:
            try:
                # Expect two-column Key/Value layout
                header = self.config_ws.row_values(1)
                key_col = 1
                val_col = 2 if len(header) < 2 else 2
                cell = self.config_ws.find(key)
                if cell is None:
                    # Append new row
                    self.config_ws.append_row([key, value])
                else:
                    a1 = rowcol_to_a1(cell.row, val_col)
                    self.config_ws.update_acell(a1, value)
            except Exception:
                # Fallback: append if any error
                try:
                    self.config_ws.append_row([key, value])
                except Exception:
                    pass

    async def set_last_reset_date_today(self) -> None:
        from datetime import date
        await self.set_config_value("LastResetDate", date.today().isoformat())

    # ---------------- Recipes helpers ----------------

    async def write_recipes_for_item(self, item_id: str, recipes: list[dict]) -> int:
        """
        Append recipe rows to the Recipes sheet.
        Supports two layouts:
          1) Simple: Item ID | Reagent | Reagent Qty
          2) Template: Potion Name | Material Name | Qty per Potion | Material Item ID | ...
        Returns number of rows written. No-op if Recipes sheet is missing.
        """
        if not getattr(self, "recipes_ws", None) or not recipes:
            return 0

        # Probe header to choose layout
        try:
            header = [str(h).strip() for h in self.recipes_ws.row_values(1)]
        except Exception:
            header = []

        simple_layout = header[:3] == ["Item ID", "Reagent", "Reagent Qty"]
        template_layout = header[:3] == ["Potion Name", "Material Name", "Qty per Potion"]

        rows = []
        for r in recipes:
            reagent = str(r.get("reagent") or "").strip()
            qty = r.get("qty")
            try:
                qty = int(qty)
            except Exception:
                qty = 0
            if not reagent or qty <= 0:
                continue

            if simple_layout or not header:
                rows.append([item_id, reagent, qty])
            elif template_layout:
                # Fill the first columns the template expects; leave the rest blank
                # Potion Name: use item_id as identifier (item name unavailable here)
                # Material Name: reagent; Qty per Potion: qty; Material Item ID: blank
                base = [item_id, reagent, qty, "", "", "", "", ""]
                rows.append(base[: max(3, len(header))])
            else:
                # Fallback to a minimal 3-col write; the sheet can be adjusted later
                rows.append([item_id, reagent, qty])

        if not rows:
            return 0
        async with self.lock:
            self.recipes_ws.append_rows(rows)
        return len(rows)

    # ---------------- Legacy Requests_Active helpers removed ----------------
    # append_active_request / fulfill_all_by_ticket / cancel_all_by_ticket and
    # related row-move helpers have been removed. The new flow writes directly
    # to Requests_Log and uses SQLite to track open orders.
