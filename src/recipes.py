from pathlib import Path
from typing import Dict, List, Tuple

import pandas as pd

from data_loader import NIEPOPRAWNA_DATA
from product_db import ProductDatabase, clean_ean

Recipes = Dict[str, Dict[str, float]]


def load_recipes(path: Path, database: ProductDatabase) -> Recipes:
    """Wczytuje receptury: EAN produktu -> {EAN zawartości: ilość na sztukę}."""
    recipes: Recipes = {}
    if not path.exists():
        print(f"  ⚠️  Brak pliku receptur: {path}")
        return recipes

    for line, row in enumerate(pd.read_csv(path, dtype=str).fillna('').to_dict('records'), start=2):
        if not any(value.strip() for value in row.values()):
            continue
        product = clean_ean(row['EAN produktu']) or database.find_ean(row['Produkt'])
        content = clean_ean(row['EAN zawartości']) or database.find_ean(row['Zawartość'])
        quantity = pd.to_numeric(row['Ilość'], errors='coerce')

        if not product or not content:
            raise ValueError(f"{path.name}, wiersz {line}: produktu nie ma w bazie i brakuje EAN-u")
        if not quantity > 0:
            raise ValueError(f"{path.name}, wiersz {line}: niepoprawna ilość '{row['Ilość']}'")
        if content in recipes.setdefault(product, {}):
            raise ValueError(f"{path.name}, wiersz {line}: ta zawartość jest już w recepturze")
        recipes[product][content] = float(quantity)
    return recipes


def _powstale_id_column(powstale_df: pd.DataFrame) -> str:
    long_name = 'ID Operacji (Produkty zużyte)'
    return long_name if long_name in powstale_df.columns else 'ID Operacji'


def check_against_recipes(data: Dict[str, pd.DataFrame], recipes: Recipes,
                          database: ProductDatabase) -> Tuple[List[str], List[str]]:
    """Porównuje ręczne transformacje z recepturami. Zwraca różnice i ID zaakceptowane w wyjatki.csv."""
    zuzyte, powstale = data['produkty_zuzyte'], data['produkty_powstale']
    contents_by_id = dict(list(powstale.groupby(_powstale_id_column(powstale))))
    exceptions = set(data['wyjatki']['ID Operacji'].dropna().str.strip())
    problems, accepted = [], []

    for operation_id, used in zuzyte.groupby('ID Operacji', sort=False):
        product = used['EAN'].iloc[0]
        if used['EAN'].nunique(dropna=False) != 1 or product not in recipes or operation_id not in contents_by_id:
            continue

        opened = used['Liczba Sztuk'].sum()
        actual = contents_by_id[operation_id].groupby('EAN')['Liczba Sztuk'].sum().to_dict()
        expected = {ean: quantity * opened for ean, quantity in recipes[product].items()}
        # Brak wspólnych produktów oznacza wymianę towaru, a nie otwarcie.
        if not actual.keys() & expected.keys():
            continue

        differences = [
            f"{database.names.get(ean, ean)}: jest {actual.get(ean, 0):g}, powinno być {expected.get(ean, 0):g}"
            for ean in dict.fromkeys([*expected, *actual])
            if abs(actual.get(ean, 0) - expected.get(ean, 0)) > 1e-9
        ]
        if differences and operation_id in exceptions:
            accepted.append(operation_id)
        elif differences:
            name = str(used['Nazwa'].iloc[0]).strip()
            problems.append(f"ID {operation_id}, {opened:g}x {name} — {'; '.join(differences)}")
    return problems, accepted


def expand_openings(data: Dict[str, pd.DataFrame], recipes: Recipes,
                    database: ProductDatabase) -> Tuple[int, List[str]]:
    """Zamienia wiersze transformacje.csv na produkty zużyte i powstałe."""
    used_rows, created_rows, problems = [], [], []
    id_column = _powstale_id_column(data['produkty_powstale'])

    for line, row in enumerate(data['transformacje'].to_dict('records'), start=2):
        if pd.isna(row['Nazwa']) and pd.isna(row['EAN']):
            continue
        name = database.names.get(row['EAN'], str(row['Nazwa']).strip())
        label = f"wiersz {line}, {name}"

        if row['Data'] == NIEPOPRAWNA_DATA:
            problems.append(f"{label}: niepoprawna data")
        elif not row['Liczba Sztuk'] > 0:
            problems.append(f"{label}: niepoprawna liczba sztuk")
        elif row['EAN'] not in recipes:
            problems.append(f"{label}: brak receptury")
        else:
            operation_id = f"T{line}"
            used_rows.append({'ID Operacji': operation_id, 'Data Transformacji': row['Data'], 'Nazwa': name,
                              'EAN': row['EAN'], 'Liczba Sztuk': row['Liczba Sztuk']})
            created_rows += [
                {id_column: operation_id, 'Nazwa': database.names.get(ean, ean), 'EAN': ean,
                 'Liczba Sztuk': quantity * row['Liczba Sztuk']}
                for ean, quantity in recipes[row['EAN']].items()
            ]

    for key, rows in [('produkty_zuzyte', used_rows), ('produkty_powstale', created_rows)]:
        if rows:
            frames = [df for df in (data[key], pd.DataFrame(rows)) if not df.empty]
            data[key] = pd.concat(frames, ignore_index=True)
    return len(used_rows), problems
