# sheets/manager.py
import os
import gspread
from gspread.exceptions import WorksheetNotFound
import asyncio
from datetime import date
from typing import List, Dict, Any
from gspread.utils import rowcol_to_a1


class SheetManager:
    """
    Google Sheets helper.

    Tabs expected (configurable via env):
      - Storefront (source of truth for pricing + weekly caps)
      - Inventory (optional; stock updates on fulfill)
      - Requests_Log (append fulfilled lines only)
      - Config (Key/Value; CopperPerGold + LastResetDate)
    """

    def __init__(self, sheet_name: str, credentials_file: str | None = None):
        creds_file = credentials_file or os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")
        self.gc = gspread.service_account(filename=creds_file)
        self.sh = self.gc.open(sheet_name)

        # Tab names (can be overridden with env)
        storefront_name = os.getenv("STOREFRONT_SHEET", "Storefront")
        inventory_name = (os.getenv("INVENTORY_SHEET", "Inventory") or "").strip()
        rl_name = os.getenv("REQUESTS_LOG_SHEET", "Requests_Log")

        # Worksheets
        self.storefront_ws = self.sh.worksheet(storefront_name)
        self.inventory_ws = None
        if inventory_name:
            try:
                self.inventory_ws = self.sh.worksheet(inventory_name)
            except WorksheetNotFound:
                print(f"[sheets] Inventory worksheet '{inventory_name}' not found; stock updates will use Storefront.")
            except Exception as exc:
                print(f"[sheets] Failed to load inventory worksheet '{inventory_name}': {exc}")
        self.req_log_ws = self.sh.worksheet(rl_name)
        self.config_ws = self.sh.worksheet("Config")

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
        Read from the Storefront tab and filter rows with For Sale = TRUE.
        Expected headers (min):
          Item ID | Name | Category | For Sale | Price (cp) | Weekly Max
        Returns a normalized list suitable for DB sync.
        """
        rows = self.storefront_ws.get_all_records()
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
                # Ensure Date has no leading apostrophe that Sheets would show literally
                safe_date = str(date.today().isoformat()).lstrip("'")
                row_map = {
                    "Date": safe_date,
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

                # 1) Append a log row (RAW to avoid coercion of large IDs, etc.)
                #    Then overwrite Date cell with a real date via USER_ENTERED formula.
                resp = None
                try:
                    resp = self.req_log_ws.append_row(
                        row_vals,
                        value_input_option="RAW",
                        include_values_in_response=True,
                    )
                except TypeError:
                    # Older gspread may not support include_values_in_response
                    resp = self.req_log_ws.append_row(row_vals, value_input_option="RAW")

                # Determine appended row index
                appended_row_idx = None
                try:
                    rng = None
                    if isinstance(resp, dict):
                        rng = (
                            resp.get("updates", {}).get("updatedRange")
                            or resp.get("tableRange")
                        )
                    if isinstance(rng, str):
                        # Example: 'Requests_Log!A2:K2' -> row 2
                        part = rng.split("!")[-1]
                        start = part.split(":")[0]
                        digits = "".join(ch for ch in start if ch.isdigit())
                        if digits:
                            appended_row_idx = int(digits)
                except Exception:
                    appended_row_idx = None
                if appended_row_idx is None:
                    # Fallback: count non-empty values in first column
                    try:
                        appended_row_idx = len(self.req_log_ws.col_values(1))
                    except Exception:
                        appended_row_idx = None

                # Compute Date column index from header (defaults to first column)
                try:
                    date_col_idx = (
                        normalized_header.index("Date") + 1 if normalized_header else 1
                    )
                except ValueError:
                    date_col_idx = 1

                # Overwrite the Date cell with a true date using a formula
                if appended_row_idx:
                    a1_date = rowcol_to_a1(appended_row_idx, date_col_idx)
                    d = date.today()
                    date_formula = f"=DATE({d.year},{d.month},{d.day})"
                    try:
                        # Explicit USER_ENTERED so formula is evaluated
                        self.req_log_ws.update(
                            a1_date,
                            [[date_formula]],
                            value_input_option="USER_ENTERED",
                        )
                    except Exception:
                        # Fallback to update_acell; some versions auto-evaluate formulas
                        try:
                            self.req_log_ws.update_acell(a1_date, date_formula)
                        except Exception:
                            pass

                # 2) Update stock if requested
                if decrement_stock and item_id:
                    target_ws = self.inventory_ws or self.storefront_ws
                    if target_ws is None:
                        continue
                    try:
                        cell = target_ws.find(item_id)  # find by Item ID
                        header_inv = target_ws.row_values(1)
                        stock_col = header_inv.index("Current Stock") + 1
                        a1 = rowcol_to_a1(cell.row, stock_col)
                        try:
                            current = int(target_ws.acell(a1).value or 0)
                        except Exception:
                            current = 0
                        new_val = max(0, current - qty)
                        # IMPORTANT: scalar-safe write
                        target_ws.update_acell(a1, new_val)
                    except ValueError:
                        # Header missing Current Stock column
                        pass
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

    

    
