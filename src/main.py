#!/usr/bin/env python3
"""Główny silnik FIFO magazynu Pokémon TCG."""

import sys
from pathlib import Path

import pandas as pd

from fifo_engine import InventoryFIFO
from data_loader import load_data
from product_db import ProductDatabase, load_product_database, apply_product_database, print_items, print_problems
from recipes import load_recipes, check_against_recipes, expand_openings
from processors import process_purchases, process_transformations, process_sales, process_marketing, build_price_map
from reporter import generate_reports

# Stawka ryczałtu od przychodów ewidencjonowanych (od kwoty netto przychodu ze sprzedaży)
RYCZALT_STAWKA = 0.03


def safe_print_sample(df, name):
    """Bezpieczne wyświetlanie próbek."""
    print(f"{name.upper()}:")
    available_cols = [col for col in ['EAN', 'Nazwa'] if col in df.columns]
    if not available_cols:
        available_cols = df.columns[:2].tolist()
    try:
        print(df[available_cols].head(2).to_string(index=False))
    except:
        print(df.head(2).to_string(index=False))
    print()


def load_previous_stock(inv: InventoryFIFO, prev_year_folder: Path, database: ProductDatabase):
    """
    Wczytuje remanent końcowy poprzedniego roku (remanent_fifo_szczegolowy.csv)
    i dodaje każdą partię do kolejek FIFO jako punkt startowy.
    """
    remanent_path = prev_year_folder / 'podsumowanie' / 'remanent_fifo_szczegolowy.csv'
    if not remanent_path.exists():
        print(f"  Brak remanentu z poprzedniego roku: {remanent_path}")
        return

    df = pd.read_csv(remanent_path, dtype=str)
    df['Ilosc_pozostala'] = pd.to_numeric(df['Ilosc_pozostala'], errors='coerce')
    df['Cena_zakupu'] = pd.to_numeric(df['Cena_zakupu'], errors='coerce')

    loaded = 0
    for _, row in df.iterrows():
        ean = str(row.get('EAN', '')).strip()
        product_name = str(row.get('Produkt', '')).strip()
        date = str(row.get('Data_zakupu', 'poprzedni_rok')).strip()
        qty = float(row['Ilosc_pozostala'])
        price = float(row['Cena_zakupu'])

        if ean == 'nan':
            ean = ''
        ean = database.resolve_ean(product_name, ean) or product_name

        if qty > 0 and product_name:
            inv.add_purchase(ean, product_name, date, qty, price)
            loaded += 1

    print(f"  Wczytano {loaded} partii z poprzedniego roku ({remanent_path})")


def load_previous_purchase_costs(project_root: Path, current_year: str) -> float:
    """Sumuje koszty zakupów ze wszystkich poprzednich lat z plików koszty_zakupow.csv."""
    total = 0.0
    year = int(current_year) - 1
    while True:
        cost_file = project_root / str(year) / 'podsumowanie' / 'koszty_zakupow.csv'
        if not cost_file.exists():
            break
        df = pd.read_csv(cost_file)
        total += float(df['Koszt_zakupow_netto'].iloc[0])
        print(f"  Wczytano koszt zakupów {year}: {df['Koszt_zakupow_netto'].iloc[0]:,.2f} PLN")
        year -= 1
    return round(total, 2)


def save_purchase_cost_summary(koszt_biezacego_roku: float, summary_folder: Path):
    """Zapisuje koszt zakupów bieżącego roku do pliku dla przyszłych lat."""
    df = pd.DataFrame([{'Koszt_zakupow_netto': koszt_biezacego_roku}])
    df.to_csv(summary_folder / 'koszty_zakupow.csv', index=False)
    print(f"✓ Koszt zakupów: {koszt_biezacego_roku:,.2f} PLN → koszty_zakupow.csv")


def save_console_summary(report: dict, lacznie_zakupiono: float, summary_folder: Path, csv_year: str,
                         koszty_dodatkowe: float = 0.0, koszty_df: pd.DataFrame = None):
    """Zapisuje podsumowanie finansowe i remanent do pliku tekstowego."""
    import io
    saleslog = report['saleslog']
    sprzedaz_rows = [r for r in saleslog if r.get('Typ') != 'marketing']
    marketing_rows = [r for r in saleslog if r.get('Typ') == 'marketing']

    przychod_total = sum(r.get('Przychod_netto', 0) for r in sprzedaz_rows)
    koszt_sprzedanych = sum(r.get('Koszt_FIFO_netto', 0) for r in sprzedaz_rows)
    koszt_marketingu = sum(r.get('Koszt_FIFO_netto', 0) for r in marketing_rows)
    koszt_total = koszt_sprzedanych + koszt_marketingu
    zysk_netto = przychod_total - koszt_total
    marza_pct = round(zysk_netto / przychod_total * 100, 2) if przychod_total > 0 else 0.0
    narzut_pct = round(zysk_netto / koszt_total * 100, 2) if koszt_total > 0 else 0.0
    wartosc_magazynu = report['total_value_netto']

    ryczalt = round(przychod_total * RYCZALT_STAWKA, 2)
    zysk_po_opodatkowaniu = zysk_netto - ryczalt
    zysk_rzeczywisty = zysk_po_opodatkowaniu - koszty_dodatkowe

    lines = []
    lines.append(f"PODSUMOWANIE ROKU {csv_year}")
    lines.append("=" * 60)
    lines.append(f"  Łączna wartość zakupów (koszt):    {lacznie_zakupiono:>12,.2f} PLN")
    lines.append(f"  ──────────────────────────────────────────────────")
    lines.append(f"  Przychód netto (sprzedaż):         {przychod_total:>12,.2f} PLN")
    lines.append(f"  Koszt własny sprzedanych:           {koszt_sprzedanych:>12,.2f} PLN")
    lines.append(f"  Koszt marketingu:                   {koszt_marketingu:>12,.2f} PLN")
    lines.append(f"  Łączny koszt:                       {koszt_total:>12,.2f} PLN")
    lines.append(f"  ──────────────────────────────────────────────────")
    lines.append(f"  Zysk netto:                         {zysk_netto:>+12,.2f} PLN")
    lines.append(f"  Marża (od przychodu):               {marza_pct:>11,.2f}%")
    lines.append(f"  Narzut (od kosztu):                 {narzut_pct:>11,.2f}%")
    lines.append(f"  ──────────────────────────────────────────────────")
    lines.append(f"  Ryczałt ({RYCZALT_STAWKA*100:.0f}% od przychodu netto):     {ryczalt:>12,.2f} PLN")
    lines.append(f"  Zysk po opodatkowaniu:              {zysk_po_opodatkowaniu:>+12,.2f} PLN")
    lines.append(f"  ──────────────────────────────────────────────────")
    lines.append(f"  Koszty dodatkowe (wysyłka i inne):  {koszty_dodatkowe:>12,.2f} PLN")
    if koszty_df is not None and not koszty_df.empty:
        kat_summary = koszty_df.groupby('Kategoria')['Kwota_netto'].sum().round(2).sort_values(ascending=False)
        for kategoria, kwota in kat_summary.items():
            lines.append(f"    - {kategoria:<32} {kwota:>10,.2f} PLN")
    lines.append(f"  Zysk rzeczywisty (po wszystkich kosztach): {zysk_rzeczywisty:>+12,.2f} PLN")
    lines.append(f"  ──────────────────────────────────────────────────")
    lines.append(f"  Wartość magazynu (pozostały towar): {wartosc_magazynu:>12,.2f} PLN")
    lines.append(f"  Wynik łączny (zysk rzeczywisty + magazyn): {zysk_rzeczywisty + wartosc_magazynu:>+12,.2f} PLN")
    lines.append("")
    lines.append("REMANENT FIFO")
    lines.append("=" * 60)
    lines.append(f"  Partii pozostałych: {len(report['stock'])}")
    lines.append(f"  Wartość magazynowa: {wartosc_magazynu:,.2f} PLN")
    lines.append("")
    lines.append("TOP 10 NAJDROŻSZYCH PARTII:")
    top_parties = sorted(report['stock'], key=lambda x: x['Wartosc_netto'], reverse=True)[:10]
    for party in top_parties:
        lines.append(f"  {party['Produkt'][:40]:<40} | {party['Data_zakupu']:>10} | {party['Ilosc_pozostala']:>6.0f} x {party['Cena_zakupu']:>7.2f} = {party['Wartosc_netto']:>8.2f}")

    output_path = summary_folder / f'podsumowanie_{csv_year}.txt'
    with open(output_path, 'w', encoding='utf-8') as f:
        f.write("\n".join(lines))
    print(f"✓ Podsumowanie roku → podsumowanie_{csv_year}.txt")


def save_koszty_summary(koszty_df: pd.DataFrame, summary_folder: Path) -> float:
    """Zapisuje podsumowanie kosztów dodatkowych (niezwiązanych z towarem) pogrupowane po kategorii."""
    if koszty_df.empty:
        print("  Brak danych w koszty.csv")
        return 0.0

    summary = koszty_df.groupby('Kategoria')['Kwota_netto'].sum().round(2).reset_index()
    summary = summary.sort_values('Kwota_netto', ascending=False)
    summary.to_csv(summary_folder / 'koszty_dodatkowe_podsumowanie.csv', index=False)

    total = round(koszty_df['Kwota_netto'].sum(), 2)
    print(f"✓ Koszty dodatkowe: {len(koszty_df)} pozycji, razem {total:,.2f} PLN → koszty_dodatkowe_podsumowanie.csv")
    return total


def print_financial_summary(report: dict, lacznie_zakupiono: float = 0.0, koszty_dodatkowe: float = 0.0, koszty_df: pd.DataFrame = None):
    saleslog = report['saleslog']
    sprzedaz_rows = [r for r in saleslog if r.get('Typ') != 'marketing']
    marketing_rows = [r for r in saleslog if r.get('Typ') == 'marketing']

    przychod_total = sum(r.get('Przychod_netto', 0) for r in sprzedaz_rows)
    koszt_sprzedanych = sum(r.get('Koszt_FIFO_netto', 0) for r in sprzedaz_rows)
    koszt_marketingu = sum(r.get('Koszt_FIFO_netto', 0) for r in marketing_rows)
    koszt_total = koszt_sprzedanych + koszt_marketingu
    zysk_netto = przychod_total - koszt_total
    marza_pct = round(zysk_netto / przychod_total * 100, 2) if przychod_total > 0 else 0.0
    narzut_pct = round(zysk_netto / koszt_total * 100, 2) if koszt_total > 0 else 0.0
    wartosc_magazynu = report['total_value_netto']

    # Ryczałt liczony od przychodu netto ze sprzedaży (VAT nie wchodzi do podstawy)
    ryczalt = round(przychod_total * RYCZALT_STAWKA, 2)
    zysk_po_opodatkowaniu = zysk_netto - ryczalt
    zysk_rzeczywisty = zysk_po_opodatkowaniu - koszty_dodatkowe

    print("\n" + "=" * 60)
    print("PODSUMOWANIE FINANSOWE")
    print("=" * 60)
    print(f"  Łączna wartość zakupów (koszt):    {lacznie_zakupiono:>12,.2f} PLN")
    print(f"  ──────────────────────────────────────────────────")
    print(f"  Przychód netto (sprzedaż):         {przychod_total:>12,.2f} PLN")
    print(f"  Koszt własny sprzedanych:           {koszt_sprzedanych:>12,.2f} PLN")
    print(f"  Koszt marketingu:                   {koszt_marketingu:>12,.2f} PLN")
    print(f"  Łączny koszt:                       {koszt_total:>12,.2f} PLN")
    print(f"  ──────────────────────────────────────────────────")
    print(f"  Zysk netto:                         {zysk_netto:>+12,.2f} PLN")
    print(f"  Marża (od przychodu):               {marza_pct:>11,.2f}%")
    print(f"  Narzut (od kosztu):                 {narzut_pct:>11,.2f}%")
    print(f"  ──────────────────────────────────────────────────")
    print(f"  Ryczałt ({RYCZALT_STAWKA*100:.0f}% od przychodu netto):     {ryczalt:>12,.2f} PLN")
    print(f"  Zysk po opodatkowaniu:              {zysk_po_opodatkowaniu:>+12,.2f} PLN")
    print(f"  ──────────────────────────────────────────────────")
    print(f"  Koszty dodatkowe (wysyłka i inne):  {koszty_dodatkowe:>12,.2f} PLN")
    if koszty_df is not None and not koszty_df.empty:
        for _, row in koszty_df.groupby('Kategoria')['Kwota_netto'].sum().round(2).sort_values(ascending=False).items():
            pass
        kat_summary = koszty_df.groupby('Kategoria')['Kwota_netto'].sum().round(2).sort_values(ascending=False)
        for kategoria, kwota in kat_summary.items():
            print(f"    - {kategoria:<32} {kwota:>10,.2f} PLN")
    print(f"  Zysk rzeczywisty (po wszystkich kosztach): {zysk_rzeczywisty:>+12,.2f} PLN")
    print(f"  ──────────────────────────────────────────────────")
    print(f"  Wartość magazynu (pozostały towar): {wartosc_magazynu:>12,.2f} PLN")
    print(f"  Wynik łączny (zysk rzeczywisty + magazyn): {zysk_rzeczywisty + wartosc_magazynu:>+12,.2f} PLN")


def main(csv_year: str = "2026"):
    print("=" * 50)
    print("FIFO Magazyn Pokémon TCG")
    print("=" * 50)

    project_root = Path(__file__).parent.parent
    csv_folder = project_root / csv_year

    print(f"Folder CSV: {csv_folder.absolute()}")

    if not csv_folder.exists():
        raise FileNotFoundError(f"Brak folderu z danymi: {csv_folder}")

    summary_folder = csv_folder / "podsumowanie"
    summary_folder.mkdir(exist_ok=True)
    print(f"Folder WYNIKI: {summary_folder.absolute()}")

    data = load_data(csv_folder)

    print("\nBAZA PRODUKTÓW:")
    database = load_product_database(project_root / 'baza' / 'baza_produktow.csv')
    print_problems(apply_product_database(data, database))

    print("\nRECEPTURY:")
    recipes = load_recipes(project_root / 'baza' / 'receptury.csv', database)
    mismatches, accepted = check_against_recipes(data, recipes, database)
    opened, skipped_openings = expand_openings(data, recipes, database)
    print(f"  {len(recipes)} receptur, {opened} otwarć z transformacje.csv")
    if accepted:
        print(f"  ✓ Zaakceptowane wyjątki (wyjatki.csv): ID {', '.join(accepted)}")
    print_items('Otwarcia POMINIĘTE — popraw transformacje.csv lub receptury.csv', skipped_openings)
    print_items('Zawartość niezgodna z recepturą — sprawdź wpis', mismatches)

    print("\nPRÓBKI DANYCH:")
    safe_print_sample(data['zakupy'], "ZAKUPY")
    safe_print_sample(data['sprzedaze'], "SPRZEDAŻE")
    safe_print_sample(data['produkty_zuzyte'], "ZUŻYTE")
    safe_print_sample(data['produkty_powstale'], "POWSTAŁE")

    inv = InventoryFIFO()

    prev_year = str(int(csv_year) - 1)
    prev_year_folder = project_root / prev_year
    print(f"\n0a. REMANENT Z POPRZEDNIEGO ROKU ({prev_year})...")
    if prev_year_folder.exists():
        load_previous_stock(inv, prev_year_folder, database)
    else:
        print(f"  Brak folderu poprzedniego roku: {prev_year_folder}")

    print(f"\n0b. MAPA CEN (ze sprzedaży — tylko odczyt)...")
    price_map = build_price_map(data['sprzedaze'])

    print("\n1. ZAKUPY...")
    process_purchases(inv, data['zakupy'])

    # Koszt zakupów bieżącego roku — suma z pliku zakupy.csv
    zakupy_df = data['zakupy']
    qty_col = next((c for c in zakupy_df.columns if 'ilo' in c.lower()), 'Ilość')
    cena_col = next((c for c in zakupy_df.columns if 'cena netto' in c.lower()), 'Cena netto')
    koszt_biezacego_roku = round((zakupy_df[cena_col] * zakupy_df[qty_col].apply(pd.to_numeric, errors='coerce')).sum(), 2)

    # Wczytaj koszty zakupów z poprzednich lat
    koszt_poprzednich_lat = load_previous_purchase_costs(project_root, csv_year)
    lacznie_zakupiono = round(koszt_poprzednich_lat + koszt_biezacego_roku, 2)

    print("\n2. TRANSFORMACJE...")
    process_transformations(inv, data['produkty_zuzyte'], data['produkty_powstale'], price_map=price_map)

    print("\n3. SPRZEDAŻ...")
    process_sales(inv, data['sprzedaze'])

    print("\n4. MARKETING...")
    if 'marketing' in data:
        process_marketing(inv, data['marketing'])
    else:
        print("  Brak pliku marketing.csv")

    print("\n5. KOSZTY DODATKOWE (wysyłka i inne)...")
    koszty_dodatkowe = save_koszty_summary(data['koszty'], summary_folder)

    report = inv.get_stock_report()

    print_financial_summary(report, lacznie_zakupiono, koszty_dodatkowe, data['koszty'])

    print("\n" + "=" * 60)
    print("REMANENT FIFO")
    print("=" * 60)
    print(f"PARTII POZOSTAŁYCH: {len(report['stock'])}")
    print(f"WARTOŚĆ MAGAZYNOWA: {report['total_value_netto']:,.2f} PLN")

    generate_reports(report, summary_folder)
    save_purchase_cost_summary(koszt_biezacego_roku, summary_folder)
    save_console_summary(report, lacznie_zakupiono, summary_folder, csv_year, koszty_dodatkowe, data['koszty'])

    if report['stock']:
        print("\nTOP 10 NAJDROŻSZYCH PARTII:")
        top_parties = sorted(report['stock'], key=lambda x: x['Wartosc_netto'], reverse=True)[:10]
        for party in top_parties:
            print(f"  {party['Produkt'][:40]:<40} | {party['Data_zakupu']:>10} | {party['Ilosc_pozostala']:>6.0f} x {party['Cena_zakupu']:>7.2f} = {party['Wartosc_netto']:>8.2f}")


if __name__ == "__main__":
    csv_year = sys.argv[1] if len(sys.argv) > 1 else "2026"
    main(csv_year)
