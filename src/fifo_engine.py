import heapq
from typing import List, Dict, Tuple, Any


class InventoryFIFO:
    """Główny silnik FIFO dla magazynu Pokémon TCG - po EAN z pełnym śledzeniem partii."""

    def __init__(self):
        self.inventory: Dict[str, list] = {}  # EAN -> heap of (date, qty, price)
        self.name_map: Dict[str, str] = {}    # EAN -> latest product name seen
        self.saleslog = []
        self.transformlog = []

    def _heap(self, ean: str) -> list:
        """Zwraca heap dla danego EAN, tworząc go jeśli nie istnieje."""
        if ean not in self.inventory:
            self.inventory[ean] = []
        return self.inventory[ean]

    def add_purchase(self, ean: str, product_name: str, date: str, qty: float, unitcost: float):
        """Dodaje zakup do kolejki FIFO."""
        if qty > 0:
            heapq.heappush(self._heap(ean), (date, qty, unitcost))
            self.name_map[ean] = product_name  # always update to latest name

    def consume_fifo(self, ean: str, qty_needed: float, operation: str) -> Tuple[
        float, List[Tuple[str, float, float]]]:
        """
        Zużywa FIFO i zwraca koszt + szczegóły partii.
        Partie są konsumowane w kolejności rosnącej daty (heapq gwarantuje min-date first).
        Jeśli brakuje towaru, pozostała ilość trafia jako partia z ceną 0
        (ujemny stan — do uzupełnienia po zalogowaniu transformacji).
        """
        consumed = []
        total_cost = 0.0
        heap = self._heap(ean)

        # Drain whatever stock exists first (najstarsza data = min heap root)
        while qty_needed > 1e-9 and heap:
            date, qty_avail, price = heap[0]
            take = min(qty_needed, qty_avail)

            qty_needed -= take
            total_cost += take * price
            consumed.append((date, take, price))

            if qty_avail <= take:
                heapq.heappop(heap)
            else:
                # Podmień wierzchołek: usuń i wstaw z pomniejszoną ilością
                heapq.heapreplace(heap, (date, qty_avail - take, price))

        # If still short, record a negative batch at price 0
        if qty_needed > 1e-9:
            shortage = round(qty_needed, 2)
            heapq.heappush(heap, ('brak_zakupu', -shortage, 0.0))
            consumed.append(('brak_zakupu', -shortage, 0.0))
            name = self.name_map.get(ean, ean)
            print(f"  ⚠️  Ujemny stan '{name}' (EAN: {ean}): -{shortage:.2f} szt. przy {operation}")

        print(f"  Zużyte partie: {consumed}")
        return total_cost, consumed

    def get_total_inventory_value(self) -> float:
        """Suma wartości wszystkich partii w magazynie (używać przed transformacjami/sprzedażą)."""
        return round(sum(
            qty * price
            for heap in self.inventory.values()
            for _, qty, price in heap
            if qty > 0
        ), 2)

    def get_stock_report(self) -> Dict[str, Any]:
        """Szczegółowy raport z każdą pozostałą partią, włącznie z ujemnymi stanami."""
        stock = []
        total_qty = 0.0
        total_value = 0.0

        for ean, heap in self.inventory.items():
            # Sortujemy kopię heapa — iteracja po heapie nie gwarantuje kolejności
            for date, qty, price in sorted(heap):
                if abs(qty) > 1e-9:
                    stock.append({
                        'Produkt': self.name_map.get(ean, ean),
                        'EAN': ean,
                        'Data_zakupu': date,
                        'Ilosc_pozostala': round(qty, 2),
                        'Cena_zakupu': round(price, 2),
                        'Wartosc_netto': round(qty * price, 2)
                    })
                    total_qty += qty
                    total_value += qty * price

        return {
            'stock': stock,
            'total_quantity': round(total_qty, 2),
            'total_value_netto': round(total_value, 2),
            'saleslog': self.saleslog,
            'transformlog': self.transformlog
        }
