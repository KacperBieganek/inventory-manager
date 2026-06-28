"""
Testy jednostkowe dla silnika FIFO magazynu Pokémon TCG.

Uruchomienie: python3 -B -m pytest test_fifo.py -v
"""
import pytest
from src.fifo_engine import InventoryFIFO


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

EAN = '196214126084'  # Phantasmal Flames Booster
EAN2 = '820650853067'  # 151 Mini Tin Mix


def make_inv(*purchases) -> InventoryFIFO:
    """
    Tworzy silnik z podanymi zakupami.
    purchases: lista (date, qty, price)
    """
    inv = InventoryFIFO()
    for date, qty, price in purchases:
        inv.add_purchase(EAN, 'Test Booster', date, qty, price)
    return inv


# ---------------------------------------------------------------------------
# 1. Podstawowe FIFO — kolejność daty
# ---------------------------------------------------------------------------

class TestFIFOOrdering:

    def test_single_batch_full_consumption(self):
        """Sprzedaż całej jednej partii."""
        inv = make_inv(('2026-01-01', 10, 20.0))
        cost, _ = inv.consume_fifo(EAN, 10, 'test')
        assert cost == pytest.approx(200.0)
        assert inv._heap(EAN) == []

    def test_single_batch_partial_consumption(self):
        """Sprzedaż części partii — reszta zostaje."""
        inv = make_inv(('2026-01-01', 10, 20.0))
        cost, _ = inv.consume_fifo(EAN, 4, 'test')
        assert cost == pytest.approx(80.0)
        remaining = inv._heap(EAN)
        assert len(remaining) == 1
        assert remaining[0][1] == pytest.approx(6.0)  # qty
        assert remaining[0][2] == pytest.approx(20.0)  # price

    def test_two_batches_fifo_order_by_date(self):
        """
        Kluczowy test: dwie partie dodane w odwrotnej kolejności dat.
        FIFO musi skonsumować starszą (tańszą) jako pierwszą.
        To jest dokładnie błąd, który naprawił heapq.
        """
        inv = InventoryFIFO()
        # Celowo dodajemy nowszą partię przed starszą
        inv.add_purchase(EAN, 'Test', '2026-06-25', 650, 32.52)
        inv.add_purchase(EAN, 'Test', '2026-01-16', 216, 11.56)

        cost, consumed = inv.consume_fifo(EAN, 216, 'test')

        # Powinna być skonsumowana starsza partia (2026-01-16, 11.56 PLN)
        assert consumed[0][0] == '2026-01-16'
        assert cost == pytest.approx(216 * 11.56, rel=1e-4)

    def test_two_batches_consume_across_boundary(self):
        """Sprzedaż przekraczająca granicę partii — pobiera z obu."""
        inv = make_inv(
            ('2026-01-01', 10, 10.0),
            ('2026-02-01', 10, 20.0),
        )
        cost, consumed = inv.consume_fifo(EAN, 15, 'test')

        # 10 x 10.0 + 5 x 20.0
        assert cost == pytest.approx(200.0)
        assert len(consumed) == 2
        assert consumed[0] == ('2026-01-01', 10, 10.0)
        assert consumed[1] == ('2026-02-01', 5, 20.0)

    def test_three_batches_fifo_order(self):
        """Trzy partie — konsumpcja w kolejności daty."""
        inv = make_inv(
            ('2026-03-01', 5, 30.0),
            ('2026-01-01', 5, 10.0),
            ('2026-02-01', 5, 20.0),
        )
        cost, consumed = inv.consume_fifo(EAN, 12, 'test')

        # 5 x 10 (jan) + 5 x 20 (feb) + 2 x 30 (mar)
        assert cost == pytest.approx(5*10 + 5*20 + 2*30)
        assert consumed[0][0] == '2026-01-01'
        assert consumed[1][0] == '2026-02-01'
        assert consumed[2][0] == '2026-03-01'

    def test_same_day_multiple_batches(self):
        """Dwie partie z tą samą datą — obie dostępne, łączny koszt poprawny."""
        inv = make_inv(
            ('2026-01-01', 10, 15.0),
            ('2026-01-01', 10, 25.0),
        )
        cost, _ = inv.consume_fifo(EAN, 20, 'test')
        # Łączny koszt = 10*15 + 10*25 = 400 (kolejność w ramach tej samej daty
        # zależy od ceny jako secondary sort key — ważne że łączny koszt jest poprawny)
        assert cost == pytest.approx(400.0)

    def test_previous_year_stock_consumed_before_current_year(self):
        """
        Symulacja load_previous_stock: partia z 2025 musi być skonsumowana
        przed zakupami z 2026, nawet jeśli zostanie dodana po nich.
        """
        inv = InventoryFIFO()
        inv.add_purchase(EAN, 'Test', '2026-03-01', 100, 22.0)  # bieżący rok
        inv.add_purchase(EAN, 'Test', '2025-12-31', 50, 15.0)   # poprzedni rok

        cost, consumed = inv.consume_fifo(EAN, 50, 'test')

        assert consumed[0][0] == '2025-12-31'
        assert cost == pytest.approx(50 * 15.0)


# ---------------------------------------------------------------------------
# 2. Stany ujemne (brak zakupu)
# ---------------------------------------------------------------------------

class TestNegativeStock:

    def test_oversell_creates_negative_batch(self):
        """Sprzedaż powyżej stanu — tworzy ujemną partię z ceną 0."""
        inv = make_inv(('2026-01-01', 5, 20.0))
        cost, consumed = inv.consume_fifo(EAN, 8, 'test')

        # Koszt tylko za istniejące 5 sztuk
        assert cost == pytest.approx(100.0)

        heap = inv._heap(EAN)
        assert len(heap) == 1
        neg_entry = heap[0]
        assert neg_entry[1] == pytest.approx(-3.0)  # qty
        assert neg_entry[2] == pytest.approx(0.0)   # price

    def test_empty_inventory_creates_negative(self):
        """Sprzedaż gdy brak jakiejkolwiek partii."""
        inv = InventoryFIFO()
        cost, consumed = inv.consume_fifo(EAN, 10, 'test')

        assert cost == pytest.approx(0.0)
        neg_entry = inv._heap(EAN)[0]
        assert neg_entry[1] == pytest.approx(-10.0)

    def test_negative_then_purchase_nets_out(self):
        """
        Ujemny stan + zakup = netto zero (lub reszta).
        Symulacja: sprzedaż bez zakupu, potem zakup (transformacja uzupełniona).
        """
        inv = InventoryFIFO()
        inv.consume_fifo(EAN, 5, 'sprzedaż przed transformacją')
        # Stan: -5 szt. @ 0.0 PLN

        inv.add_purchase(EAN, 'Test', '2026-01-01', 10, 20.0)
        # Stan: -5 @ 0.0 + 10 @ 20.0

        report = inv.get_stock_report()
        # Powinniśmy mieć 2 partie: ujemną i dodatnią
        items = {r['Data_zakupu']: r for r in report['stock']}
        assert items['brak_zakupu']['Ilosc_pozostala'] == pytest.approx(-5.0)
        assert items['2026-01-01']['Ilosc_pozostala'] == pytest.approx(10.0)


# ---------------------------------------------------------------------------
# 3. Raport stanu magazynu
# ---------------------------------------------------------------------------

class TestStockReport:

    def test_empty_inventory_report(self):
        """Pusty magazyn — raport z zerami."""
        inv = InventoryFIFO()
        report = inv.get_stock_report()
        assert report['stock'] == []
        assert report['total_quantity'] == 0.0
        assert report['total_value_netto'] == 0.0

    def test_report_after_partial_sale(self):
        """Raport po częściowej sprzedaży."""
        inv = make_inv(('2026-01-01', 10, 20.0))
        inv.consume_fifo(EAN, 4, 'test')

        report = inv.get_stock_report()
        assert len(report['stock']) == 1
        assert report['stock'][0]['Ilosc_pozostala'] == pytest.approx(6.0)
        assert report['stock'][0]['Wartosc_netto'] == pytest.approx(120.0)
        assert report['total_quantity'] == pytest.approx(6.0)
        assert report['total_value_netto'] == pytest.approx(120.0)

    def test_report_multiple_products(self):
        """Raport z dwoma różnymi produktami."""
        inv = InventoryFIFO()
        inv.add_purchase(EAN,  'Booster A', '2026-01-01', 10, 20.0)
        inv.add_purchase(EAN2, 'Booster B', '2026-01-01', 5,  50.0)

        report = inv.get_stock_report()
        assert len(report['stock']) == 2
        assert report['total_value_netto'] == pytest.approx(10*20 + 5*50)

    def test_report_ean_in_name_map(self):
        """EAN i nazwa produktu są poprawnie mapowane w raporcie."""
        inv = InventoryFIFO()
        inv.add_purchase(EAN, 'Phantasmal Flames Booster', '2026-01-01', 10, 22.68)

        report = inv.get_stock_report()
        assert report['stock'][0]['EAN'] == EAN
        assert report['stock'][0]['Produkt'] == 'Phantasmal Flames Booster'

    def test_report_sorted_by_date(self):
        """Partie w raporcie posortowane chronologicznie."""
        inv = make_inv(
            ('2026-03-01', 5, 30.0),
            ('2026-01-01', 5, 10.0),
            ('2026-02-01', 5, 20.0),
        )
        report = inv.get_stock_report()
        dates = [r['Data_zakupu'] for r in report['stock'] if r['EAN'] == EAN]
        assert dates == sorted(dates)


# ---------------------------------------------------------------------------
# 4. get_total_inventory_value
# ---------------------------------------------------------------------------

class TestTotalInventoryValue:

    def test_total_value_before_sales(self):
        """Wartość magazynu przed sprzedażą = suma zakupów."""
        inv = make_inv(
            ('2026-01-01', 10, 20.0),
            ('2026-02-01', 5,  30.0),
        )
        assert inv.get_total_inventory_value() == pytest.approx(10*20 + 5*30)

    def test_total_value_after_partial_sale(self):
        """Wartość magazynu po sprzedaży pomniejszona o sprzedane partie."""
        inv = make_inv(('2026-01-01', 10, 20.0))
        inv.consume_fifo(EAN, 3, 'test')
        assert inv.get_total_inventory_value() == pytest.approx(7 * 20.0)

    def test_negative_batches_excluded_from_value(self):
        """Ujemne partie (cena 0) nie zawyżają wartości magazynu."""
        inv = InventoryFIFO()
        inv.consume_fifo(EAN, 5, 'test')  # generuje -5 @ 0.0
        assert inv.get_total_inventory_value() == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# 5. Wieloproduktowe scenariusze integracyjne
# ---------------------------------------------------------------------------

class TestIntegration:

    def test_phantasmal_flames_scenario(self):
        """
        Reprodukcja oryginalnego błędu: 650 boosterów kupione 25-06-2026
        po 32.52 PLN, sprzedane tego samego dnia.
        Przy prawidłowym FIFO (heapq) koszt powinien pochodzić z tej partii,
        a nie ze starszych tańszych partii.
        """
        inv = InventoryFIFO()
        inv.add_purchase(EAN, 'Phantasmal Flames Booster', '2026-01-16', 216, 11.56)
        inv.add_purchase(EAN, 'Phantasmal Flames Booster', '2026-06-25', 650, 32.52)

        # Najpierw sprzedaj całą pierwszą partię
        inv.consume_fifo(EAN, 216, 'sprzedaż styczeń')

        # Teraz sprzedaj 650 — powinno wziąć z partii 32.52, nie z pustego stosu
        cost, consumed = inv.consume_fifo(EAN, 650, 'sprzedaż czerwiec')

        assert consumed[0][0] == '2026-06-25'
        assert consumed[0][2] == pytest.approx(32.52)
        assert cost == pytest.approx(650 * 32.52, rel=1e-4)

    def test_transformation_cost_flows_through(self):
        """
        Transformacja: 3x Mini Tin Mix @ 56.10 PLN -> 6x Booster @ koszt/szt.
        Koszt boostera = (3 * 56.10) / 6 = 28.05 PLN
        """
        inv = InventoryFIFO()
        tin_ean = '820650853067'
        booster_ean = 'PKM-151-BOOSTER'

        inv.add_purchase(tin_ean, '151 Mini Tin Mix', '2025-12-31', 8, 56.10)

        # Transformacja: zużyj 3 tiny
        cost_used, _ = inv.consume_fifo(tin_ean, 3, 'transformacja')
        unit_cost = round(cost_used / 6, 4)  # 6 boosterów

        inv.add_purchase(booster_ean, '151 Booster', '2026-01-01', 6, unit_cost)

        # Sprzedaj 5 boosterów
        cost_sale, _ = inv.consume_fifo(booster_ean, 5, 'sprzedaż')

        assert cost_used == pytest.approx(3 * 56.10, rel=1e-4)
        assert unit_cost == pytest.approx(28.05, rel=1e-4)
        assert cost_sale == pytest.approx(5 * 28.05, rel=1e-4)

        # 1 booster powinien zostać
        report = inv.get_stock_report()
        booster_batches = [r for r in report['stock'] if r['EAN'] == booster_ean]
        assert len(booster_batches) == 1
        assert booster_batches[0]['Ilosc_pozostala'] == pytest.approx(1.0)

    def test_previous_year_fully_consumed_before_new_year(self):
        """
        Całkowita sprzedaż przekraczająca remanent z poprzedniego roku
        — reszta pobierana z bieżącego roku.
        """
        inv = InventoryFIFO()
        inv.add_purchase(EAN, 'Test', '2025-12-31', 10, 15.0)  # poprzedni rok
        inv.add_purchase(EAN, 'Test', '2026-03-01', 20, 25.0)  # bieżący rok

        cost, consumed = inv.consume_fifo(EAN, 15, 'test')

        # 10 x 15.0 (2025) + 5 x 25.0 (2026)
        assert cost == pytest.approx(10*15 + 5*25)
        assert consumed[0][0] == '2025-12-31'
        assert consumed[0][1] == pytest.approx(10.0)
        assert consumed[1][0] == '2026-03-01'
        assert consumed[1][1] == pytest.approx(5.0)
