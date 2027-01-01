import numpy as np
import pandas as pd
from typing import Dict

from fifo_engine import InventoryFIFO


def get_ean(row, ean_col) -> str:
    """Zwraca EAN jako string lub pusty string."""
    if ean_col and not pd.isna(row[ean_col]):
        return str(row[ean_col]).strip()
    return ''


def find_ean_for_name(product_name: str, inv: InventoryFIFO) -> str:
    """
    Szuka EAN w name_map po nazwie produktu (case-insensitive).
    Fallback gdy EAN nie jest dostępny w pliku źródłowym.
    """
    norm = product_name.strip().lower()
    for ean, name in inv.name_map.items():
        if name.strip().lower() == norm:
            return ean
    return ''


def resolve_ean(row, ean_col, product_name: str, inv: InventoryFIFO) -> str:
    """
    Zwraca EAN do użycia przy operacji:
    1. Z kolumny EAN w wierszu (preferowane)
    2. Z name_map silnika (fallback po nazwie)
    3. Pusty string (produkt nieznany — zostanie zarejestrowany jako nowy)
    """
    ean = get_ean(row, ean_col)
    if ean:
        return ean
    return find_ean_for_name(product_name, inv)


def build_price_map(sprzedaze_df: pd.DataFrame) -> Dict[str, float]:
    """
    Buduje mapę EAN -> średnia ważona cena netto ze sprzedaży.
    Używana tylko jako wagi do rozkładu kosztów transformacji — bez dotyku magazynu.
    Produkty bez historii sprzedaży nie znajdą się w mapie (fallback: równy podział).
    """
    ean_col = next((col for col in sprzedaze_df.columns if col.upper() == 'EAN'), None)
    price_col = 'Cena netto za sztukę'
    qty_col = 'Liczba sztuk'

    if not ean_col or price_col not in sprzedaze_df.columns:
        print("  Brak kolumn EAN/ceny w sprzedaży — transformacje użyją równego podziału")
        return {}

    df = sprzedaze_df.dropna(subset=[ean_col, price_col, qty_col]).copy()
    df = df[df[ean_col].str.strip() != '']

    price_map = {}
    for ean, group in df.groupby(ean_col):
        total_qty = group[qty_col].sum()
        if total_qty > 0:
            weighted_avg = (group[price_col] * group[qty_col]).sum() / total_qty
            price_map[str(ean).strip()] = round(weighted_avg, 4)

    print(f"  Mapa cen: {len(price_map)} produktów ze historią sprzedaży")
    return price_map


def process_purchases(inv: InventoryFIFO, df: pd.DataFrame):
    """Buduje kolejki FIFO ze wszystkich zakupów."""
    print("ZAKUPY - dostępne kolumny:", list(df.columns))

    cena_cols = [col for col in df.columns if 'cena netto' in col.lower()]
    cena_col = cena_cols[0] if cena_cols else 'Cena netto'
    date_cols = [col for col in df.columns if 'data' in col.lower()]
    date_col = date_cols[0] if date_cols else 'Data zakupu'
    qty_cols = [col for col in df.columns if 'ilo' in col.lower()]
    qty_col = qty_cols[0] if qty_cols else 'Ilość'
    ean_col = next((col for col in df.columns if col.upper() == 'EAN'), None)

    print(f"Używam: data={date_col}, cena={cena_col}, ilość={qty_col}, EAN={ean_col}")

    df_clean = df.dropna(subset=['Nazwa', qty_col]).copy()
    df_sorted = df_clean.sort_values(date_col)

    added = 0
    skipped = 0
    no_ean = 0

    for _, row in df_sorted.iterrows():
        product_name = str(row['Nazwa']).strip()
        date = str(row[date_col])
        qty = float(row[qty_col])
        price = float(row[cena_col])
        ean = get_ean(row, ean_col)

        if not product_name or qty <= 0 or np.isnan(price):
            skipped += 1
            continue

        if not ean:
            print(f"  ⚠️  Brak EAN dla '{product_name}' — użyto nazwy jako klucza")
            ean = product_name
            no_ean += 1

        print(f"Dodaje {ean}, '{product_name}', {date}, {qty}, {price}")
        inv.add_purchase(ean, product_name, date, qty, price)
        added += 1

    print(f"Dodano {added} partii, pominięto {skipped}, brak EAN: {no_ean}")


def process_transformations(inv: InventoryFIFO, zuzyte_df: pd.DataFrame, powstale_df: pd.DataFrame,
                            price_map: Dict[str, float] = None):
    """
    Przetwarza transformacje po EAN produktów z PRAWIDŁOWYM FIFO.
    Koszt FIFO zużytych produktów jest rozdzielany na powstałe proporcjonalnie
    do ich średniej ceny sprzedaży (z price_map). Fallback: równy podział.
    """
    if price_map is None:
        price_map = {}

    print(f"TRANSFORMACJE - zużyte: {len(zuzyte_df)}, powstałe: {len(powstale_df)}")

    id_col_zuzyte = 'ID Operacji'
    id_col_powstale = 'ID Operacji (Produkty zużyte)' if 'ID Operacji (Produkty zużyte)' in powstale_df.columns else 'ID Operacji'

    ean_col_zuzyte = next((col for col in zuzyte_df.columns if col.upper() == 'EAN'), None)
    ean_col_powstale = next((col for col in powstale_df.columns if col.upper() == 'EAN'), None)

    order_col = 'Data Transformacji' if 'Data Transformacji' in zuzyte_df.columns else 'Data'
    zuzyte_groups = zuzyte_df.groupby(id_col_zuzyte)
    ids_by_date = zuzyte_df.dropna(subset=[id_col_zuzyte]).sort_values(order_col, kind='stable')[id_col_zuzyte].unique()
    processed = 0
    skipped = 0

    for id_operacji in ids_by_date:
        try:
            used_rows = zuzyte_groups.get_group(id_operacji)
            date_col = 'Data Transformacji' if 'Data Transformacji' in used_rows.columns else 'Data'
            date_trans = str(used_rows.iloc[0][date_col])
            print(f"ID {id_operacji} ({date_trans}): {len(used_rows)} zużytych")

            created_rows = powstale_df[powstale_df[id_col_powstale] == id_operacji]
            if created_rows.empty:
                print(f"  Brak powstałych dla ID {id_operacji}")
                skipped += 1
                continue

            # --- Step 1: consume zużyte, accumulate total FIFO cost ---
            zuzyte_grouped = (
                used_rows
                .assign(_ean=used_rows.apply(
                    lambda r: resolve_ean(r, ean_col_zuzyte, str(r['Nazwa']).strip(), inv), axis=1))
                .groupby(['_ean', 'Nazwa'])['Liczba Sztuk']
                .sum()
                .reset_index()
            )

            total_fifo_cost = 0.0
            for _, row in zuzyte_grouped.iterrows():
                product_name = str(row['Nazwa']).strip()
                ean = str(row['_ean'])
                total_quantity = float(row['Liczba Sztuk'])

                if not ean:
                    print(f"    ⚠️  Brak EAN dla '{product_name}' — użyto nazwy jako klucza")
                    ean = product_name

                cost_used, _ = inv.consume_fifo(ean, total_quantity, f"transformacja T{id_operacji}")
                total_fifo_cost += cost_used
                print(f"    Zużyto '{product_name}' (EAN: {ean}): {total_quantity} szt. za {cost_used:.2f} PLN")

            print(f"  Łączny koszt FIFO do rozdziału: {total_fifo_cost:.2f} PLN")

            # --- Step 2: calculate weights for powstałe ---
            powstale_data = []
            for _, created_row in created_rows.iterrows():
                product_name = str(created_row['Nazwa']).strip()
                qty = float(created_row['Liczba Sztuk'])
                ean = get_ean(created_row, ean_col_powstale)
                if not ean:
                    print(f"    ⚠️  Brak EAN dla powstałego '{product_name}' — użyto nazwy jako klucza")
                    ean = product_name
                ref_price = price_map.get(ean, None)
                powstale_data.append({
                    'ean': ean,
                    'name': product_name,
                    'qty': qty,
                    'ref_price': ref_price,
                })

            # Determine weighting strategy for this transformation
            has_prices = [p for p in powstale_data if p['ref_price'] is not None]
            missing_prices = [p for p in powstale_data if p['ref_price'] is None]

            if not has_prices:
                # No sales history for any product — even split by total units
                total_units = sum(p['qty'] for p in powstale_data)
                print(f"  Brak historii sprzedaży — równy podział kosztu na {total_units:.0f} szt.")
                for p in powstale_data:
                    p['unit_cost'] = round(total_fifo_cost / total_units, 4) if total_units > 0 else 0.0
            else:
                if missing_prices:
                    print(f"  ⚠️  Brak ceny dla: {[p['name'] for p in missing_prices]} — równy podział dla nich")

                # Total weight = ref_price * qty for each product
                # Products without a price get the average ref_price of those that have one
                avg_ref = sum(p['ref_price'] * p['qty'] for p in has_prices) / sum(p['qty'] for p in has_prices)
                for p in missing_prices:
                    p['ref_price'] = avg_ref  # assign average so they're not zero-weighted

                total_weight = sum(p['ref_price'] * p['qty'] for p in powstale_data)
                for p in powstale_data:
                    share = (p['ref_price'] * p['qty']) / total_weight if total_weight > 0 else 0
                    p['unit_cost'] = round((share * total_fifo_cost) / p['qty'], 4) if p['qty'] > 0 else 0.0

            # --- Step 3: add powstałe to inventory with calculated costs ---
            for p in powstale_data:
                if p['qty'] > 0:
                    inv.add_purchase(p['ean'], p['name'], date_trans, p['qty'], p['unit_cost'])
                    print(f"    ✅ Dodano '{p['name']}' (EAN: {p['ean']}): {p['qty']:.0f} szt. po {p['unit_cost']:.4f} PLN")

            processed += 1

        except Exception as e:
            print(f"BŁĄD transformacji T{id_operacji}: {e}")
            import traceback; traceback.print_exc()
            skipped += 1

    print(f"✅ Przetworzono {processed} transformacji, pominięto {skipped}")


def process_sales(inv: InventoryFIFO, df: pd.DataFrame):
    """Przetwarza sprzedaż FIFO po EAN produktów, z marżą jeśli dostępne ceny."""
    print("SPRZEDAŻ - kolumny:", list(df.columns))

    date_col = next((col for col in df.columns if 'data' in col.lower()), 'Data')
    qty_col = 'Liczba sztuk'
    ean_col = next((col for col in df.columns if col.upper() == 'EAN'), None)

    has_price = 'Cena netto za sztukę' in df.columns
    has_suma = 'Suma netto' in df.columns

    df_clean = df.dropna(subset=['Nazwa', qty_col]).copy()
    df_sorted = df_clean.sort_values(date_col)

    processed = 0
    total_cost = 0.0
    total_revenue = 0.0
    skipped = 0

    for _, row in df_sorted.iterrows():
        product_name = str(row['Nazwa']).strip()
        ilosc = float(row[qty_col])

        if not product_name or ilosc <= 0:
            skipped += 1
            continue

        ean = resolve_ean(row, ean_col, product_name, inv)
        if not ean:
            print(f"  ⚠️  Brak EAN dla '{product_name}' — użyto nazwy jako klucza")
            ean = product_name

        inv.name_map.setdefault(ean, product_name)

        cost_sale, consumed = inv.consume_fifo(ean, ilosc, f"sprzedaż '{product_name}'")
        total_cost += cost_sale

        cena_netto_szt = float(row['Cena netto za sztukę']) if has_price else 0.0
        cena_brutto_szt = float(row['Cena brutto za sztukę']) if 'Cena brutto za sztukę' in df.columns else 0.0
        vat = float(row['VAT %']) if 'VAT %' in df.columns else 0.0
        suma_netto = float(row['Suma netto']) if has_suma else round(cena_netto_szt * ilosc, 2)
        total_revenue += suma_netto

        margin_netto = round(suma_netto - cost_sale, 2)
        margin_pct = round(margin_netto / suma_netto * 100, 2) if suma_netto > 0 else 0.0
        narzut_pct = round(margin_netto / cost_sale * 100, 2) if cost_sale > 0 else 0.0

        inv.saleslog.append({
            'Data': str(row[date_col]),
            'Nazwa': product_name,
            'EAN': ean,
            'Liczba_sztuk': ilosc,
            'Koszt_FIFO_netto': round(cost_sale, 2),
            'Cena_netto_szt': cena_netto_szt,
            'Cena_brutto_szt': cena_brutto_szt,
            'VAT_%': vat,
            'Przychod_netto': suma_netto,
            'Marza_netto': margin_netto,
            'Marza_%': margin_pct,
            'Narzut_%': narzut_pct,
        })

        nazwa_short = product_name[:30]
        margin_str = f" | zysk: {margin_netto:+.2f} PLN (marża: {margin_pct:.1f}%, narzut: {narzut_pct:.1f}%)" if suma_netto > 0 else ""
        print(f"{nazwa_short:<35} {ilosc:3.0f}x koszt {cost_sale:8.2f} PLN{margin_str}")
        processed += 1

    total_margin = round(total_revenue - total_cost, 2)
    print(f"Przetworzono {processed} sprzedaży, pominięto {skipped}")
    if total_revenue > 0:
        print(f"  Koszt FIFO: {total_cost:.2f} PLN | Przychód netto: {total_revenue:.2f} PLN | Marża: {total_margin:.2f} PLN")


def process_marketing(inv: InventoryFIFO, marketing_df: pd.DataFrame):
    """Pomniejsza stan o produkty wydane na marketing (FIFO)."""
    if marketing_df.empty:
        print("  Brak danych marketingowych")
        return

    print("MARKETING - kolumny:", list(marketing_df.columns))

    ean_col = next((col for col in marketing_df.columns if col.upper() == 'EAN'), None)
    df_clean = marketing_df.dropna(subset=['Nazwa', 'Ilosc']).copy()

    processed = 0
    total_cost_marketing = 0.0
    skipped = 0

    for _, row in df_clean.iterrows():
        product_name = str(row['Nazwa']).strip()
        ilosc_marketing = float(row['Ilosc'])

        if not product_name or ilosc_marketing <= 0:
            skipped += 1
            continue

        ean = resolve_ean(row, ean_col, product_name, inv)
        if not ean:
            print(f"  ⚠️  Brak EAN dla '{product_name}' — użyto nazwy jako klucza")
            ean = product_name

        cost_marketing, consumed = inv.consume_fifo(ean, ilosc_marketing, f"marketing '{product_name}'")
        total_cost_marketing += cost_marketing

        inv.saleslog.append({
            'Data': 'marketing',
            'Nazwa': product_name,
            'EAN': ean,
            'Liczba_sztuk': ilosc_marketing,
            'Koszt_FIFO_netto': round(cost_marketing, 2),
            'Cena_netto_szt': 0.0,
            'Cena_brutto_szt': 0.0,
            'VAT_%': 0.0,
            'Przychod_netto': 0.0,
            'Marza_netto': round(-cost_marketing, 2),
            'Marza_%': -100.0,
            'Typ': 'marketing'
        })

        nazwa_short = product_name[:30]
        print(f"🎁 {nazwa_short:<35} {ilosc_marketing:3.0f}x {cost_marketing:8.2f} PLN")
        processed += 1

    print(f"✅ Marketing: {processed} pozycji, pominięto {skipped}, koszt FIFO: {total_cost_marketing:.2f} PLN")
