from pathlib import Path

import pandas as pd


def generate_reports(report: dict, outputdir: Path):
    """Generuje szczegółowe CSV raporty z partiami FIFO."""

    # 1. REMANENT SZCZEGÓŁOWY - każda partia osobno
    stock_df = pd.DataFrame(report['stock'])
    if not stock_df.empty:
        stock_df = stock_df.sort_values(['Produkt', 'Data_zakupu'])
        stock_df.to_csv(outputdir / 'remanent_fifo_szczegolowy.csv', index=False)

    # 2. PODSUMOWANIE PO PRODUKTACH
    if not stock_df.empty:
        ean_map = (
            stock_df[stock_df['EAN'] != '']
            .groupby('Produkt')['EAN']
            .first()
        )
        summary_df = stock_df.groupby('Produkt').agg({
            'Ilosc_pozostala': 'sum',
            'Wartosc_netto': 'sum'
        }).round(2).reset_index()
        summary_df['EAN'] = summary_df['Produkt'].map(ean_map).fillna('')
        summary_df = summary_df[['Produkt', 'EAN', 'Ilosc_pozostala', 'Wartosc_netto']]
        summary_df = summary_df.sort_values('Wartosc_netto', ascending=False)
        summary_df.to_csv(outputdir / 'remanent_fifo_podsumowanie.csv', index=False)

    # 3. LOG SPRZEDAŻY z marżą
    if report['saleslog']:
        sales_df = pd.DataFrame(report['saleslog'])
        # Sort by date, putting 'marketing' entries at the end
        sales_real = sales_df[sales_df['Data'] != 'marketing'].sort_values('Data')
        sales_marketing = sales_df[sales_df['Data'] == 'marketing']
        sales_df = pd.concat([sales_real, sales_marketing], ignore_index=True)

        # Column order — gracefully handle older logs without price columns
        base_cols = ['Data', 'Nazwa', 'Liczba_sztuk', 'Koszt_FIFO_netto']
        margin_cols = ['Cena_netto_szt', 'Cena_brutto_szt', 'VAT_%', 'Przychod_netto', 'Marza_netto', 'Marza_%']
        extra_cols = ['Matched_name', 'Typ']
        ordered_cols = base_cols + [c for c in margin_cols if c in sales_df.columns] + [c for c in extra_cols if c in sales_df.columns]
        sales_df = sales_df[ordered_cols]

        sales_df.to_csv(outputdir / 'sprzedaz_fifo.csv', index=False)

        # 4. PODSUMOWANIE MARŻY PO PRODUKTACH (only for rows with revenue data)
        if 'Przychod_netto' in sales_df.columns:
            margin_summary = (
                sales_df[sales_df['Przychod_netto'] > 0]
                .groupby('Nazwa')
                .agg(
                    Liczba_sztuk=('Liczba_sztuk', 'sum'),
                    Koszt_FIFO_netto=('Koszt_FIFO_netto', 'sum'),
                    Przychod_netto=('Przychod_netto', 'sum'),
                    Marza_netto=('Marza_netto', 'sum'),
                )
                .round(2)
                .reset_index()
            )
            margin_summary['Marza_%'] = (
                    margin_summary['Marza_netto'] / margin_summary['Przychod_netto'] * 100
            ).round(2)
            margin_summary['Narzut_%'] = (
                    margin_summary['Marza_netto'] / margin_summary['Koszt_FIFO_netto'] * 100
            ).round(2)
            margin_summary = margin_summary.sort_values('Marza_netto', ascending=False)
            margin_summary.to_csv(outputdir / 'marza_po_produktach.csv', index=False)
            print(f"✓ Marża po produktach: {len(margin_summary)} produktów → marza_po_produktach.csv")

    print(f"✓ Zapisano {len(stock_df)} pozostałych partii → remanent_fifo_szczegolowy.csv")
    if not stock_df.empty:
        print(f"✓ Podsumowanie {len(summary_df)} produktów → remanent_fifo_podsumowanie.csv")
    if report['saleslog']:
        print(f"✓ Sprzedaż: {len(report['saleslog'])} transakcji → sprzedaz_fifo.csv")
