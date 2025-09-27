# utils/db.py
import os
import sqlite3
import json
import asyncio
from pathlib import Path
from typing import Iterable, Optional, Dict, Any, List
from utils.validation import normalize_character_name

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS items (
  item_id     TEXT PRIMARY KEY,
  name        TEXT NOT NULL,
  price_cp    INTEGER NOT NULL DEFAULT 0,
  weekly_max  INTEGER NOT NULL DEFAULT 0,
  note        TEXT NOT NULL DEFAULT '',
  category    TEXT NOT NULL DEFAULT '',
  for_sale    INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS orders (
  order_id    INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id     INTEGER NOT NULL,
  message_id  INTEGER NOT NULL,
  status      TEXT NOT NULL DEFAULT 'open', -- open | fulfilled | cancelled
  created_at  INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS order_lines (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id   INTEGER NOT NULL,
  item_id    TEXT NOT NULL,
  name       TEXT NOT NULL,
  qty        INTEGER NOT NULL,
  price_cp   INTEGER NOT NULL,
  purpose    TEXT NOT NULL DEFAULT '',
  FOREIGN KEY(order_id) REFERENCES orders(order_id)
);

CREATE TABLE IF NOT EXISTS carts (
  cart_id    INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id    INTEGER NOT NULL UNIQUE,
  updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS cart_lines (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  cart_id   INTEGER NOT NULL,
  item_id   TEXT NOT NULL,
  name      TEXT NOT NULL,
  qty       INTEGER NOT NULL,
  price_cp  INTEGER NOT NULL,
  purpose   TEXT NOT NULL DEFAULT '',
  FOREIGN KEY(cart_id) REFERENCES carts(cart_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_user_open
  ON orders(user_id)
  WHERE status = 'open';

CREATE INDEX IF NOT EXISTS idx_lines_order ON order_lines(order_id);

CREATE UNIQUE INDEX IF NOT EXISTS idx_carts_user ON carts(user_id);
CREATE INDEX IF NOT EXISTS idx_cart_lines_cart ON cart_lines(cart_id);

CREATE TABLE IF NOT EXISTS cart_presets (
  preset_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id     INTEGER NOT NULL,
  name        TEXT NOT NULL DEFAULT '',
  character_name TEXT NOT NULL DEFAULT '',
  created_at  INTEGER NOT NULL DEFAULT (strftime('%s','now')),
  updated_at  INTEGER NOT NULL DEFAULT (strftime('%s','now'))
);

CREATE TABLE IF NOT EXISTS cart_preset_lines (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  preset_id INTEGER NOT NULL,
  item_id   TEXT NOT NULL,
  name      TEXT NOT NULL,
  qty       INTEGER NOT NULL,
  price_cp  INTEGER NOT NULL,
  purpose   TEXT NOT NULL DEFAULT '',
  FOREIGN KEY(preset_id) REFERENCES cart_presets(preset_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_cart_presets_user ON cart_presets(user_id);
CREATE INDEX IF NOT EXISTS idx_cart_preset_lines_preset ON cart_preset_lines(preset_id);

-- Characters and user settings
CREATE TABLE IF NOT EXISTS characters (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id    INTEGER NOT NULL,
  name       TEXT NOT NULL,
  created_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
  UNIQUE(user_id, name)
);

CREATE TABLE IF NOT EXISTS user_settings (
  user_id INTEGER PRIMARY KEY,
  active_character TEXT NOT NULL DEFAULT ''
);

-- Global bot settings (key/value)
CREATE TABLE IF NOT EXISTS bot_settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- Weekly purchase totals (since last reset)
CREATE TABLE IF NOT EXISTS weekly_totals (
  user_id INTEGER NOT NULL,
  item_id TEXT NOT NULL,
  qty     INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(user_id, item_id)
);
"""

def _normalize_int_list(values: Iterable[Any]) -> list[int]:
    seen: set[int] = set()
    normalized: list[int] = []
    for value in values:
        try:
            val = int(value)
        except Exception:
            continue
        if val <= 0 or val in seen:
            continue
        seen.add(val)
        normalized.append(val)
    return normalized


def _parse_int_list(raw: str) -> list[int]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        data = None
    if isinstance(data, list):
        candidates = data
    else:
        candidates = [part.strip() for part in str(raw).split(',')]
    seen: set[int] = set()
    result: list[int] = []
    for candidate in candidates:
        try:
            val = int(candidate)
        except Exception:
            continue
        if val <= 0 or val in seen:
            continue
        seen.add(val)
        result.append(val)
    return result

class DB:
    def __init__(self, path: str = "data/commisary.db"):
        self.path = path
        Path(os.path.dirname(self.path) or ".").mkdir(parents=True, exist_ok=True)
        self._conn: Optional[sqlite3.Connection] = None

    # ---------- low-level ----------
    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(self.path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA foreign_keys = ON")
            self._conn.executescript(SCHEMA)
            # simple migrations for new columns
            try:
                self._conn.execute("ALTER TABLE orders ADD COLUMN thread_channel_id INTEGER NOT NULL DEFAULT 0")
            except Exception:
                pass
            try:
                self._conn.execute("ALTER TABLE orders ADD COLUMN thread_message_id INTEGER NOT NULL DEFAULT 0")
            except Exception:
                pass
            try:
                self._conn.execute("ALTER TABLE orders ADD COLUMN character_name TEXT NOT NULL DEFAULT ''")
            except Exception:
                pass
            try:
                self._conn.execute("ALTER TABLE user_settings ADD COLUMN receipt_thread_id INTEGER NOT NULL DEFAULT 0")
            except Exception:
                pass
            # ensure bot_settings table exists (idempotent)
            try:
                self._conn.execute("CREATE TABLE IF NOT EXISTS bot_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            except Exception:
                pass
            self._conn.commit()
        return self._conn

    async def _run(self, fn, *args):
        return await asyncio.to_thread(fn, *args)

    # ---------- items ----------
    async def upsert_items(self, rows: Iterable[Dict[str, Any]]) -> int:
        def _upsert():
            conn = self._connect()
            c = conn.cursor()
            n = 0
            for r in rows:
                c.execute("""
                  INSERT INTO items (item_id,name,price_cp,weekly_max,note,category,for_sale)
                  VALUES (?,?,?,?,?,?,?)
                  ON CONFLICT(item_id) DO UPDATE SET
                    name=excluded.name,
                    price_cp=excluded.price_cp,
                    weekly_max=excluded.weekly_max,
                    note=excluded.note,
                    category=excluded.category,
                    for_sale=excluded.for_sale
                """, (
                    r["item_id"], r["name"], int(r["price_cp"]),
                    int(r.get("weekly_max", 0)), r.get("note",""),
                    r.get("category",""), 1 if r.get("for_sale", True) else 0
                ))
                n += 1
            conn.commit()
            return n
        return await self._run(_upsert)

    async def get_storefront(self) -> List[Dict[str, Any]]:
        def _fetch():
            conn = self._connect()
            cur = conn.execute("""
              SELECT item_id, name, price_cp, weekly_max, note, category
              FROM items
              WHERE for_sale = 1
              ORDER BY name COLLATE NOCASE
              LIMIT 1000
            """)
            return [dict(row) for row in cur.fetchall()]
        return await self._run(_fetch)

    async def get_item_by_id(self, item_id: str) -> Optional[Dict[str, Any]]:
        def _fetch():
            conn = self._connect()
            cur = conn.execute("SELECT * FROM items WHERE item_id = ?", (item_id,))
            r = cur.fetchone()
            return dict(r) if r else None
        return await self._run(_fetch)
    # ---------- carts ----------
    async def get_or_create_cart(self, user_id: int) -> int:
        def _get():
            conn = self._connect()
            cur = conn.execute(
                """
                INSERT INTO carts(user_id, updated_at) VALUES(?, strftime('%s','now'))
                ON CONFLICT(user_id) DO UPDATE SET updated_at=excluded.updated_at
                RETURNING cart_id
                """,
                (user_id,),
            )
            conn.commit()
            return int(cur.fetchone()[0])
        return await self._run(_get)

    async def get_cart(self, user_id: int) -> Dict[str, Any]:
        def _fetch():
            conn = self._connect()
            cur = conn.execute("SELECT * FROM carts WHERE user_id=?", (user_id,))
            cart = cur.fetchone()
            if not cart:
                return {"cart": None, "lines": []}
            cart_id = int(cart["cart_id"])
            cur2 = conn.execute(
                "SELECT * FROM cart_lines WHERE cart_id=? ORDER BY id", (cart_id,)
            )
            lines = [dict(r) for r in cur2.fetchall()]
            return {"cart": dict(cart), "lines": lines}
        return await self._run(_fetch)

    async def user_item_pending_qty(self, user_id: int, item_id: str) -> int:
        """Return total quantity of an item in the user's cart plus open orders."""
        def _sum():
            conn = self._connect()
            cur = conn.execute(
                """
                SELECT COALESCE(SUM(qty),0) FROM cart_lines
                WHERE cart_id = (SELECT cart_id FROM carts WHERE user_id=?)
                  AND item_id=?
                """,
                (user_id, item_id),
            )
            cart_qty = int(cur.fetchone()[0])
            cur2 = conn.execute(
                """
                SELECT COALESCE(SUM(ol.qty),0)
                FROM orders o
                JOIN order_lines ol ON o.order_id = ol.order_id
                WHERE o.user_id=? AND o.status='open' AND ol.item_id=?
                """,
                (user_id, item_id),
            )
            order_qty = int(cur2.fetchone()[0])
            return cart_qty + order_qty
        return await self._run(_sum)

    async def add_to_cart(
        self,
        user_id: int,
        item_id: str,
        name: str,
        qty: int,
        price_cp: int,
        purpose: str = "",
    ) -> None:
        def _add():
            conn = self._connect()
            cart_id = self._connect().execute(
                "INSERT INTO carts(user_id, updated_at) VALUES(?, strftime('%s','now')) ON CONFLICT(user_id) DO UPDATE SET updated_at=excluded.updated_at RETURNING cart_id",
                (user_id,),
            ).fetchone()[0]
            cur = conn.execute(
                "SELECT id, qty FROM cart_lines WHERE cart_id=? AND item_id=? AND purpose=?",
                (cart_id, item_id, purpose or ""),
            )
            row = cur.fetchone()
            if row:
                conn.execute(
                    "UPDATE cart_lines SET qty=? WHERE id=?",
                    (int(row["qty"]) + int(qty), int(row["id"])),
                )
            else:
                conn.execute(
                    "INSERT INTO cart_lines(cart_id,item_id,name,qty,price_cp,purpose) VALUES(?,?,?,?,?,?)",
                    (cart_id, item_id, name, int(qty), int(price_cp), purpose or ""),
                )
            conn.commit()
        await self._run(_add)

    async def update_cart_qty(self, user_id: int, line_id: int, new_qty: int) -> None:
        def _update():
            conn = self._connect()
            cur = conn.execute("SELECT cart_id FROM carts WHERE user_id=?", (user_id,))
            cart = cur.fetchone()
            if not cart:
                return
            cart_id = int(cart["cart_id"])
            if int(new_qty) <= 0:
                conn.execute(
                    "DELETE FROM cart_lines WHERE id=? AND cart_id=?", (line_id, cart_id)
                )
            else:
                conn.execute(
                    "UPDATE cart_lines SET qty=? WHERE id=? AND cart_id=?",
                    (int(new_qty), line_id, cart_id),
                )
            conn.execute(
                "UPDATE carts SET updated_at=strftime('%s','now') WHERE cart_id=?",
                (cart_id,),
            )
            conn.commit()
        await self._run(_update)

    async def remove_cart_line(self, user_id: int, line_id: int) -> None:
        def _remove():
            conn = self._connect()
            cur = conn.execute("SELECT cart_id FROM carts WHERE user_id=?", (user_id,))
            cart = cur.fetchone()
            if not cart:
                return
            cart_id = int(cart["cart_id"])
            conn.execute("DELETE FROM cart_lines WHERE id=? AND cart_id=?", (line_id, cart_id))
            conn.execute(
                "UPDATE carts SET updated_at=strftime('%s','now') WHERE cart_id=?",
                (cart_id,),
            )
            conn.commit()
        await self._run(_remove)

    async def factory_reset(self, *, delete_file: bool = False) -> None:
        """Dangerous: wipe all stored data. If delete_file is True, remove the SQLite file entirely."""
        def _reset():
            if delete_file:
                if self._conn is not None:
                    try:
                        self._conn.close()
                    except Exception:
                        pass
                    finally:
                        self._conn = None
                base = Path(self.path)
                candidates = [base] + [Path(str(base) + suffix) for suffix in ('-wal', '-shm', '-journal')]
                for target in candidates:
                    try:
                        target.unlink()
                    except FileNotFoundError:
                        continue
                    except Exception:
                        pass
                return
            conn = self._connect()
            conn.executescript(
                """
                DELETE FROM order_lines;
                DELETE FROM orders;
                DELETE FROM cart_preset_lines;
                DELETE FROM cart_presets;
                DELETE FROM cart_lines;
                DELETE FROM carts;
                DELETE FROM weekly_totals;
                DELETE FROM characters;
                DELETE FROM user_settings;
                DELETE FROM items;
                DELETE FROM bot_settings;
                VACUUM;
                """
            )
            conn.commit()
        await self._run(_reset)

    async def clear_cart(self, user_id: int) -> None:
        def _clear():
            conn = self._connect()
            cur = conn.execute("SELECT cart_id FROM carts WHERE user_id=?", (user_id,))
            cart = cur.fetchone()
            if not cart:
                return
            cart_id = int(cart["cart_id"])
            conn.execute("DELETE FROM cart_lines WHERE cart_id=?", (cart_id,))
            conn.execute("DELETE FROM carts WHERE cart_id=?", (cart_id,))
            conn.commit()
        await self._run(_clear)

    async def list_cart_presets(self, user_id: int) -> List[Dict[str, Any]]:
        def _list():
            conn = self._connect()
            cur = conn.execute(
                """
                SELECT preset_id, name, character_name, updated_at
                FROM cart_presets
                WHERE user_id=?
                ORDER BY updated_at DESC, preset_id DESC
                """,
                (user_id,),
            )
            return [dict(row) for row in cur.fetchall()]
        return await self._run(_list)

    async def get_cart_preset(self, user_id: int, preset_id: int) -> Optional[Dict[str, Any]]:
        def _get():
            conn = self._connect()
            cur = conn.execute(
                "SELECT * FROM cart_presets WHERE user_id=? AND preset_id=?",
                (user_id, int(preset_id)),
            )
            preset = cur.fetchone()
            if not preset:
                return None
            preset_dict = dict(preset)
            cur_lines = conn.execute(
                """
                SELECT item_id, name, qty, price_cp, purpose
                FROM cart_preset_lines
                WHERE preset_id=?
                ORDER BY id
                """,
                (int(preset_dict["preset_id"]),),
            )
            preset_dict["lines"] = [dict(row) for row in cur_lines.fetchall()]
            return preset_dict
        return await self._run(_get)

    async def create_cart_preset_from_cart(self, user_id: int, name: str, character_name: str) -> int:
        def _create():
            conn = self._connect()
            cur = conn.execute(
                "SELECT cart_id FROM carts WHERE user_id=?",
                (user_id,),
            )
            cart = cur.fetchone()
            if not cart:
                raise ValueError('Your cart is empty.')
            cart_id = int(cart["cart_id"])
            cur_lines = conn.execute(
                """
                SELECT item_id, name, qty, price_cp, purpose
                FROM cart_lines
                WHERE cart_id=?
                ORDER BY id
                """,
                (cart_id,),
            )
            rows = cur_lines.fetchall()
            if not rows:
                raise ValueError('Your cart is empty.')
            preset_name = (name or '').strip() or 'Unnamed'
            preset_character = (character_name or '').strip()
            try:
                conn.execute('BEGIN')
                cur_insert = conn.execute(
                    "INSERT INTO cart_presets(user_id, name, character_name) VALUES(?, ?, ?)",
                    (user_id, preset_name, preset_character),
                )
                preset_id = int(cur_insert.lastrowid)
                payload = [
                    (
                        preset_id,
                        str(row["item_id"]),
                        str(row["name"]),
                        int(row["qty"]),
                        int(row["price_cp"]),
                        str(row["purpose"] or ""),
                    )
                    for row in rows
                ]
                conn.executemany(
                    "INSERT INTO cart_preset_lines(preset_id,item_id,name,qty,price_cp,purpose) VALUES(?,?,?,?,?,?)",
                    payload,
                )
                conn.execute(
                    "UPDATE cart_presets SET updated_at=strftime('%s','now') WHERE preset_id=?",
                    (preset_id,),
                )
                conn.commit()
                return preset_id
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        return await self._run(_create)

    async def create_cart_preset_from_lines(self, user_id: int, name: str, character_name: str, lines: List[Dict[str, Any]]) -> int:
        normalized_lines = []
        for line in lines or []:
            try:
                qty = int(line.get('qty') or 0)
            except Exception:
                qty = 0
            if qty <= 0:
                continue
            try:
                price_cp = int(line.get('price_cp') or 0)
            except Exception:
                price_cp = 0
            normalized_lines.append((str(line.get('item_id') or ''), str(line.get('name') or ''), qty, price_cp, str(line.get('purpose') or '')))
        if not normalized_lines:
            raise ValueError('Preset is empty.')

        def _create():
            conn = self._connect()
            preset_name = (name or '').strip() or 'Unnamed'
            preset_character = (character_name or '').strip()
            try:
                conn.execute('BEGIN')
                cur_insert = conn.execute(
                    "INSERT INTO cart_presets(user_id, name, character_name) VALUES(?, ?, ?)",
                    (user_id, preset_name, preset_character),
                )
                preset_id = int(cur_insert.lastrowid)
                payload = [
                    (
                        preset_id,
                        item_id,
                        item_name,
                        qty,
                        price_cp,
                        purpose,
                    )
                    for (item_id, item_name, qty, price_cp, purpose) in normalized_lines
                ]
                conn.executemany(
                    "INSERT INTO cart_preset_lines(preset_id,item_id,name,qty,price_cp,purpose) VALUES(?,?,?,?,?,?)",
                    payload,
                )
                conn.execute(
                    "UPDATE cart_presets SET updated_at=strftime('%s','now') WHERE preset_id=?",
                    (preset_id,),
                )
                conn.commit()
                return preset_id
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        return await self._run(_create)

    async def rename_cart_preset(self, user_id: int, preset_id: int, new_name: str, character_name: str) -> None:
        def _rename():
            conn = self._connect()
            preset_name = (new_name or '').strip() or 'Unnamed'
            preset_character = (character_name or '').strip()
            cur = conn.execute(
                """
                UPDATE cart_presets
                SET name=?, character_name=?, updated_at=strftime('%s','now')
                WHERE preset_id=? AND user_id=?
                """,
                (preset_name, preset_character, int(preset_id), user_id),
            )
            if cur.rowcount == 0:
                raise ValueError('Preset not found.')
            conn.commit()
        await self._run(_rename)

    async def update_cart_preset_from_cart(self, user_id: int, preset_id: int) -> None:
        def _update():
            conn = self._connect()
            cur_cart = conn.execute(
                "SELECT cart_id FROM carts WHERE user_id=?",
                (user_id,),
            )
            cart = cur_cart.fetchone()
            if not cart:
                raise ValueError('Your cart is empty.')
            cart_id = int(cart["cart_id"])
            cur_lines = conn.execute(
                """
                SELECT item_id, name, qty, price_cp, purpose
                FROM cart_lines
                WHERE cart_id=?
                ORDER BY id
                """,
                (cart_id,),
            )
            rows = cur_lines.fetchall()
            if not rows:
                raise ValueError('Your cart is empty.')
            try:
                conn.execute('BEGIN')
                cur = conn.execute(
                    "UPDATE cart_presets SET updated_at=strftime('%s','now') WHERE preset_id=? AND user_id=?",
                    (int(preset_id), user_id),
                )
                if cur.rowcount == 0:
                    conn.rollback()
                    raise ValueError('Preset not found.')
                conn.execute(
                    "DELETE FROM cart_preset_lines WHERE preset_id=?",
                    (int(preset_id),),
                )
                payload = [
                    (
                        int(preset_id),
                        str(row["item_id"]),
                        str(row["name"]),
                        int(row["qty"]),
                        int(row["price_cp"]),
                        str(row["purpose"] or ""),
                    )
                    for row in rows
                ]
                conn.executemany(
                    "INSERT INTO cart_preset_lines(preset_id,item_id,name,qty,price_cp,purpose) VALUES(?,?,?,?,?,?)",
                    payload,
                )
                conn.commit()
            except ValueError:
                raise
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        await self._run(_update)

    async def delete_cart_preset(self, user_id: int, preset_id: int) -> None:
        def _delete():
            conn = self._connect()
            cur = conn.execute(
                "SELECT 1 FROM cart_presets WHERE preset_id=? AND user_id=?",
                (int(preset_id), user_id),
            )
            if not cur.fetchone():
                return
            try:
                conn.execute('BEGIN')
                conn.execute(
                    "DELETE FROM cart_preset_lines WHERE preset_id=?",
                    (int(preset_id),),
                )
                conn.execute(
                    "DELETE FROM cart_presets WHERE preset_id=? AND user_id=?",
                    (int(preset_id), user_id),
                )
                conn.commit()
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
        await self._run(_delete)

    # removed unused cart_total_cp

    async def create_order_from_cart(self, user_id: int, message_id: int, character_name: str = "") -> Optional[int]:
        def _create():
            conn = self._connect()
            # Ensure there is a cart to convert
            cur = conn.execute("SELECT cart_id FROM carts WHERE user_id=?", (user_id,))
            cart = cur.fetchone()
            if not cart:
                return None
            cart_id = int(cart["cart_id"])

            # If an open order already exists, reuse it and update its message_id.
            cur_existing = conn.execute(
                "SELECT order_id FROM orders WHERE user_id=? AND status='open' ORDER BY created_at LIMIT 1",
                (user_id,),
            )
            existing = cur_existing.fetchone()
            if existing:
                order_id = int(existing["order_id"]) if isinstance(existing, sqlite3.Row) else int(existing[0])
                # Point the open order at the latest ticket message
                conn.execute(
                    "UPDATE orders SET message_id=? WHERE order_id=?",
                    (message_id, order_id),
                )
                # If a character name is provided, update it as well
                if character_name:
                    conn.execute(
                        "UPDATE orders SET character_name=? WHERE order_id=?",
                        (character_name, order_id),
                    )
            else:
                # Create a fresh open order
                cur2 = conn.execute(
                    "INSERT INTO orders(user_id, message_id, status, character_name) VALUES(?, ?, 'open', ?)",
                    (user_id, message_id, character_name or ""),
                )
                order_id = int(cur2.lastrowid)

            # Move cart lines into order_lines
            conn.execute(
                """
                INSERT INTO order_lines(order_id,item_id,name,qty,price_cp,purpose)
                SELECT ?, item_id,name,qty,price_cp,purpose
                FROM cart_lines WHERE cart_id=?
                """,
                (order_id, cart_id),
            )
            # Clear the cart
            conn.execute("DELETE FROM cart_lines WHERE cart_id=?", (cart_id,))
            conn.execute("DELETE FROM carts WHERE cart_id=?", (cart_id,))
            conn.commit()
            return order_id
        return await self._run(_create)

    async def get_open_order_for_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        def _get():
            conn = self._connect()
            cur = conn.execute(
                "SELECT * FROM orders WHERE user_id=? AND status='open' ORDER BY created_at LIMIT 1",
                (user_id,),
            )
            row = cur.fetchone()
            return dict(row) if row else None
        return await self._run(_get)

    async def update_order_character_name(self, order_id: int, new_name: str) -> None:
        def _upd():
            conn = self._connect()
            conn.execute("UPDATE orders SET character_name=? WHERE order_id=?", (new_name or "", int(order_id)))
            conn.commit()
        await self._run(_upd)

    async def set_order_thread(self, order_id: int, thread_channel_id: int, thread_message_id: int) -> None:
        def _set():
            conn = self._connect()
            conn.execute(
                "UPDATE orders SET thread_channel_id=?, thread_message_id=? WHERE order_id=?",
                (int(thread_channel_id), int(thread_message_id), int(order_id)),
            )
            conn.commit()
        await self._run(_set)

    async def get_order_thread(self, order_id: int) -> Dict[str, int]:
        def _get():
            conn = self._connect()
            cur = conn.execute(
                "SELECT thread_channel_id, thread_message_id FROM orders WHERE order_id=?",
                (order_id,),
            )
            row = cur.fetchone()
            if not row:
                return {"thread_channel_id": 0, "thread_message_id": 0}
            return {"thread_channel_id": int(row[0] or 0), "thread_message_id": int(row[1] or 0)}
        return await self._run(_get)

    async def get_receipt_thread_id(self, user_id: int) -> int:
        def _get():
            conn = self._connect()
            cur = conn.execute("SELECT receipt_thread_id FROM user_settings WHERE user_id=?", (user_id,))
            row = cur.fetchone()
            return int(row[0]) if row and row[0] else 0
        return await self._run(_get)

    async def set_receipt_thread_id(self, user_id: int, thread_id: int) -> None:
        def _set():
            conn = self._connect()
            conn.execute(
                "INSERT INTO user_settings(user_id, active_character, receipt_thread_id) VALUES(?, COALESCE((SELECT active_character FROM user_settings WHERE user_id=?), ''), ?)\n                 ON CONFLICT(user_id) DO UPDATE SET receipt_thread_id=excluded.receipt_thread_id",
                (user_id, user_id, int(thread_id)),
            )
            conn.commit()
        await self._run(_set)


    async def list_order_message_refs(self) -> list[dict[str, int]]:
        def _list():
            conn = self._connect()
            cur = conn.execute(
                "SELECT order_id, message_id, thread_channel_id, thread_message_id FROM orders"
            )
            rows = cur.fetchall()
            result: list[dict[str, int]] = []
            for row in rows:
                data = dict(row)
                result.append(
                    {
                        "order_id": int(data.get("order_id") or 0),
                        "message_id": int(data.get("message_id") or 0),
                        "thread_channel_id": int(data.get("thread_channel_id") or 0),
                        "thread_message_id": int(data.get("thread_message_id") or 0),
                    }
                )
            return result
        return await self._run(_list)

    async def list_receipt_thread_ids(self) -> list[int]:
        def _list():
            conn = self._connect()
            cur = conn.execute(
                "SELECT receipt_thread_id FROM user_settings WHERE receipt_thread_id IS NOT NULL AND receipt_thread_id != 0"
            )
            seen: set[int] = set()
            result: list[int] = []
            for row in cur.fetchall():
                try:
                    value = int(row[0])
                except Exception:
                    try:
                        value = int(row["receipt_thread_id"])
                    except Exception:
                        continue
                if value <= 0 or value in seen:
                    continue
                seen.add(value)
                result.append(value)
            return result
        return await self._run(_list)

    # ---------- characters ----------
    async def add_character(self, user_id: int, name: str) -> None:
        def _add():
            conn = self._connect()
            norm = normalize_character_name(name)
            conn.execute(
                "INSERT OR IGNORE INTO characters(user_id, name) VALUES(?, ?)",
                (user_id, norm),
            )
            # If no active character set, set this one
            conn.execute(
                "INSERT INTO user_settings(user_id, active_character) VALUES(?, ?)\n                 ON CONFLICT(user_id) DO UPDATE SET active_character = CASE\n                   WHEN user_settings.active_character = '' THEN excluded.active_character\n                   ELSE user_settings.active_character END",
                (user_id, norm),
            )
            conn.commit()
        await self._run(_add)

    async def list_characters(self, user_id: int) -> List[str]:
        def _list():
            conn = self._connect()
            cur = conn.execute(
                "SELECT name FROM characters WHERE user_id=? ORDER BY name COLLATE NOCASE",
                (user_id,),
            )
            return [r[0] for r in cur.fetchall()]
        return await self._run(_list)

    async def get_active_character(self, user_id: int) -> str:
        def _get():
            conn = self._connect()
            cur = conn.execute(
                "SELECT active_character FROM user_settings WHERE user_id=?",
                (user_id,),
            )
            row = cur.fetchone()
            return str(row[0]) if row and row[0] else ""
        return await self._run(_get)

    async def set_active_character(self, user_id: int, name: str) -> None:
        def _set():
            conn = self._connect()
            raw = str(name).strip()
            cur = conn.execute("SELECT 1 FROM characters WHERE user_id=? AND name=?", (user_id, raw))
            target = raw if cur.fetchone() else normalize_character_name(name)
            # Ensure it exists
            conn.execute(
                "INSERT OR IGNORE INTO characters(user_id, name) VALUES(?, ?)",
                (user_id, target),
            )
            conn.execute(
                "INSERT INTO user_settings(user_id, active_character) VALUES(?, ?)\n                 ON CONFLICT(user_id) DO UPDATE SET active_character=excluded.active_character",
                (user_id, target),
            )
            conn.commit()
        await self._run(_set)

    async def delete_character(self, user_id: int, name: str) -> None:
        def _del():
            conn = self._connect()
            conn.execute("DELETE FROM characters WHERE user_id=? AND name=?", (user_id, name.strip()))
            # If the active character was this one, clear it
            cur = conn.execute("SELECT active_character FROM user_settings WHERE user_id=?", (user_id,))
            row = cur.fetchone()
            if row and str(row[0]) == name.strip():
                conn.execute("UPDATE user_settings SET active_character='' WHERE user_id=?", (user_id,))
            conn.commit()
        await self._run(_del)

    async def rename_character(self, user_id: int, old_name: str, new_name: str) -> None:
        def _rename():
            conn = self._connect()
            old = old_name.strip()
            new = normalize_character_name(new_name)
            if not new:
                return
            # If the target name exists already, just switch active and delete the old
            cur = conn.execute("SELECT 1 FROM characters WHERE user_id=? AND name=?", (user_id, new))
            if cur.fetchone():
                conn.execute("DELETE FROM characters WHERE user_id=? AND name=?", (user_id, old))
            else:
                try:
                    conn.execute("UPDATE characters SET name=? WHERE user_id=? AND name=?", (new, user_id, old))
                except Exception:
                    # Fallback: insert new + delete old if UNIQUE conflict occurs
                    conn.execute("INSERT OR IGNORE INTO characters(user_id,name) VALUES(?,?)", (user_id, new))
                    conn.execute("DELETE FROM characters WHERE user_id=? AND name=?", (user_id, old))
            # Update active if it matched the old name
            cur2 = conn.execute("SELECT active_character FROM user_settings WHERE user_id=?", (user_id,))
            row = cur2.fetchone()
            if row and str(row[0]) == old:
                conn.execute(
                    "INSERT INTO user_settings(user_id, active_character) VALUES(?, ?)\n                     ON CONFLICT(user_id) DO UPDATE SET active_character=excluded.active_character",
                    (user_id, new),
                )
            conn.commit()
        await self._run(_rename)

    # ---------- orders ----------
    async def get_order_by_message(self, message_id: int) -> Optional[Dict[str, Any]]:
        def _fetch():
            conn = self._connect()
            cur = conn.execute("SELECT * FROM orders WHERE message_id=?", (message_id,))
            r = cur.fetchone()
            return dict(r) if r else None
        return await self._run(_fetch)

    async def get_order_by_id(self, order_id: int) -> Optional[Dict[str, Any]]:
        def _fetch():
            conn = self._connect()
            cur = conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,))
            r = cur.fetchone()
            return dict(r) if r else None
        return await self._run(_fetch)

    async def get_lines(self, order_id: int) -> List[Dict[str, Any]]:
        def _fetch():
            conn = self._connect()
            cur = conn.execute("SELECT * FROM order_lines WHERE order_id=? ORDER BY id", (order_id,))
            return [dict(r) for r in cur.fetchall()]
        return await self._run(_fetch)

    # removed unused order_total_cp

    async def close_order(self, order_id: int, status: str) -> None:
        def _update():
            conn = self._connect()
            conn.execute("UPDATE orders SET status=? WHERE order_id=?", (status, order_id))
            conn.commit()
        await self._run(_update)

    async def inc_weekly_totals_for_order(self, order_id: int) -> None:
        """Increment weekly_totals per item for the given order's fulfilled lines."""
        def _inc():
            conn = self._connect()
            # Get user_id for the order
            cur = conn.execute("SELECT user_id FROM orders WHERE order_id=?", (order_id,))
            row = cur.fetchone()
            if not row:
                return
            user_id = int(row[0])
            # Sum quantities per item in order_lines
            cur2 = conn.execute(
                "SELECT item_id, COALESCE(SUM(qty),0) AS total_qty FROM order_lines WHERE order_id=? GROUP BY item_id",
                (order_id,),
            )
            updates = cur2.fetchall()
            if not updates:
                return
            for item_id, total_qty in updates:
                conn.execute(
                    "INSERT INTO weekly_totals(user_id,item_id,qty) VALUES(?,?,?)\n                     ON CONFLICT(user_id,item_id) DO UPDATE SET qty = weekly_totals.qty + excluded.qty",
                    (user_id, str(item_id), int(total_qty or 0)),
                )
            conn.commit()
        await self._run(_inc)

    # ---------- simple settings (key/value) ----------
    async def set_setting(self, key: str, value: str) -> None:
        def _set():
            conn = self._connect()
            conn.execute(
                "INSERT INTO bot_settings(key,value) VALUES(?,?)\n                 ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            conn.commit()
        await self._run(_set)

    async def get_setting(self, key: str) -> str:
        def _get():
            conn = self._connect()
            cur = conn.execute("SELECT value FROM bot_settings WHERE key=?", (key,))
            row = cur.fetchone()
            return str(row[0]) if row else ""
        return await self._run(_get)

    async def get_setting_int(self, key: str) -> int:
        val = await self.get_setting(key)
        try:
            return int(val)
        except Exception:
            return 0

    async def delete_setting(self, key: str) -> None:
        def _delete():
            conn = self._connect()
            conn.execute("DELETE FROM bot_settings WHERE key=?", (key,))
            conn.commit()
        await self._run(_delete)

    async def set_shopkeeper_role_ids(self, role_ids: Iterable[int]) -> None:
        ids = _normalize_int_list(role_ids)
        if ids:
            await self.set_setting("shopkeeper_role_ids", json.dumps(ids))
        else:
            await self.delete_setting("shopkeeper_role_ids")

    async def get_shopkeeper_role_ids(self) -> list[int]:
        raw = await self.get_setting("shopkeeper_role_ids")
        return _parse_int_list(raw)

    async def set_admin_role_ids(self, role_ids: Iterable[int]) -> None:
        ids = _normalize_int_list(role_ids)
        if ids:
            await self.set_setting("admin_role_ids", json.dumps(ids))
        else:
            await self.delete_setting("admin_role_ids")

    async def get_admin_role_ids(self) -> list[int]:
        raw = await self.get_setting("admin_role_ids")
        return _parse_int_list(raw)

    async def set_weekly_reset_schedule(self, weekday: int, hour: int, minute: int) -> None:
        payload = {
            "weekday": max(0, min(6, int(weekday))),
            "hour": max(0, min(23, int(hour))),
            "minute": max(0, min(59, int(minute))),
        }
        await self.set_setting("weekly_reset_schedule", json.dumps(payload))

    async def clear_weekly_reset_schedule(self) -> None:
        await self.delete_setting("weekly_reset_schedule")
        await self.delete_setting("weekly_reset_next")

    async def get_weekly_reset_schedule(self) -> dict[str, int] | None:
        raw = await self.get_setting("weekly_reset_schedule")
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except Exception:
            return None
        try:
            weekday = int(data.get("weekday"))
            hour = int(data.get("hour"))
            minute = int(data.get("minute"))
        except Exception:
            return None
        weekday = max(0, min(6, weekday))
        hour = max(0, min(23, hour))
        minute = max(0, min(59, minute))
        return {"weekday": weekday, "hour": hour, "minute": minute}

    async def set_weekly_reset_next(self, timestamp: int | None) -> None:
        if timestamp is None:
            await self.delete_setting("weekly_reset_next")
        else:
            await self.set_setting("weekly_reset_next", str(int(timestamp)))

    async def get_weekly_reset_next(self) -> int:
        return await self.get_setting_int("weekly_reset_next")

    # ---------- weekly totals ----------
    async def clear_weekly_totals(self) -> None:
        def _clear():
            conn = self._connect()
            conn.execute("DELETE FROM weekly_totals")
            conn.commit()
        await self._run(_clear)

    async def get_weekly_total(self, user_id: int, item_id: str) -> int:
        def _get():
            conn = self._connect()
            cur = conn.execute(
                "SELECT qty FROM weekly_totals WHERE user_id=? AND item_id=?",
                (user_id, item_id),
            )
            row = cur.fetchone()
            return int(row[0]) if row else 0
        return await self._run(_get)

    # Convenience wrappers for well-known settings
    async def set_orders_channel_id(self, channel_id: int) -> None:
        await self.set_setting("orders_channel_id", str(int(channel_id)))

    async def get_orders_channel_id(self) -> int:
        return await self.get_setting_int("orders_channel_id")

    async def set_shop_channel_id(self, channel_id: int) -> None:
        await self.set_setting("shop_channel_id", str(int(channel_id)))

    async def get_shop_channel_id(self) -> int:
        return await self.get_setting_int("shop_channel_id")

    async def set_shop_message_id(self, message_id: int) -> None:
        await self.set_setting("shop_message_id", str(int(message_id)))

    async def get_shop_message_id(self) -> int:
        return await self.get_setting_int("shop_message_id")
