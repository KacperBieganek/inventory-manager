import locale
from pathlib import Path
from typing import Dict

import pandas as pd

try:
    locale.setlocale(locale.LC_ALL, 'pl_PL.UTF-8')
except:
    locale.setlocale(locale.LC_ALL, 'C')


NIEPOPRAWNA_DATA = '1900-01-01'


def parse_pl_number(value):
    """42,00 -> 42.00 (handles regular and non-breaking spaces from Excel exports)"""
    if pd.isna(value):
        return 0.0
    clean = str(value).replace('\xa0', '').replace(' ', '').replace('zł', '').replace('Zł', '')
    clean = clean.replace(',', '.')
    return float(clean)


def parse_pl_date(datestr):
    """DD-MM-YYYY -> YYYY-MM-DD (also handles DD.MM.YYYY for backward compat)"""
    if pd.isna(datestr):
        return NIEPOPRAWNA_DATA
    try:
        parsed = pd.to_datetime(str(datestr).strip(), dayfirst=True, errors='coerce')
        if pd.isna(parsed):
            return NIEPOPRAWNA_DATA
        return parsed.strftime('%Y-%m-%d')
    except:
        return NIEPOPRAWNA_DATA


def _load_produkty_zuzyte(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str)
    if 'Data Transformacji' in df.columns:
        df['Data Transformacji'] = df['Data Transformacji'].apply(parse_pl_date)
    df['Liczba Sztuk'] = pd.to_numeric(df['Liczba Sztuk'], errors='coerce')
    return df


def _load_produkty_powstale(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str)
    if 'Cena Netto' in df.columns:
        df['Cena Netto'] = df['Cena Netto'].apply(parse_pl_number)
    if 'Cena Brutto' in df.columns:
        df['Cena Brutto'] = df['Cena Brutto'].apply(parse_pl_number)
    df['Liczba Sztuk'] = pd.to_numeric(df['Liczba Sztuk'], errors='coerce')
    return df


def _load_transformacje(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str)
    df['Data'] = df['Data'].apply(parse_pl_date)
    df['Liczba Sztuk'] = pd.to_numeric(df['Liczba Sztuk'], errors='coerce')
    return df


def _load_wyjatki(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str)


def _load_marketing(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str)
    df['Ilosc'] = pd.to_numeric(df['Ilosc'], errors='coerce')
    return df


def _load_kwoty_netto(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, dtype=str)
    df['Data'] = df['Data'].apply(parse_pl_date)
    df['Kwota_netto'] = df['Kwota_netto'].apply(parse_pl_number)
    return df


def _empty(columns: list) -> pd.DataFrame:
    return pd.DataFrame(columns=columns)


def load_data(csv_folder: Path) -> Dict[str, pd.DataFrame]:
    data = {}

    # --- Wymagane ---
    for name, filename in [('zakupy', 'zakupy.csv'), ('sprzedaze', 'sprzedaze.csv')]:
        path = csv_folder / filename
        if not path.exists():
            raise FileNotFoundError(f"Brak wymaganego pliku: {path}")
        df = pd.read_csv(path, dtype=str)
        print(f"{name:<15}: {len(df)} wierszy")

        if name == 'zakupy':
            df['Data zakupu'] = df['Data zakupu'].apply(parse_pl_date)
            df['Cena netto'] = df['Cena netto'].apply(parse_pl_number)
            df['Ilość'] = pd.to_numeric(df['Ilość'], errors='coerce')
        elif name == 'sprzedaze':
            df['Data'] = df['Data'].apply(parse_pl_date)
            df['Liczba sztuk'] = pd.to_numeric(df['Liczba sztuk'], errors='coerce')
            if 'Cena netto za sztukę' in df.columns:
                df['Cena netto za sztukę'] = df['Cena netto za sztukę'].apply(parse_pl_number)
            if 'Cena brutto za sztukę' in df.columns:
                df['Cena brutto za sztukę'] = df['Cena brutto za sztukę'].apply(parse_pl_number)
            if 'Suma netto' in df.columns:
                df['Suma netto'] = df['Suma netto'].apply(parse_pl_number)
            if 'VAT %' in df.columns:
                df['VAT %'] = pd.to_numeric(df['VAT %'], errors='coerce')

        data[name] = df

    # --- Opcjonalne ---
    optional = {
        'produkty_zuzyte': ('produkty_zuzyte.csv', _load_produkty_zuzyte,
                            ['ID Operacji', 'Data Transformacji', 'Nazwa', 'EAN', 'Liczba Sztuk']),
        'produkty_powstale': ('produkty_powstale.csv', _load_produkty_powstale,
                              ['ID Operacji (Produkty zużyte)', 'Nazwa', 'EAN', 'Liczba Sztuk']),
        'transformacje': ('transformacje.csv', _load_transformacje,
                          ['Data', 'Nazwa', 'EAN', 'Liczba Sztuk']),
        'wyjatki': ('wyjatki.csv', _load_wyjatki,
                    ['ID Operacji', 'Powód']),
        'marketing': ('marketing.csv', _load_marketing,
                      ['Nazwa', 'Ilosc']),
        'koszty': ('koszty.csv', _load_kwoty_netto,
                   ['Data', 'Kategoria', 'Opis', 'Kwota_netto']),
        'przychody': ('przychody.csv', _load_kwoty_netto,
                      ['Data', 'Opis', 'Kwota_netto']),
    }

    for name, (filename, loader, empty_cols) in optional.items():
        path = csv_folder / filename
        if path.exists():
            df = loader(path)
            print(f"{name:<15}: {len(df)} wierszy")
        else:
            df = _empty(empty_cols)
            print(f"{name:<15}: brak pliku (opcjonalny) — pomijam")
        data[name] = df

    return data
