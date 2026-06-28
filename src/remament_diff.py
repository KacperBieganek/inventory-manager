import pandas as pd
import sys
import os
from pathlib import Path

def generate_diff(summary_path, inventory_path, output_path='remanent_diff.csv'):
    """
    Porównuje stan z podsumowania FIFO z fizycznym spisem.
    Generuje plik z różnicami (tylko produkty z roznicą != 0).
    SORTUJE: najpierw 'za mało' (rosnąco), potem 'za dużo' (rosnąco).
    """

    # Ładujemy pliki
    sum_df = pd.read_csv(summary_path)
    inv_df = pd.read_csv(inventory_path)

    # Standaryzujemy nazwy kolumn
    sum_df = sum_df.rename(columns={'Produkt': 'Nazwa', 'Ilosc_pozostala': 'Ilosc_podsumowanie'})
    inv_df = inv_df.rename(columns={'Nazwa': 'Nazwa', 'Ilosc': 'Ilosc_spis'})

    # Merge po nazwie (outer join)
    merged = pd.merge(sum_df[['Nazwa', 'Ilosc_podsumowanie']],
                      inv_df[['Nazwa', 'Ilosc_spis']],
                      on='Nazwa', how='outer')

    # Wypełniamy brakujące wartości zerami
    merged['Ilosc_podsumowanie'] = merged['Ilosc_podsumowanie'].fillna(0).astype(int)
    merged['Ilosc_spis'] = merged['Ilosc_spis'].fillna(0).astype(int)

    # Obliczamy różnicę
    merged['Roznica'] = merged['Ilosc_spis'] - merged['Ilosc_podsumowanie']

    # Status
    def get_status(row):
        if row['Roznica'] > 0:
            return 'za dużo'
        elif row['Roznica'] < 0:
            return 'za mało'
        return 'OK'

    merged['Status'] = merged.apply(get_status, axis=1)

    # Filtrowanie TYLKO różnic (!= 0)
    diff_only = merged[merged['Roznica'] != 0].copy()

    # 🆕 SPECJALNE SORTowanie: za mało (rosnąco) → za dużo (rosnąco)
    def custom_sort_key(row):
        if row['Status'] == 'za mało':
            return (0, row['Roznica'])  # 0 dla "za mało", różnica rosnąco
        else:  # za dużo
            return (1, row['Roznica'])  # 1 dla "za dużo", różnica rosnąco

    diff_only['sort_key'] = diff_only.apply(custom_sort_key, axis=1)
    diff_only = diff_only.sort_values('sort_key').drop('sort_key', axis=1).reset_index(drop=True)

    # Zapisujemy do CSV
    diff_only[['Nazwa', 'Ilosc_podsumowanie', 'Ilosc_spis', 'Roznica', 'Status']].to_csv(output_path, index=False)

    print(f"✅ Diff wygenerowany: {output_path}")
    print(f"📊 Znaleziono {len(diff_only)} produktów z różnicami")
    print(f"📉 Za mało: {len(diff_only[diff_only['Status'] == 'za mało'])}")
    print(f"📈 Za dużo: {len(diff_only[diff_only['Status'] == 'za dużo'])}")

    return diff_only

if __name__ == "__main__":
    # 🎯 Podaj rok - np. 2025, 2026
    ROK = 2025  # <-- ZMIENIAJ TYLKO TUTAJ!

    # Automatyczne ścieżki (folder poziom wyżej)
    base_dir = Path("../..")
    summary_path = base_dir / f"{ROK}" / "podsumowanie" / "remanent_fifo_podsumowanie.csv"
    inventory_path = base_dir / f"{ROK}" / "spis_calosc.csv"
    output_path = summary_path.parent / f"remanent_diff_{ROK}.csv"  # 📁 W folderze podsumowanie!

    # Walidacja istnienia plików
    if not summary_path.exists():
        print(f"❌ Plik podsumowania nie istnieje: {summary_path}")
        print("Sprawdź czy folder 'podsumowanie' jest w katalogu ../2025/")
        sys.exit(1)

    if not inventory_path.exists():
        print(f"❌ Plik spisu nie istnieje: {inventory_path}")
        print("Sprawdź czy spis_calosc.csv jest w katalogu ../2025/")
        sys.exit(1)

    print(f"🔍 Porównuję dla roku: {ROK}")
    print(f"📁 Podsumowanie: {summary_path}")
    print(f"📁 Spis: {inventory_path}")
    print(f"📁 Diff zapisany w: {output_path}")

    # Generuj diff
    diff = generate_diff(str(summary_path), str(inventory_path), str(output_path))

    print("\n📋 Pierwsze 10 różnic (za mało → za dużo):")
    print(diff[['Nazwa', 'Ilosc_podsumowanie', 'Ilosc_spis', 'Roznica', 'Status']].head(10).to_string(index=False))
