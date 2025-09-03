import os, re, gspread, asyncio
from datetime import date, datetime, timedelta
from typing import List, Dict, Any
from gspread.utils import rowcol_to_a1

def _slugify(text: str) -> str:
    import re
    text = re.sub(r'[^a-zA-Z0-9]+','-', text.strip().lower()).strip('-')
    return text or 'item'

class SheetManager:
    def __init__(self, sheet_name: str, credentials_file: str = None):
        creds = credentials_file or os.getenv('GOOGLE_CREDENTIALS_FILE','credentials.json')
        self.gc = gspread.service_account(filename=creds)
        self.sh = self.gc.open(sheet_name)
        self.storefront_ws = self.sh.worksheet(os.getenv('STOREFRONT_SHEET','Storefront'))
        self.inventory_ws = self.sh.worksheet(os.getenv('INVENTORY_SHEET','Inventory'))
        self.req_active_ws = self.sh.worksheet(os.getenv('REQUESTS_ACTIVE_SHEET','Requests_Active'))
        self.req_log_ws = self.sh.worksheet(os.getenv('REQUESTS_LOG_SHEET','Requests_Log'))
        self.config_ws = self.sh.worksheet('Config')
        self.lock = asyncio.Lock()

    def _cfg_cpg(self) -> int:
        rows = self.config_ws.get_all_records()
        for r in rows:
            if str(r.get('Key')).strip() == 'CopperPerGold':
                try: return int(r.get('Value'))
                except: pass
        return 10000

    def format_cp(self, cp:int) -> str:
        cpg = self._cfg_cpg(); g = cp // cpg; s = (cp % cpg)//100
        return f'{g}g {s}s'

    def get_storefront(self) -> List[Dict[str, Any]]:
        rows = self.storefront_ws.get_all_records()
        items = []
        for r in rows:
            name = str(r.get('Name') or '').strip()
            if not name: continue
            try: price_cp = int(float(r.get('Price (cp)') or 0))
            except: price_cp = 0
            try: stock = int(float(r.get('Stock') or 0))
            except: stock = 0
            try: weekly = int(float(r.get('Weekly Max') or 0))
            except: weekly = 0
            items.append({
                'item_id': str(r.get('Item ID') or '').strip(),
                'name': name,
                'price_cp': price_cp,
                'stock': stock,
                'weekly_max': weekly,
                'note': str(r.get('Note') or '').strip(),
                'category': str(r.get('Category') or '').strip(),
            })
        return items

    def _ensure_unique_item_id(self, base: str) -> str:
        rows = self.inventory_ws.get_all_records()
        ids = {str(r.get('Item ID')).strip() for r in rows if str(r.get('Item ID')).strip()}
        candidate = base; i = 1
        while candidate in ids:
            candidate = f'{base}-{i:02d}'; i += 1
        return candidate

    async def add_inventory_item(self, name: str, category: str, price_cp: int, weekly_max: int, stock: int, note: str, for_sale: bool, recipe_id: str = '') -> str:
        item_id = self._ensure_unique_item_id(_slugify(name))
        row = [item_id, name, category, bool(for_sale), int(price_cp), int(weekly_max), int(stock), note, recipe_id]
        async with self.lock:
            self.inventory_ws.append_row(row)
        return item_id

    async def restock_item(self, item_id_or_name: str, qty: int) -> int:
        async with self.lock:
            header = self.inventory_ws.row_values(1)
            stock_col = header.index('Current Stock')+1
            try:
                cell = self.inventory_ws.find(item_id_or_name)
            except Exception:
                cell = None
            if not cell:
                raise ValueError('Item not found in Inventory')
            a1 = rowcol_to_a1(cell.row, stock_col)
            current = int(self.inventory_ws.acell(a1).value or 0)
            new_stock = current + int(qty)
            self.inventory_ws.update(a1, new_stock)
            return new_stock
