# utils/db.py
import os
import sqlite3
import asyncio
from pathlib import Path
from typing import Iterable, Optional, Dict, Any, List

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

CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_user_open
  ON orders(user_id)
  WHERE status = 'open';

CREATE INDEX IF NOT EXISTS idx_lines_order ON order_lines(order_id);
"""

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
            self._conn.executescript(SCHEMA)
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

    # ---------- orders ----------
    async def get_open_order_for_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        def _fetch():
            conn = self._connect()
            cur = conn.execute("SELECT * FROM orders WHERE user_id=? AND status='open' LIMIT 1", (user_id,))
            r = cur.fetchone()
            return dict(r) if r else None
        return await self._run(_fetch)

<<<<<<< ours
<<<<<<< ours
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

    async def cart_total_cp(self, user_id: int) -> int:
        def _sum():
            conn = self._connect()
            cur = conn.execute(
                """
                SELECT COALESCE(SUM(qty*price_cp),0) AS total
                FROM cart_lines
                WHERE cart_id = (SELECT cart_id FROM carts WHERE user_id=?)
                """,
                (user_id,),
            )
            return int(cur.fetchone()["total"])
        return await self._run(_sum)

=======
    async def user_item_pending_qty(self, user_id: int, item_id: str) -> int:
        """Return total quantity of an item in the user's cart plus open orders."""
        def _sum():
=======
    async def create_order(self, user_id: int, message_id: int) -> int:
        def _insert():
>>>>>>> theirs
            conn = self._connect()
            cur = conn.execute("INSERT INTO orders(user_id, message_id, status) VALUES(?, ?, 'open')",
                               (user_id, message_id))
            conn.commit()
            return cur.lastrowid
        return await self._run(_insert)

<<<<<<< ours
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

    async def cart_total_cp(self, user_id: int) -> int:
        def _sum():
            conn = self._connect()
            cur = conn.execute(
                """
                SELECT COALESCE(SUM(qty*price_cp),0) AS total
                FROM cart_lines
                WHERE cart_id = (SELECT cart_id FROM carts WHERE user_id=?)
                """,
                (user_id,),
            )
            return int(cur.fetchone()["total"])
        return await self._run(_sum)

>>>>>>> theirs
    async def create_order_from_cart(self, user_id: int, message_id: int) -> Optional[int]:
        def _create():
            conn = self._connect()
            cur = conn.execute("SELECT cart_id FROM carts WHERE user_id=?", (user_id,))
            cart = cur.fetchone()
            if not cart:
                return None
            cart_id = int(cart["cart_id"])
            cur2 = conn.execute(
                "INSERT INTO orders(user_id, message_id, status) VALUES(?, ?, 'open')",
                (user_id, message_id),
            )
            order_id = int(cur2.lastrowid)
            conn.execute(
                """
                INSERT INTO order_lines(order_id,item_id,name,qty,price_cp,purpose)
                SELECT ?, item_id,name,qty,price_cp,purpose
                FROM cart_lines WHERE cart_id=?
                """,
                (order_id, cart_id),
            )
            conn.execute("DELETE FROM cart_lines WHERE cart_id=?", (cart_id,))
            conn.execute("DELETE FROM carts WHERE cart_id=?", (cart_id,))
            conn.commit()
            return order_id
        return await self._run(_create)

    # ---------- orders ----------
=======
>>>>>>> theirs
    async def get_order_by_message(self, message_id: int) -> Optional[Dict[str, Any]]:
        def _fetch():
            conn = self._connect()
            cur = conn.execute("SELECT * FROM orders WHERE message_id=?", (message_id,))
            r = cur.fetchone()
            return dict(r) if r else None
        return await self._run(_fetch)

    async def add_line(self, order_id: int, item_id: str, name: str, qty: int, price_cp: int, purpose: str = "") -> int:
        def _insert():
            conn = self._connect()
            cur = conn.execute(
                "INSERT INTO order_lines(order_id,item_id,name,qty,price_cp,purpose) VALUES(?,?,?,?,?,?)",
                (order_id, item_id, name, int(qty), int(price_cp), purpose or "")
            )
            conn.commit()
            return cur.lastrowid
        return await self._run(_insert)

    async def get_lines(self, order_id: int) -> List[Dict[str, Any]]:
        def _fetch():
            conn = self._connect()
            cur = conn.execute("SELECT * FROM order_lines WHERE order_id=? ORDER BY id", (order_id,))
            return [dict(r) for r in cur.fetchall()]
        return await self._run(_fetch)

    async def order_total_cp(self, order_id: int) -> int:
        def _sum():
            conn = self._connect()
            cur = conn.execute("SELECT COALESCE(SUM(qty*price_cp),0) AS total FROM order_lines WHERE order_id=?", (order_id,))
            return int(cur.fetchone()["total"])
        return await self._run(_sum)

    async def close_order(self, order_id: int, status: str) -> None:
        def _update():
            conn = self._connect()
            conn.execute("UPDATE orders SET status=? WHERE order_id=?", (status, order_id))
            conn.commit()
        await self._run(_update)
