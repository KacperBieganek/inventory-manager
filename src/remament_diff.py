"""Porównuje stan magazynu z FIFO z fizycznym spisem (<rok>/spis_calosc.csv)."""
import sys
from pathlib import Path

import pandas as pd

from data_loader import parse_pl_number
from product_db import ProductDatabase, clean_ean, load_product_database, normalize_name

KOLUMNY = ['EAN', 'Nazwa', 'Ilosc_podsumowanie', 'Ilosc_spis', 'Roznica', 'Wartosc_roznicy', 'Status']


def product_key(name, ean, database: ProductDatabase) -> str:
    known_ean = database.find_ean(name) or clean_ean(ean)
    # FIFO wpisuje nazwę w kolumnie EAN, gdy produkt nie ma EAN-u.
    if not known_ean or normalize_name(known_ean) == normalize_name(name):
        return normalize_name(name)
    return known_ean


def summarize_stock(stock_df: pd.DataFrame, database: ProductDatabase) -> pd.DataFrame:
    df = stock_df.copy()
    df['klucz'] = [product_key(name, ean, database) for name, ean in zip(df['Produkt'], df['EAN'])]
    for column in ('Ilosc_pozostala', 'Cena_zakupu'):
        df[column] = pd.to_numeric(df[column])

    in_stock = df[df['Ilosc_pozostala'] > 0].assign(wartosc=lambda d: d['Ilosc_pozostala'] * d['Cena_zakupu'])
    totals = in_stock.groupby('klucz')[['wartosc', 'Ilosc_pozostala']].sum()

    summary = df.groupby('klucz').agg(Nazwa_fifo=('Produkt', 'last'), Ilosc_podsumowanie=('Ilosc_pozostala', 'sum'))
    summary['koszt_szt'] = totals['wartosc'] / totals['Ilosc_pozostala']
    return summary


def summarize_count(count_df: pd.DataFrame, database: ProductDatabase) -> pd.DataFrame:
    """Sumuje spis po produkcie. Wiersze bez ilości są traktowane jako niepoliczone."""
    df = count_df.dropna(subset=['Nazwa', 'Ilosc']).copy()
    eans = df['EAN'] if 'EAN' in df.columns else [None] * len(df)
    df['klucz'] = [product_key(name, ean, database) for name, ean in zip(df['Nazwa'], eans)]
    df['Ilosc'] = df['Ilosc'].apply(parse_pl_number)
    return df.groupby('klucz').agg(Nazwa_spis=('Nazwa', 'first'), Ilosc_spis=('Ilosc', 'sum'))


def compare(stock_df: pd.DataFrame, count_df: pd.DataFrame, database: ProductDatabase) -> pd.DataFrame:
    merged = summarize_stock(stock_df, database).join(summarize_count(count_df, database), how='outer')
    names = pd.Series(merged.index.map(database.names.get), index=merged.index, dtype=object)
    merged['Nazwa'] = names.fillna(merged['Nazwa_fifo']).fillna(merged['Nazwa_spis'])
    merged['EAN'] = [key if key in database.names else '' for key in merged.index]

    not_counted = merged['Ilosc_spis'].isna()
    unknown = merged['Ilosc_podsumowanie'].isna()
    merged[['Ilosc_podsumowanie', 'Ilosc_spis']] = merged[['Ilosc_podsumowanie', 'Ilosc_spis']].fillna(0.0)
    merged['Roznica'] = (merged['Ilosc_spis'] - merged['Ilosc_podsumowanie']).round(2)
    merged['Wartosc_roznicy'] = (merged['Roznica'] * merged['koszt_szt'].fillna(0.0)).round(2)

    merged['Status'] = 'OK'
    merged.loc[merged['Roznica'] < 0, 'Status'] = 'za mało'
    merged.loc[merged['Roznica'] > 0, 'Status'] = 'za dużo'
    merged.loc[unknown & (merged['Roznica'] != 0), 'Status'] = 'brak w systemie'
    merged.loc[not_counted, 'Status'] = 'nie policzono'

    differences = merged[(merged['Roznica'] != 0) | (not_counted & (merged['Ilosc_podsumowanie'] != 0))]
    order = {'za mało': 0, 'za dużo': 1, 'brak w systemie': 2, 'nie policzono': 3}
    return (differences.assign(kolejnosc=differences['Status'].map(order))
            .sort_values(['kolejnosc', 'Roznica', 'Nazwa'])[KOLUMNY].reset_index(drop=True))


def outdated_inputs(year_folder: Path, stock_path: Path) -> list:
    """Pliki wejściowe zmienione po ostatnim uruchomieniu main.py."""
    inputs = [p for p in year_folder.glob('*.csv') if p.name != 'spis_calosc.csv']
    inputs += (year_folder.parent / 'baza').glob('*.csv')
    return sorted(p.name for p in inputs if p.stat().st_mtime > stock_path.stat().st_mtime)


def main(year: str):
    project_root = Path(__file__).resolve().parent.parent
    year_folder = project_root / year
    stock_path = year_folder / 'podsumowanie' / 'remanent_fifo_szczegolowy.csv'
    count_path = year_folder / 'spis_calosc.csv'
    for path in (stock_path, count_path):
        if not path.exists():
            sys.exit(f"❌ Brak pliku: {path}")

    outdated = outdated_inputs(year_folder, stock_path)
    if outdated:
        print(f"⚠️  Raport jest starszy niż: {', '.join(outdated)}. Najpierw uruchom: main.py {year}")

    database = load_product_database(project_root / 'baza' / 'baza_produktow.csv')
    diff = compare(pd.read_csv(stock_path, dtype=str), pd.read_csv(count_path, dtype=str), database)
    output_path = stock_path.parent / f'remanent_diff_{year}.csv'
    diff.to_csv(output_path, index=False)

    print(f"Różnice {year}: {len(diff)} produktów → {output_path.relative_to(project_root)}")
    for status, group in diff.groupby('Status', sort=False):
        print(f"\n{status.upper()}: {len(group)} produktów, {group['Wartosc_roznicy'].sum():+,.2f} PLN")
        print(group[['Nazwa', 'Ilosc_podsumowanie', 'Ilosc_spis', 'Roznica', 'Wartosc_roznicy']].to_string(index=False))


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].isdigit():
        sys.exit("Użycie: uv run python src/remament_diff.py <rok>")
    main(sys.argv[1])
