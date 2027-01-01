"""Przelicza paczki na pudełka i odwrotnie, według receptur z jednym rodzajem zawartości."""

import re
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Dict, List, Tuple

from product_db import ProductDatabase
from recipes import Recipes

NAZWA_PUDELKA = re.compile(r'\b(booster box|display|case)\b', re.IGNORECASE)
MIN_PACZEK_W_PUDELKU = 10

Form = Tuple[str, Fraction]


def is_box(name: str) -> bool:
    return bool(NAZWA_PUDELKA.search(name))


@dataclass
class Boxes:
    contents: Dict[str, Tuple[str, int]] = field(default_factory=dict)

    @classmethod
    def from_recipes(cls, recipes: Recipes, database: ProductDatabase) -> 'Boxes':
        return cls({
            box: (content, int(count))
            for box, items in recipes.items() if len(items) == 1 and is_box(database.names.get(box, ''))
            for content, count in items.items()
        })

    def to_packs(self, ean: str, quantity: Fraction) -> Form:
        while ean in self.contents:
            ean, count = self.contents[ean]
            quantity *= count
        return ean, quantity

    def to_boxes(self, ean: str, quantity: Fraction) -> List[Form]:
        """Wszystkie pudełka, na które dzieli się podana liczba paczek bez reszty."""
        return [(box, quantity / count) for box, (content, count) in self.contents.items()
                if content == ean and (quantity / count).denominator == 1]

    def forms(self, ean: str, quantity: Fraction) -> List[Form]:
        """Ten sam towar zapisany jako paczki albo pudełka."""
        packs = self.to_packs(ean, quantity)
        return list(dict.fromkeys([(ean, quantity), packs, *self.to_boxes(*packs)]))

    def boxes_with_pack_code(self, ean: str, quantity: Fraction) -> List[Form]:
        """Pudełka, które sklep mógł zafakturować z EAN-em pojedynczej paczki."""
        return [(box, quantity) for box, (content, _) in self.contents.items() if content == ean]
