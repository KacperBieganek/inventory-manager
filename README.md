# Remanent — FIFO Magazyn Pokémon TCG

System do śledzenia stanów magazynowych, marż i rozliczeń podatkowych dla działalności handlowej kartami kolekcjonerskimi. Używa zasady **FIFO** (First In, First Out) do wyceny sprzedanego towaru.

## Wymagania

- Python 3.13+
- [uv](https://docs.astral.sh/uv/) (`curl -LsSf https://astral.sh/uv/install.sh | sh`)

## Instalacja

```bash
git clone <repo>
cd remanent
uv sync
```

## Struktura projektu

```
project_root/
├── pyproject.toml
├── uv.lock
├── README.md
├── src/
│   ├── main.py
│   ├── fifo_engine.py
│   ├── ksef_download.py
│   ├── data_loader.py
│   ├── processors.py
│   ├── product_db.py
│   ├── recipes.py
│   ├── remament_diff.py
│   ├── reporter.py
│   └── porownanie_podatkowe.py
├── tests/
│   ├── __init__.py
│   └── test_fifo.py
├── baza/
│   ├── baza_produktow.csv
│   └── receptury.csv
├── 2025/
│   ├── zakupy.csv
│   ├── sprzedaze.csv
│   └── podsumowanie/
│       ├── remanent_fifo_szczegolowy.csv
│       └── koszty_zakupow.csv
└── 2026/
    ├── zakupy.csv          # wymagany
    ├── sprzedaze.csv       # wymagany
    ├── transformacje.csv   # opcjonalny
    ├── wyjatki.csv         # opcjonalny
    ├── spis_calosc.csv     # opcjonalny (tylko dla remament_diff.py)
    ├── produkty_zuzyte.csv # opcjonalny
    ├── produkty_powstale.csv # opcjonalny
    ├── marketing.csv       # opcjonalny
    ├── koszty.csv          # opcjonalny
    └── doradztwo.csv       # opcjonalny (tylko dla porownanie_podatkowe.py)
```

## Uruchomienie

```bash
# Główny silnik FIFO — generuje raporty w 2026/podsumowanie/
uv run python src/main.py 2026

# Porównanie podatkowe: ryczałt 3% vs liniowy 19%
uv run python src/porownanie_podatkowe.py 2026

# Porównanie stanu FIFO z fizycznym spisem (najpierw uruchom main.py)
uv run python src/remament_diff.py 2026

# Testy jednostkowe
uv run pytest -v
```

## Import zakupów z KSeF

### Jednorazowo: token

W aplikacji KSeF wygeneruj token tylko z uprawnieniem do **przeglądania faktur** i zapisz go w Pęku kluczy macOS (polecenie zapyta o token, więc nie trafi on do historii terminala):

```bash
security add-generic-password -U -s remanent-ksef -a TWOJ_NIP -w
```

### Co miesiąc

1. Pobierz nowe faktury do `<rok>/ksef/faktury/`:

   ```bash
   uv run python src/ksef_download.py 2026
   ```

   Gdy w okresie (ok. 3 miesiące) brakuje co najmniej 20 faktur, program zamawia je w KSeF jedną paczką (eksport asynchroniczny). Mniejsze braki pobiera pojedynczo, do 64 faktur na godzinę. Pobieranie można przerwać i uruchomić ponownie, zapisane faktury zostają. Zamiast tego można też wrzucić do folderu pliki XML pobrane ręcznie.

## Pliki wejściowe

### `baza/baza_produktow.csv` — baza produktów (wspólna dla wszystkich lat)

Jeden wiersz na EAN. `Inne nazwy` (rozdzielone `|`) to inne nazwy tego samego produktu.
Jeśli różne produkty mają ten sam kod (np. puszki z inną kartą promo), dodaj literę: `820650876202-A`, `820650876202-B`.
W plikach rocznych może zostać wspólny kod — `main.py` wybierze wariant po nazwie.
Wielkość liter, dodatkowe spacje i ` - ` nie mają znaczenia (`151 - Booster` = `151 Booster`).

```csv
EAN,Nazwa,Inne nazwy
PKM-151-BOOSTER,151 Booster,
810155273231,Origins Booster,Riftbound Origins Booster
```

`main.py` uzupełnia po nazwie puste EAN-y oraz `❌ BRAK W BAZIE`, a na początku wypisuje:
produkty bez EAN, EAN-y spoza bazy i EAN-y niezgodne z nazwą.

### `baza/receptury.csv` — zawartość produktów (wspólna dla wszystkich lat)

Co powstaje z otwarcia **jednej** sztuki produktu, jeden wiersz na każdy rodzaj zawartości.
EAN-y można pominąć, jeśli nazwy są w bazie produktów.

```csv
EAN produktu,Produkt,EAN zawartości,Zawartość,Ilość
820650853067,151 Mini Tin Mix,PKM-151-BOOSTER,151 Booster,2
```

### `zakupy.csv` ✅ wymagany

| Kolumna | Format | Przykład |
|---|---|---|
| Data zakupu | DD-MM-YYYY | 15-01-2026 |
| Nazwa | tekst | Phantasmal Flames Booster |
| EAN | tekst/liczba | 196214126084 |
| Cena Brutto | liczba PL | 36,45 zł |
| Cena netto | liczba PL | 29,63 zł |
| Ilość | liczba | 650 |
| Koszt całkowity netto | liczba PL | 19 259,50 zł |

```csv
Data zakupu,Nazwa,EAN,Cena Brutto,Cena netto,Ilość,Koszt całkowity netto
15-01-2026,Phantasmal Flames Booster,196214126084,14,22 zł,11,56 zł,216,2 496,96 zł
25-06-2026,Phantasmal Flames Booster,196214126084,36,45 zł,29,63 zł,650,19 259,50 zł
```

Darmowe sztuki (np. 1 gratis przy zakupie 35) dopisz jako osobny zakup z ceną netto `0,00 zł`.

### `sprzedaze.csv` ✅ wymagany

| Kolumna | Format | Przykład |
|---|---|---|
| Data | DD-MM-YYYY | 26-06-2026 |
| Nazwa | tekst | Phantasmal Flames Booster |
| EAN | tekst/liczba | 196214126084 |
| Liczba sztuk | liczba | 10 |
| Cena brutto za sztukę | liczba PL | 36,45 zł |
| VAT % | liczba | 23 |
| Cena netto za sztukę | liczba PL | 29,63 zł |
| Suma netto | liczba PL | 296,30 zł |

```csv
Data,Nazwa,EAN,Liczba sztuk,Cena brutto za sztukę,VAT %,Cena netto za sztukę,Suma netto
26-06-2026,Phantasmal Flames Booster,196214126084,10,36,45 zł,23,29,63 zł,296,30 zł
```

### `transformacje.csv` ⬜ opcjonalny

Otwarcia produktów, jeden wiersz na otwarcie. Zawartość pochodzi z `baza/receptury.csv`.
EAN można pominąć, jeśli nazwa jest w bazie produktów. Otwarcia bez receptury są pomijane i wypisywane na początku.

```csv
Data,Nazwa,EAN,Liczba Sztuk
05-01-2027,151 Mini Tin Mix,,3
```

Pliki `produkty_zuzyte.csv` i `produkty_powstale.csv` służą do wyjątków: wymian, pakowania boosterów
w boxy i produktów o zmiennej zawartości. Tej samej transformacji nie wpisuj w obu miejscach.
Jeśli ręczny wpis nie zgadza się z recepturą, `main.py` wypisze różnicę.

### `wyjatki.csv` ⬜ opcjonalny

Ręczne transformacje, które celowo różnią się od receptury. `main.py` nie ostrzega o nich, tylko wypisuje ich ID.
Obliczenia się nie zmieniają. Po zmianie numeracji ID popraw też ten plik.

```csv
ID Operacji,Powód
22,Jeden blister miał 2x Scarlet & Violet Booster (błąd producenta)
```

### `produkty_zuzyte.csv` ⬜ opcjonalny

Produkty zużyte w transformacjach (np. rozbicie Display na pojedyncze boostery).

```csv
ID Operacji,Data Transformacji,Nazwa,EAN,Liczba Sztuk
1,01-01-2026,151 Mini Tin Mix,820650853067,3
```

### `produkty_powstale.csv` ⬜ opcjonalny

Produkty powstałe z transformacji. Cena jednostkowa jest obliczana automatycznie
z kosztu FIFO zużytych produktów — nie trzeba jej wpisywać.

```csv
ID Operacji (Produkty zużyte),Nazwa,EAN,Liczba Sztuk
1,151 Booster,PKM-151-BOOSTER,6
```

### `marketing.csv` ⬜ opcjonalny

Produkty wydane na cele marketingowe (prezenty, recenzje). Pomniejszają stan magazynowy,
koszt FIFO jest traktowany jako koszt marketingu.

```csv
Nazwa,EAN,Ilosc
151 Booster,PKM-151-BOOSTER,2
```

### `spis_calosc.csv` ⬜ opcjonalny (tylko dla `remament_diff.py`)

Fizyczny spis z natury. Ten sam produkt może wystąpić w kilku wierszach (np. różne półki), ilości się sumują.
Wpisz `0`, jeśli produktu nie ma. Pusta ilość lub brak wiersza oznacza „nie policzono”. Kolumna EAN jest opcjonalna.

```csv
Nazwa,Ilosc
151 Booster Bundle,107
```

### `koszty.csv` ⬜ opcjonalny

Koszty operacyjne niezwiązane z towarem (wysyłka, opakowania, prowizje).
Nie pomniejszają podstawy ryczałtu, ale są śledzone dla pełnego obrazu rentowności.

```csv
Data,Kategoria,Opis,Kwota_netto
15-01-2026,Wysyłka,Paczka InPost - zamówienie #1234,12.50
20-01-2026,Opakowania,Koperty bąbelkowe x100,45.00
```

### `doradztwo.csv` ⬜ opcjonalny (tylko dla `porownanie_podatkowe.py`)

Przychody i koszty z innych rodzajów działalności (np. doradztwo IT).
Sumowane z przychodami TCG do łącznego porównania podatkowego.

```csv
Data,Opis,Przychod_netto,Koszt_netto
10-01-2026,Faktura konsultacje styczeń,5000.00,0.00
```

## Pliki wyjściowe

Generowane w `<rok>/podsumowanie/` po uruchomieniu `main.py`:

| Plik | Zawartość |
|---|---|
| `remanent_fifo_szczegolowy.csv` | Każda pozostała partia z datą zakupu i ceną |
| `remanent_fifo_podsumowanie.csv` | Stan magazynu zagregowany per produkt |
| `sprzedaz_fifo.csv` | Log sprzedaży z kosztem FIFO i marżą per transakcja |
| `marza_po_produktach.csv` | Marża i narzut zagregowane per produkt |
| `koszty_dodatkowe_podsumowanie.csv` | Koszty operacyjne per kategoria |
| `remanent_diff_<rok>.csv` | Różnice między FIFO a spisem (z `remament_diff.py`) |
| `koszty_zakupow.csv` | Łączny koszt zakupów roku (wczytywany przez kolejny rok) |
| `podsumowanie_<rok>.txt` | Pełne podsumowanie finansowe roku w czytelnej formie |
| `porownanie_podatkowe_<rok>.txt` | Wynik porównania ryczałt vs liniowy |

## Jak działa FIFO między latami

Skrypt automatycznie wczytuje remanent końcowy poprzedniego roku:

```
2025/podsumowanie/remanent_fifo_szczegolowy.csv  →  punkt startowy dla 2026
2026/podsumowanie/remanent_fifo_szczegolowy.csv  →  punkt startowy dla 2027
```

Wystarczy uruchomić `main.py 2026` — nie trzeba nic robić ręcznie.

## Transformacje

Transformacje są przetwarzane według daty, a w obrębie dnia w kolejności wpisów (najpierw pliki ręczne).

Transformacje pozwalają na przeliczanie produktów (np. rozbicie Display na pojedyncze boostery).
Koszt FIFO zużytych produktów jest automatycznie rozdzielany na powstałe proporcjonalnie
do ich średnich cen sprzedaży. Jeśli produkt nie ma historii sprzedaży, stosowany jest
równy podział kosztu.

```
10x 151 Mini Tin Display (804,87 PLN łącznie)
  → 10x 151 Mini Tin Mix @ 80,49 PLN/szt.  (osobna transformacja)
    → 3x 151 Mini Tin Mix zużyte
      → 6x 151 Booster @ 28,05 PLN/szt.
```

## Testy

```bash
uv run pytest -v                    # wszystkie testy
uv run pytest tests/test_fifo.py -v # tylko testy silnika FIFO
uv run pytest -v --tb=short         # skrócony traceback przy błędach
```

## Uwagi

- Liczby w plikach CSV mogą używać formatu polskiego (`12,50` lub `12.50`, ze spacją lub `\xa0` jako separatorem tysięcy, z lub bez `zł`)
- Daty w formacie `DD-MM-YYYY` (myślnik) lub `DD.MM.YYYY` (kropka) — obie obsługiwane
- Kolumna EAN jest kluczem do dopasowania produktów między plikami — niespójne EAN-y mogą powodować ujemne stany magazynowe
- Ujemne stany (`brak_zakupu`) oznaczają brakujące transformacje lub błędne EAN-y — znikają po uzupełnieniu danych
