from dataclasses import dataclass, field
from typing import List

@dataclass
class CartItem:
    item_id: str
    name: str
    qty: int
    price_cp: int

@dataclass
class Cart:
    items: List[CartItem] = field(default_factory=list)
    def add(self, item_id: str, name: str, qty: int, price_cp: int):
        self.items.append(CartItem(item_id=item_id, name=name, qty=qty, price_cp=price_cp))
    def total_cp(self) -> int:
        return sum(ci.qty * ci.price_cp for ci in self.items)
