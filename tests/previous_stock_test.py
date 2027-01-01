"""Testy wczytywania remanentu z poprzedniego roku."""
from fifo_engine import InventoryFIFO
from main import load_previous_stock
from product_db import ProductDatabase


def test_previous_stock_uses_variants_and_known_eans(tmp_path):
    (tmp_path / 'podsumowanie').mkdir()
    (tmp_path / 'podsumowanie' / 'remanent_fifo_szczegolowy.csv').write_text(
        'Produkt,EAN,Data_zakupu,Ilosc_pozostala,Cena_zakupu\n'
        'Tin Iron Treads,820,2025-10-07,4,121.95\n'
        'Tin Charizard,820,2025-10-07,4,162.60\n'
        '151 Booster,,2025-10-07,2,10\n'
        'Nieznany,,2025-10-07,1,5\n', encoding='utf-8')
    database = ProductDatabase()
    database.add('820-A', 'Tin Iron Treads')
    database.add('820-C', 'Tin Charizard')
    database.add('111', '151 Booster')
    inv = InventoryFIFO()
    load_previous_stock(inv, tmp_path, database)
    assert {ean: heap[0][2] for ean, heap in inv.inventory.items()} == {
        '820-A': 121.95, '820-C': 162.60, '111': 10.0, 'Nieznany': 5.0}
