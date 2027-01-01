import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

import pandas as pd

BRAK_W_BAZIE = 'BRAK W BAZIE'
SEPARATOR_NAZW = '|'


def normalize_name(name) -> str:
    """'151 - Booster ' i '151 booster' to ten sam produkt."""
    without_dashes = re.sub(r'\s+[-–]\s+', ' ', str(name))
    return re.sub(r'\s+', ' ', without_dashes).strip().lower()


def clean_ean(value) -> str:
    if pd.isna(value) or BRAK_W_BAZIE in str(value):
        return ''
    return str(value).strip()


@dataclass
class ProductDatabase:
    names: Dict[str, str] = field(default_factory=dict)
    eans: Dict[str, str] = field(default_factory=dict)

    def add(self, ean: str, name: str, other_names: List[str] = ()):
        if ean in self.names:
            raise ValueError(f"EAN {ean} występuje w bazie produktów więcej niż raz")
        self.names[ean] = name
        for known_name in [name, *other_names]:
            key = normalize_name(known_name)
            if self.eans.setdefault(key, ean) != ean:
                raise ValueError(f"Nazwa '{known_name}' ma w bazie dwa EAN-y: {self.eans[key]} i {ean}")

    def find_ean(self, name) -> str:
        return self.eans.get(normalize_name(name), '')

    def resolve_ean(self, name, ean: str) -> str:
        """Uzupełnia brakujący EAN, a wspólny EAN zamienia na wariant (np. 123 -> 123-A) po nazwie."""
        known_ean = self.find_ean(name)
        if known_ean and (not ean or known_ean.startswith(f'{ean}-')):
            return known_ean
        return ean


def load_product_database(path: Path) -> ProductDatabase:
    database = ProductDatabase()
    if not path.exists():
        print(f"  ⚠️  Brak bazy produktów: {path}")
        return database

    for _, row in pd.read_csv(path, dtype=str).fillna('').iterrows():
        ean, name = clean_ean(row['EAN']), row['Nazwa'].strip()
        if not ean or not name:
            continue
        other_names = [n.strip() for n in row.get('Inne nazwy', '').split(SEPARATOR_NAZW) if n.strip()]
        database.add(ean, name, other_names)
    return database


def apply_product_database(data: Dict[str, pd.DataFrame], database: ProductDatabase) -> Dict[str, List[str]]:
    """Uzupełnia brakujące EAN-y po nazwie i zwraca listę problemów do poprawienia."""
    without_ean, new_products, conflicts = {}, {}, {}

    for source, df in data.items():
        if 'Nazwa' not in df.columns:
            continue

        resolved = []
        for _, row in df.iterrows():
            ean = clean_ean(row.get('EAN'))
            if pd.isna(row['Nazwa']) or not str(row['Nazwa']).strip():
                resolved.append(ean or None)
                continue

            name = str(row['Nazwa']).strip()
            expected_ean = database.find_ean(name)
            ean = database.resolve_ean(name, ean)
            if not ean:
                without_ean.setdefault(name, set()).add(source)
            elif expected_ean and expected_ean != ean:
                conflicts.setdefault(f"{name}: jest {ean}, w bazie {expected_ean}", set()).add(source)
            elif ean not in database.names:
                new_products.setdefault(f"{ean},{name}", set()).add(source)
            resolved.append(ean or None)

        df['EAN'] = pd.Series(resolved, index=df.index, dtype=object)

    def describe(problems):
        return [f"{text} ({', '.join(sorted(sources))})" for text, sources in sorted(problems.items())]

    return {
        'Produkty bez EAN — dopisz je do bazy': describe(without_ean),
        'EAN-y spoza bazy — dopisz je do bazy': describe(new_products),
        'EAN niezgodny z nazwą — sprawdź wpis': describe(conflicts),
    }


def print_items(title: str, items: List[str]):
    if items:
        print(f"  ⚠️  {title}:")
        for item in items:
            print(f"      - {item}")


def print_problems(problems: Dict[str, List[str]]):
    for title, items in problems.items():
        print_items(title, items)
    if not any(problems.values()):
        print("  ✓ Wszystkie produkty są w bazie")
