#!/usr/bin/env python3
"""Zamienia faktury zakupowe z KSeF (XML) na wiersze zakupy.csv."""

import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, replace
from datetime import date
from fractions import Fraction
from pathlib import Path
from statistics import median
from typing import Dict, List, Optional, Set, Tuple

import pandas as pd

from data_loader import parse_pl_date, parse_pl_number
from ksef_boxes import MIN_PACZEK_W_PUDELKU, Boxes, is_box
from name_match import NameMatcher, load_set_codes, piece_count
from product_db import (SEPARATOR_NAZW, ProductDatabase, clean_ean, load_product_database, normalize_name,
                        print_items)
from recipes import load_recipes

TOWAR, WYSYLKA, KOSZT, POMIN, SPRAWDZ = 'towar', 'wysyłka', 'koszt', 'pomiń', 'sprawdź'
PUDELKA, PACZKI = 'pudełka', 'paczki'
PYTAJ, PODZIAL = 'pytaj', 'podział'
PASUJE_DO_ZAKUPOW = 'pasuje do zakupy.csv'
EAN_Z_FAKTURY = 'EAN z faktury'
ROZPOZNANE_PO_NAZWIE = 'rozpoznane po nazwie'
PODOBNA_NAZWA = 'podobna nazwa'
MAKS_ROZNICA_CENY = 2
MIN_POZYCJI_Z_PACZKAMI = 2
CALY_SPRZEDAWCA = '*'
NAZWA_WYSYLKI = re.compile(r'^(koszty? )?(dostaw|wysyłk|przesyłk|transport)|^(usługa|opłata za) (dostaw|wysyłk|przesyłk)', re.IGNORECASE)
NAZWA_OGOLNA = 'ogólna nazwa, wpisz produkt z tej faktury'
TOWAR_MIESZANY = f'mieszany towar, wpisz rodzaj {PODZIAL} i ilość każdego produktu'
ILOSC_PRODUKTU = re.compile(r'(\d+) ?[x×] ?(.+)', re.IGNORECASE)
SLOWA_OGOLNE = set('''
    pokemon pok pkm tcg ccg one piece card game cards magic the gathering mtg disney lorcana riftbound league of legends
    booster boosters box boxes boosterbox display bundle etb elite trainer blister pack packs tin mini case starter deck
    premium collection sleeved item product produkt towar karty karta kart do gry gra karciana zestaw puszka kolekcja
    kolekcjonerska kolekcjonerskie nowy nowa new en eng english ang szt sztuk pre order preorder rebel
'''.split())
KOD_EAN = re.compile(r'0*[1-9]\d{7,}')
KOLUMNY_SLOWNIKA = ['NIP', 'Sprzedawca', 'Nazwa na fakturze', 'Rodzaj', 'EAN', 'Produkt', 'Mnożnik', 'Podpowiedź']
KOLUMNY_KOSZTOW = ['Data', 'Kategoria', 'Opis', 'Kwota_netto']
KOLUMNY_ZAKUPOW = ['Data zakupu', 'Nazwa', 'EAN', 'Cena Brutto', 'Cena netto', 'Ilość', 'Koszt całkowity netto']
RODZAJE_Z_POZYCJAMI = {'VAT', 'ROZ', 'UPR'}
# Zakupy bywają wpisywane do arkusza długo po fakturze, ale rzadko przed nią.
DNI_PRZED_FAKTURA = 14
DNI_PO_FAKTURZE = (14, 90)
DNI_PO_FAKTURZE_KOSZTY = 30
DNI_ZBIORCZEGO_KOSZTU = 90

Key = Tuple[str, str]


@dataclass(eq=False)
class InvoiceLine:
    nip: str
    seller: str
    invoice: str
    day: date
    name: str
    gtin: str
    quantity: float
    net_total: float
    vat_rate: Optional[int]
    recorded: Optional['Purchase'] = None
    shipping: float = 0.0
    corrected_by: str = ''

    @property
    def key(self) -> Key:
        return self.nip, normalize_name(self.name)

    def __str__(self):
        return f"{self.day:%d-%m-%Y} {self.seller}, {self.invoice}: {self.name} × {self.quantity:g}"


@dataclass
class DictionaryEntry:
    nip: str
    seller: str
    name: str
    kind: str = SPRAWDZ
    ean: str = ''
    product: str = ''
    multiplier: Fraction = Fraction(1)
    hint: str = ''


@dataclass(eq=False)
class Purchase:
    day: date
    ean: str
    product: str
    quantity: float
    net_price: float

    def __str__(self):
        return f"{self.day:%d-%m-%Y}: {self.quantity:g} × {format_pln(self.net_price)}"


def xml_text(element: ET.Element, path: str) -> str:
    return (element.findtext('/'.join(f'{{*}}{tag}' for tag in path.split('/'))) or '').strip()


@dataclass(eq=False)
class Cost:
    day: date
    category: str
    description: str
    net_total: float

    def __str__(self):
        return f"{self.day:%d-%m-%Y} {self.description}, {self.category}, {format_pln(self.net_total)}"


@dataclass
class ImportResult:
    new_purchases: pd.DataFrame
    similar_purchases: pd.DataFrame
    new_costs: List[Cost]
    similar_costs: List[Tuple[Cost, List[Cost]]]
    questions: List[InvoiceLine]
    mixed: List[InvoiceLine]
    confirmed: List[Tuple[DictionaryEntry, List[InvoiceLine]]]


@dataclass
class LineChange:
    name: str
    gtin: str
    quantity: float
    net_total: float
    vat_rate: Optional[int]


@dataclass
class Correction:
    nip: str
    seller: str
    number: str
    day: date
    corrected: str
    changes: List[LineChange]
    differences_only: bool

    def __str__(self):
        return f"{self.day} {self.seller}, {self.number}: korekta do {self.corrected}"


def line_net_total(row: ET.Element, quantity: float, vat_rate: Optional[int]) -> Optional[float]:
    def number(tag: str) -> Optional[float]:
        value = xml_text(row, tag)
        return float(value) if value else None

    vat = 1 + (vat_rate or 0) / 100
    discount = number('P_10') or 0
    if number('P_11') is not None:
        return number('P_11')
    if number('P_11A') is not None:
        return number('P_11A') / vat
    if number('P_9A') is not None:
        return number('P_9A') * quantity - discount
    if number('P_9B') is not None:
        return (number('P_9B') * quantity - discount) / vat
    return None


def row_vat_rate(row: ET.Element) -> Optional[int]:
    rate = xml_text(row, 'P_12')
    return int(rate) if rate.isdigit() else None


def exchange_rate(invoice: ET.Element, row: ET.Element) -> Optional[float]:
    if xml_text(invoice, 'KodWaluty') == 'PLN':
        return 1.0
    rate = float(xml_text(row, 'KursWaluty') or xml_text(invoice, 'KursWalutyZ') or 0)
    return rate if rate > 0 else None


def is_ean(code: str) -> bool:
    if not KOD_EAN.fullmatch(code) or len(code) > 14:
        return False
    digits = [int(digit) for digit in reversed(code)]
    return sum(digit * (3 if place % 2 else 1) for place, digit in enumerate(digits)) % 10 == 0


def row_code(row: ET.Element) -> str:
    """Niektóre sklepy wpisują EAN w pole z własnym kodem towaru."""
    index = xml_text(row, 'Indeks')
    return xml_text(row, 'GTIN') or (index if is_ean(index) else '')


def merge_lines(lines: List[InvoiceLine]) -> List[InvoiceLine]:
    """Łączy pozycje z tym samym produktem, bo niektóre sklepy wypisują każdą sztukę osobno."""
    merged = {}
    for line in lines:
        key = line.key, line.gtin, line.day, line.vat_rate
        if key in merged:
            merged[key].quantity += line.quantity
            merged[key].net_total += line.net_total
        else:
            merged[key] = line
    return list(merged.values())


def spread_cost(lines: List[InvoiceLine], cost: float):
    """Rozkłada rabat (ujemny koszt) na produkty z faktury proporcjonalnie do ich wartości."""
    total = sum(line.net_total for line in lines)
    for line in lines:
        line.net_total += cost * line.net_total / total if total else cost / len(lines)


def parse_invoice(xml: bytes) -> Tuple[List[InvoiceLine], List[str]]:
    """Zwraca pozycje faktury oraz powody, dla których trzeba ją sprawdzić ręcznie."""
    root = ET.fromstring(xml)
    invoice = root.find('{*}Fa')
    if invoice is None:
        return [], ['nieobsługiwany format faktury']

    seller = xml_text(root, 'Podmiot1/DaneIdentyfikacyjne/Nazwa')
    nip = xml_text(root, 'Podmiot1/DaneIdentyfikacyjne/NIP')
    number = xml_text(invoice, 'P_2')
    issued = xml_text(invoice, 'P_1')
    label = f"{issued} {seller}, {number}"

    kind, currency = xml_text(invoice, 'RodzajFaktury'), xml_text(invoice, 'KodWaluty')
    if kind not in RODZAJE_Z_POZYCJAMI:
        return [], [f"{label}: faktura typu {kind}, {xml_text(invoice, 'P_15')} {currency} brutto"]
    rows = invoice.findall('{*}FaWiersz')
    if not rows:
        return [], [f"{label}: faktura bez pozycji"]
    if not all(exchange_rate(invoice, row) for row in rows):
        return [], [f"{label}: waluta {currency} bez kursu"]

    lines, problems, discount, gross_total = [], [], 0.0, 0.0
    for row in rows:
        name = xml_text(row, 'P_7')
        quantity = float(xml_text(row, 'P_8B') or 0)
        vat_rate = row_vat_rate(row)
        net_total = line_net_total(row, quantity, vat_rate)
        gross_total += (net_total or 0) * (1 + (vat_rate or 0) / 100)
        if net_total is not None:
            net_total *= exchange_rate(invoice, row)

        if net_total is not None and net_total < 0:
            discount -= net_total
        elif not name or quantity <= 0 or net_total is None:
            problems.append(f"{label}: pozycja '{name}' bez ilości albo wartości")
        else:
            day = xml_text(row, 'P_6A') or xml_text(invoice, 'P_6') or issued
            lines.append(InvoiceLine(nip, seller, number, date.fromisoformat(day[:10]), name,
                                     row_code(row), quantity, net_total, vat_rate))

    if discount >= sum(line.net_total for line in lines) > 0:
        return [], [*problems, f"{label}: rabat większy niż wartość produktów"]
    if discount and lines:
        spread_cost(lines, -discount)
    printed_total = float(xml_text(invoice, 'P_15') or 0)
    if kind == 'VAT' and abs(gross_total - printed_total) > 0.02 * len(rows) + 0.01:
        problems.append(f"{label}: pozycje dają {format_pln(gross_total)}, a faktura {format_pln(printed_total)}")
    return merge_lines(lines), problems


def is_correction(xml: bytes) -> bool:
    return xml_text(ET.fromstring(xml), 'Fa/RodzajFaktury') == 'KOR'


def row_changes(invoice: ET.Element, rows: List[ET.Element]) -> List[LineChange]:
    """Zamienia pary wierszy 'przed' i 'po' na zmiany. Wiersze bez pary są zmianą same w sobie."""
    changes: Dict[str, LineChange] = {}
    for row in sorted(rows, key=lambda row: xml_text(row, 'StanPrzed') != '1'):
        before = xml_text(row, 'StanPrzed') == '1'
        name, quantity, vat_rate = xml_text(row, 'P_7'), float(xml_text(row, 'P_8B') or 0), row_vat_rate(row)
        net_total = (line_net_total(row, quantity, vat_rate) or 0.0) * exchange_rate(invoice, row)
        sign = -1 if before else 1
        # Wiersz 'po' ma ten sam numer, ale może mieć poprawioną nazwę, a szukamy nazwy z pierwotnej faktury.
        change = changes.setdefault(xml_text(row, 'NrWierszaFa') or name, LineChange(name, row_code(row), 0.0, 0.0, vat_rate))
        change.quantity += sign * quantity
        change.net_total += sign * net_total
        change.vat_rate = vat_rate
    return [change for change in changes.values() if abs(change.quantity) > 1e-6 or abs(change.net_total) >= 0.005]


def parse_correction(xml: bytes) -> Tuple[Optional[Correction], List[str]]:
    """Zwraca zmiany z faktury korygującej oraz powody, dla których trzeba ją sprawdzić ręcznie."""
    root = ET.fromstring(xml)
    invoice = root.find('{*}Fa')
    seller = xml_text(root, 'Podmiot1/DaneIdentyfikacyjne/Nazwa')
    number, issued, currency = (xml_text(invoice, tag) for tag in ('P_2', 'P_1', 'KodWaluty'))
    printed_total = float(xml_text(invoice, 'P_15') or 0)
    label = f"{issued} {seller}, {number}: faktura typu KOR, {xml_text(invoice, 'P_15')} {currency} brutto"

    rows = invoice.findall('{*}FaWiersz')
    if not rows and abs(printed_total) < 0.005:
        return None, []
    corrected = [xml_text(data, 'NrFaKorygowanej') for data in invoice.findall('{*}DaneFaKorygowanej')]
    if not rows or len(corrected) != 1 or not all(exchange_rate(invoice, row) for row in rows):
        return None, [label]

    gross_total = 0.0
    for row in rows:
        vat_rate = row_vat_rate(row)
        net_total = line_net_total(row, float(xml_text(row, 'P_8B') or 0), vat_rate) or 0.0
        gross_total += (-1 if xml_text(row, 'StanPrzed') == '1' else 1) * net_total * (1 + (vat_rate or 0) / 100)
    if abs(gross_total - printed_total) > 0.02 * len(rows) + 0.01:
        return None, [f"{label}, a pozycje dają {format_pln(gross_total)}"]

    differences_only = all(xml_text(row, 'StanPrzed') != '1' for row in rows)
    return Correction(xml_text(root, 'Podmiot1/DaneIdentyfikacyjne/NIP'), seller, number, date.fromisoformat(issued[:10]),
                      corrected[0], row_changes(invoice, rows), differences_only), []


def changed_quantity(change: LineChange, line: InvoiceLine, differences_only: bool) -> float:
    """W korekcie z samymi różnicami zmiana ceny też ma wpisaną ilość, choć liczba sztuk się nie zmienia."""
    if not differences_only or change.quantity < 0:
        return change.quantity
    unit_price = line.net_total / line.quantity
    same_price = change.net_total > 0 and abs(change.net_total / change.quantity - unit_price) <= 0.01 * unit_price
    return change.quantity if same_price else 0.0


def is_cost(line: InvoiceLine, entries: Dict[Key, DictionaryEntry]) -> bool:
    entry = entries.get(line.key) or entries.get((line.nip, CALY_SPRZEDAWCA))
    return entry is not None and entry.kind == KOSZT


def apply_corrections(lines: List[InvoiceLine], corrections: List[Correction], entries: Dict[Key, DictionaryEntry]
                      ) -> Tuple[List[InvoiceLine], List[InvoiceLine], List[str]]:
    """Uwzględnia korekty w pierwotnych fakturach, a przy kosztach dopisuje je jako osobne pozycje.

    Zwraca pozycje po korektach, pozycje zwrócone w całości i korekty do ręcznego sprawdzenia.
    """
    lines, returned, problems = list(lines), [], []
    for correction in sorted(corrections, key=lambda c: c.day):
        original = {line.key: line for line in lines if (line.nip, line.invoice) == (correction.nip, correction.corrected)}
        updated: Dict[Key, InvoiceLine] = {}
        for change in correction.changes:
            key = correction.nip, normalize_name(change.name)
            line = updated.get(key) or original.get(key)
            if line is None:
                break
            if is_cost(line, entries):
                net_total = change.net_total + (updated[key].net_total if key in updated else 0.0)
                updated[key] = replace(line, invoice=correction.number, day=correction.day, net_total=net_total)
                continue
            updated[key] = replace(
                line, quantity=line.quantity + changed_quantity(change, line, correction.differences_only),
                net_total=line.net_total + change.net_total, vat_rate=change.vat_rate, corrected_by=correction.number)
            if updated[key].quantity < -1e-6 or updated[key].net_total < -0.05:
                break
        else:
            for key, line in updated.items():
                if line.invoice != correction.number:
                    lines.remove(original[key])
                if line.quantity > 1e-6:
                    lines.append(line)
                else:
                    returned.append(original[key])
            continue
        problems.append(f"{correction}, nie pasuje do pobranej faktury")
    return lines, returned, problems


def read_invoices(files: List[Path], entries: Dict[Key, DictionaryEntry]
                  ) -> Tuple[List[InvoiceLine], List[InvoiceLine], List[str]]:
    """Zwraca pozycje po korektach, pozycje zwrócone w całości i faktury do ręcznego sprawdzenia."""
    lines, corrections, to_check = [], [], []
    for file in files:
        xml = file.read_bytes()
        if is_correction(xml):
            correction, problems = parse_correction(xml)
            corrections += [correction] if correction else []
        else:
            invoice_lines, problems = parse_invoice(xml)
            lines += invoice_lines
        to_check += problems
    lines, returned, problems = apply_corrections(lines, corrections, entries)
    return lines, returned, to_check + problems


def returned_in_sheet(returned: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], purchases: List[Purchase],
                      boxes: Boxes) -> List[str]:
    """Szuka w zakupach towaru, który według korekty został zwrócony w całości."""
    found = []
    for line in returned:
        entry = entries.get(line.key)
        if entry is None or entry.kind != TOWAR:
            continue
        forms = boxes.forms(entry.ean, line_quantity(line, entry))
        found += [f"{line} → {p.product}, {p}" for p in purchases
                  if (p.ean, p.quantity) in forms and same_cost(line.net_total, line.quantity, p)
                  and recorded_near(line, p, DNI_PO_FAKTURZE[-1])]
    return found


def parse_multiplier(value: str) -> Fraction:
    """'36' to 36 sztuk w jednej z faktury, a '/36' to jedna sztuka z 36 na fakturze."""
    match = re.fullmatch(r'(?:(\d+)|1?/(\d+))', value.replace(' ', '') or '1')
    number = int(match[1] or match[2]) if match else 0
    if number < 1:
        raise ValueError(f"niepoprawny mnożnik '{value}'")
    return Fraction(number) if match[1] else Fraction(1, number)


def format_multiplier(value: Fraction) -> str:
    # Zapis 1/36 arkusz kalkulacyjny zamieniłby na datę.
    value = Fraction(value)
    return str(value.numerator) if value.denominator == 1 else f'/{value.denominator}'


def parse_split(text: str, database: ProductDatabase) -> List[Tuple[int, str]]:
    """'2 × Produkt A | 4 × Produkt B' to ilość i nazwa każdego produktu z jednej pozycji faktury."""
    parts = []
    for part in text.split(SEPARATOR_NAZW):
        match = ILOSC_PRODUKTU.fullmatch(part.strip())
        if not match or int(match[1]) < 1:
            raise ValueError(f"przy rodzaju '{PODZIAL}' wpisz w kolumnie Produkt np. 2 × Produkt A | 4 × Produkt B")
        ean = database.find_ean(match[2])
        if not ean:
            raise ValueError(f"produktu '{match[2]}' nie ma w bazie produktów")
        parts.append((int(match[1]), database.names[ean]))
    return parts


def parse_entry(row: dict, database: ProductDatabase) -> DictionaryEntry:
    nip, name, product = row['NIP'].strip(), row['Nazwa na fakturze'], row['Produkt'].strip()
    kind = row['Rodzaj'].strip().lower() or SPRAWDZ
    ean = '' if kind == KOSZT else database.resolve_ean(product, clean_ean(row['EAN']))

    if kind not in (TOWAR, WYSYLKA, KOSZT, POMIN, SPRAWDZ, PUDELKA, PACZKI, PYTAJ, PODZIAL):
        raise ValueError(f"nieznany rodzaj '{kind}'")
    if kind == PODZIAL:
        parse_split(product, database)
        if not name.strip().endswith(']'):
            raise ValueError(f"rodzaj '{PODZIAL}' działa tylko z nazwą z numerem faktury, np. 'Tin MIX [FV/1]'")
    if kind == KOSZT and (not product or database.find_ean(product)):
        raise ValueError(f"przy rodzaju '{KOSZT}' wpisz w kolumnie Produkt kategorię, np. Wysyłki")
    if kind != KOSZT and database.find_ean(product) not in ('', ean):
        raise ValueError(f"EAN {ean} nie pasuje do produktu '{product}'")
    if kind == TOWAR and ean not in database.names:
        raise ValueError(f"produktu '{product}' {ean} nie ma w bazie produktów")
    if name.strip() == CALY_SPRZEDAWCA and kind not in (POMIN, KOSZT, SPRAWDZ, PUDELKA, PACZKI):
        raise ValueError(f"'{CALY_SPRZEDAWCA}' działa tylko z rodzajem '{POMIN}', '{KOSZT}', '{PUDELKA}' albo '{PACZKI}'")
    if name.strip() != CALY_SPRZEDAWCA and kind in (PUDELKA, PACZKI):
        raise ValueError(f"rodzaj '{kind}' działa tylko z nazwą '{CALY_SPRZEDAWCA}'")
    return DictionaryEntry(nip, row['Sprzedawca'], name, kind, ean, database.names.get(ean, product),
                           parse_multiplier(row['Mnożnik'].strip()), row['Podpowiedź'])


def load_dictionary(path: Path, database: ProductDatabase) -> Dict[Key, DictionaryEntry]:
    entries, mistakes = {}, []
    if not path.exists():
        return entries
    for line, row in enumerate(pd.read_csv(path, dtype=str).fillna('').to_dict('records'), start=2):
        try:
            entry = parse_entry(row, database)
            key = entry.nip, normalize_name(entry.name)
            if key in entries:
                raise ValueError(f"'{entry.name}' występuje drugi raz")
            entries[key] = entry
        except ValueError as error:
            mistakes.append(f"wiersz {line}: {error}")
    if mistakes:
        raise ValueError(f"Popraw {path.name}:\n  " + '\n  '.join(mistakes))
    return entries


def save_dictionary(path: Path, entries: Dict[Key, DictionaryEntry]):
    ordered = sorted(entries.values(), key=lambda e: (e.kind != SPRAWDZ, e.name != CALY_SPRZEDAWCA, e.seller, e.name))
    rows = [[e.nip, e.seller, e.name, e.kind, e.ean, e.product, format_multiplier(e.multiplier), e.hint] for e in ordered]
    pd.DataFrame(rows, columns=KOLUMNY_SLOWNIKA).to_csv(path, index=False)


def load_purchases(path: Path, database: ProductDatabase) -> List[Purchase]:
    df = pd.read_csv(path, dtype=str)
    df = df[df['Nazwa'].notna()]
    return [
        Purchase(date.fromisoformat(parse_pl_date(row['Data zakupu'])),
                 database.resolve_ean(row['Nazwa'], clean_ean(row['EAN'])), row['Nazwa'].strip(),
                 float(row['Ilość']), parse_pl_number(row['Cena netto']))
        for row in df.to_dict('records')
    ]


def apply_whole_sellers(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry]
                        ) -> Tuple[List[InvoiceLine], List[InvoiceLine]]:
    """Oddziela pozycje sprzedawców oznaczonych w całości. Zwraca pozostałe pozycje i te, które są kosztem."""
    whole = {nip: entry for (nip, name), entry in entries.items() if name == CALY_SPRZEDAWCA and entry.kind in (POMIN, KOSZT)}
    for key in [key for key, entry in entries.items()
                if key[0] in whole and key[1] != CALY_SPRZEDAWCA and entry.kind in (SPRAWDZ, WYSYLKA)]:
        del entries[key]
    rest = [line for line in lines if line.nip not in whole or line.key in entries]
    costs = [line for line in lines if line.nip in whole and line.key not in entries and whole[line.nip].kind == KOSZT]
    return rest, costs


def cost_entry(line: InvoiceLine, entries: Dict[Key, DictionaryEntry]) -> DictionaryEntry:
    return entries.get(line.key) or entries[line.nip, CALY_SPRZEDAWCA]


def to_costs(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry]) -> List[Cost]:
    """Sumuje koszty z jednej faktury w tej samej kategorii do jednego wiersza."""
    costs = {}
    for line in lines:
        entry = cost_entry(line, entries)
        key = line.nip, line.invoice, entry.product
        if key not in costs:
            costs[key] = Cost(line.day, entry.product, f'{entry.seller}, {line.invoice}', 0.0)
        costs[key].net_total += line.net_total
        costs[key].day = max(costs[key].day, line.day)
    return [cost for cost in costs.values() if abs(cost.net_total) >= 0.005]


def cost_recorded_near(cost: Cost, recorded: Cost) -> bool:
    return -DNI_PRZED_FAKTURA <= (recorded.day - cost.day).days <= DNI_PO_FAKTURZE_KOSZTY


def take_recorded_costs(costs: List[Cost], recorded: List[Cost]) -> List[Cost]:
    """Usuwa z recorded koszty znalezione na fakturach. Zwraca te, których w koszty.csv nie ma."""
    pairs = [(abs((cost.day - r.day).days), cost, r) for cost in costs for r in recorded
             if abs(cost.net_total - r.net_total) <= 0.02 and cost_recorded_near(cost, r)]
    missing = list(costs)
    for _, cost, match in sorted(pairs, key=lambda pair: pair[0]):
        if cost in missing and match in recorded:
            missing.remove(cost)
            recorded.remove(match)
    return missing


def same_cost_seller(cost: Cost, recorded: Cost) -> bool:
    return (cost.category == recorded.category and bool(recorded.description)
            and cost.description.lower().startswith(recorded.description.lower()))


def take_combined_costs(costs: List[Cost], recorded: List[Cost]) -> List[Cost]:
    """Usuwa z recorded wiersze, które są sumą kilku kolejnych faktur jednego sprzedawcy. Zwraca pozostałe koszty."""
    missing = list(costs)
    for r in list(recorded):
        invoices = sorted((c for c in missing if same_cost_seller(c, r)
                           and -DNI_PRZED_FAKTURA <= (r.day - c.day).days <= DNI_ZBIORCZEGO_KOSZTU), key=lambda c: c.day)
        runs = [invoices[start:end] for start in range(len(invoices)) for end in range(start + 2, len(invoices) + 1)]
        matching = [run for run in runs if abs(sum(c.net_total for c in run) - r.net_total) <= 0.01 * len(run)]
        if matching:
            recorded.remove(r)
            for cost in max(matching, key=len):
                missing.remove(cost)
    return missing


def suggest_cost_sellers(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], recorded: List[Cost]):
    """Podpowiada kategorię dla sprzedawców, których faktury zgadzają się z wpisami w koszty.csv."""
    products = {key[0] for key, entry in entries.items() if entry.kind != KOSZT and entry.ean}
    invoices = {}
    for line in lines:
        if line.nip not in products and (line.nip, CALY_SPRZEDAWCA) not in entries:
            invoice = invoices.setdefault((line.nip, line.invoice), Cost(line.day, '', line.nip, 0.0))
            invoice.net_total += line.net_total

    matches: Dict[str, List[Tuple[str, str]]] = {}
    for invoice in invoices.values():
        for r in recorded:
            if abs(invoice.net_total - r.net_total) <= 0.02 and cost_recorded_near(invoice, r):
                matches.setdefault(invoice.description, []).append((r.description, r.category))
    for nip, found in matches.items():
        description, category = max(set(found), key=found.count)
        entries[nip, CALY_SPRZEDAWCA] = DictionaryEntry(
            nip, description, CALY_SPRZEDAWCA, SPRAWDZ, '', category,
            hint=f'KOSZT? pasuje do koszty.csv, faktur: {len(found)}. Zmień rodzaj na {KOSZT}')


def spread_shipping(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry]) -> List[InvoiceLine]:
    """Dolicza wysyłkę do kosztu produktów z tej samej faktury, po równo na każdą sztukę."""
    products, shipping = {}, {}
    for line in lines:
        invoice, kind = (line.nip, line.invoice), entries[line.key].kind
        if kind == WYSYLKA:
            shipping[invoice] = shipping.get(invoice, 0) + line.net_total
        elif kind != POMIN:
            products.setdefault(invoice, []).append(line)
    for invoice, cost in shipping.items():
        found = products.get(invoice, [])
        pieces = sum(line.quantity for line in found)
        for line in found:
            line.shipping = cost * line.quantity / pieces
            line.net_total += line.shipping
    return [line for group in products.values() for line in group]


def load_costs(path: Path) -> List[Cost]:
    if not path.exists():
        return []
    df = pd.read_csv(path, dtype=str).dropna(subset=['Data', 'Kwota_netto']).fillna('')
    return [Cost(date.fromisoformat(parse_pl_date(row['Data'])), row['Kategoria'].strip(), row['Opis'].strip(),
                 parse_pl_number(row['Kwota_netto'])) for row in df.to_dict('records')]


def products_by_code(database: ProductDatabase) -> Dict[str, str]:
    # Kod na fakturze bywa 13- lub 14-cyfrowy, z zerami dopisanymi przed kodem z bazy.
    return {ean.lstrip('0'): ean for ean in database.names}


def separate_shared_names(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], database: ProductDatabase,
                          boxes: Boxes):
    """Dopisuje EAN do nazwy, gdy sprzedawca pod jedną (np. uciętą) nazwą ma na fakturach różne produkty."""
    codes: Dict[Key, Set[str]] = {}
    for line in lines:
        if line.gtin:
            codes.setdefault(line.key, set()).add(line.gtin.lstrip('0'))
    shared = {key for key, found in codes.items() if len(found) > 1}

    products = products_by_code(database)
    still_used = set()
    for line in lines:
        key = line.key
        if key not in shared or not line.gtin:
            continue
        entry, product = entries.get(key), products.get(line.gtin.lstrip('0'))
        if entry and entry.ean and product and same_product(entry.ean, product, boxes):
            still_used.add(key)
        else:
            line.name = f"{line.name} [{line.gtin.lstrip('0')}]"
    for key in shared - still_used:
        if key in entries and entries[key].kind == SPRAWDZ:
            del entries[key]


def same_product(ean: str, other: str, boxes: Boxes) -> bool:
    return boxes.to_packs(ean, Fraction(1))[0] == boxes.to_packs(other, Fraction(1))[0]


def is_generic(name: str) -> bool:
    """Czy nazwa nie mówi, z jakiego zestawu jest produkt, np. 'Item' albo 'Pokemon ETB Box (36)'."""
    plain = unicodedata.normalize('NFKD', name.lower()).encode('ascii', 'ignore').decode()
    words = re.findall(r'[a-z0-9]+', re.sub(r'\(\d+\)|\b\d-?pack\b', ' ', plain))
    return bool(words) and SLOWA_OGOLNE.issuperset(words)


def separate_invoices(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], database: ProductDatabase,
                      matcher: Optional[NameMatcher] = None) -> Tuple[List[InvoiceLine], List[InvoiceLine]]:
    """Dopisuje numer faktury do ogólnych nazw i mieszanego towaru, żeby odpowiedź dotyczyła tylko jednej faktury.

    Zwraca pozycje z ogólną nazwą i pozycje z mieszanym towarem.
    """
    codes = products_by_code(database)
    generic, mixed, unanswered = [], [], set()
    for line in lines:
        entry = entries.get(line.key)
        waiting = entry is None or entry.kind == SPRAWDZ
        ask = entry is not None and entry.kind == PYTAJ or (
            waiting and is_generic(line.name) and not KOD_EAN.fullmatch(line.gtin))
        is_mixed = bool(waiting and matcher and not database.find_ean(line.name)
                        and line.gtin.lstrip('0') not in codes and matcher.is_mixed(line.name))
        name = f'{line.name.strip()} [{line.invoice}]'
        if ask or is_mixed:
            (mixed if is_mixed else generic).append(line)
            if waiting:
                unanswered.add(line.key)
        if ask or is_mixed or (line.nip, normalize_name(name)) in entries:
            line.name = name
    for key in unanswered & entries.keys():
        del entries[key]
    return generic, mixed


def split_mixed(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], database: ProductDatabase
                ) -> List[InvoiceLine]:
    """Dzieli mieszane pozycje na produkty według ilości wpisanych w słowniku, z tą samą ceną za sztukę."""
    result = []
    for line in lines:
        entry = entries.get(line.key)
        if entry is None or entry.kind != PODZIAL:
            result.append(line)
            continue
        parts = parse_split(entry.product, database)
        pieces = sum(count for count, _ in parts)
        if pieces % line.quantity:
            raise ValueError(f"Podział '{entry.name}' ma {pieces} szt., a na fakturze jest {line.quantity:g}. Popraw słownik")
        result += [replace(line, name=product, gtin='', quantity=count, net_total=line.net_total * count / pieces)
                   for count, product in parts]
    return result


def add_new_names(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], database: ProductDatabase):
    eans = products_by_code(database)
    for line in lines:
        if line.key in entries:
            continue
        entry = entries[line.key] = DictionaryEntry(line.nip, line.seller, line.name)
        by_code, by_name = eans.get(line.gtin.lstrip('0'), ''), database.find_ean(line.name)
        if by_code or by_name:
            entry.kind, entry.ean = TOWAR, by_code or by_name
            entry.product = database.names[entry.ean]
            entry.hint = EAN_Z_FAKTURY if by_code else 'nazwa z bazy'
        elif NAZWA_WYSYLKI.match(line.name):
            entry.kind, entry.hint = WYSYLKA, 'doliczana do ceny produktów'


def same_cost(net_total: float, invoice_quantity: float, purchase: Purchase, shipping: float = 0.0) -> bool:
    """Cena w arkuszu może nie zawierać wysyłki, np. gdy była przepisana z proformy."""
    # Cena w arkuszu bywa zaokrąglona dwa razy: najpierw brutto, potem netto.
    rounding = 0.01 * max(purchase.quantity, invoice_quantity) + 0.02
    return -shipping - rounding <= purchase.quantity * purchase.net_price - net_total <= rounding


def days_apart(line: InvoiceLine, purchase: Purchase) -> int:
    return abs((line.day - purchase.day).days)


def recorded_near(line: InvoiceLine, purchase: Purchase, days_after: int) -> bool:
    return -DNI_PRZED_FAKTURA <= (purchase.day - line.day).days <= days_after


def line_quantity(line: InvoiceLine, entry: DictionaryEntry) -> Fraction:
    return Fraction(line.quantity) * entry.multiplier


def take_recorded(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], purchases: List[Purchase],
                  database: ProductDatabase, boxes: Boxes, without_shipping: bool = False) -> List[InvoiceLine]:
    """Usuwa z purchases zakupy znalezione na fakturach. Zwraca pozycje, których w zakupach nie ma."""
    pairs = []
    for line in lines:
        entry = entries[line.key]
        quantity = line_quantity(line, entry)
        forms = boxes.forms(entry.ean, quantity) + boxes.boxes_with_pack_code(entry.ean, quantity) if entry.ean else []
        pairs += [(days_apart(line, p), line, p) for p in purchases
                  if (p.ean, p.quantity) in forms and same_cost(line.net_total, line.quantity, p, line.shipping * without_shipping)]
    missing = list(lines)
    for _, line, purchase in sorted(pairs, key=lambda pair: pair[0]):
        if line in missing and purchase in purchases:
            line.recorded = purchase
            missing.remove(line)
            purchases.remove(purchase)
            entry = entries[line.key]
            if (purchase.ean, purchase.quantity) in boxes.boxes_with_pack_code(entry.ean, line_quantity(line, entry)):
                correct_pack_code(entry, purchase.ean, database)
    return missing


def correct_pack_code(entry: DictionaryEntry, box: str, database: ProductDatabase):
    if entry.hint == EAN_Z_FAKTURY:
        entry.ean, entry.product = box, database.names[box]
        entry.hint = 'pudełko z EAN-em paczki na fakturze'


def take_recorded_groups(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], purchases: List[Purchase],
                         boxes: Boxes, without_shipping: bool = False) -> List[InvoiceLine]:
    """Szuka jednego wiersza zakupów dla tego samego produktu z kilku faktur sprzedawcy z jednego dnia."""
    groups: Dict[tuple, List[Tuple[InvoiceLine, Fraction]]] = {}
    for line in lines:
        entry = entries[line.key]
        if entry.ean:
            pack, quantity = boxes.to_packs(entry.ean, line_quantity(line, entry))
            groups.setdefault((line.nip, pack, line.day), []).append((line, quantity))

    missing = list(lines)
    for (_, pack, _), group in groups.items():
        if len(group) < 2:
            continue
        forms = boxes.forms(pack, sum(quantity for _, quantity in group))
        net_total, invoiced = sum(line.net_total for line, _ in group), sum(line.quantity for line, _ in group)
        shipping = sum(line.shipping for line, _ in group) * without_shipping
        matching = [p for p in purchases
                    if (p.ean, p.quantity) in forms and same_cost(net_total, invoiced, p, shipping)]
        if matching:
            purchase = min(matching, key=lambda p: days_apart(group[0][0], p))
            purchases.remove(purchase)
            for line, _ in group:
                line.recorded = purchase
                missing.remove(line)
    return missing


def possible_multiplier(line: InvoiceLine, purchase: Purchase, boxes: Boxes) -> Optional[Fraction]:
    ratio = Fraction(purchase.quantity) / Fraction(line.quantity)
    if ratio.denominator == 1:
        return ratio
    packs = ratio.denominator
    if ratio.numerator != 1 or not is_box(purchase.product):
        return None
    expected = boxes.contents[purchase.ean][1] if purchase.ean in boxes.contents else None
    return ratio if packs == expected or (expected is None and packs >= MIN_PACZEK_W_PUDELKU) else None


def suggest_products(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], purchases: List[Purchase],
                     database: ProductDatabase, boxes: Boxes, days_after: int):
    """Podpowiada produkt, gdy tylko jeden pasuje datą, ilością i kosztem do wszystkich pozycji o tej nazwie."""
    candidates: Dict[Key, Dict[tuple, Set[Tuple[str, Fraction]]]] = {}
    for line in lines:
        entry = entries[line.key]
        if entry.kind != SPRAWDZ or entry.ean:
            continue
        found: Dict[tuple, Set[Tuple[str, Fraction]]] = {}
        for p in purchases:
            if (p.quantity and p.ean in database.names and same_cost(line.net_total, line.quantity, p)
                    and recorded_near(line, p, days_after)):
                multiplier = possible_multiplier(line, p, boxes)
                if multiplier:
                    found.setdefault(boxes.to_packs(p.ean, multiplier), set()).add((p.ean, multiplier))
        if found:
            earlier = candidates.get(line.key, found)
            candidates[line.key] = {packs: found[packs] | earlier[packs] for packs in found.keys() & earlier.keys()}

    for key, found in candidates.items():
        if len(found) != 1:
            continue
        [(packs, variants)] = found.items()
        as_boxes = [variant for variant in variants if variant[0] in boxes.contents]
        preferred = as_boxes or list(variants)
        entry = entries[key]
        entry.ean, entry.multiplier = preferred[0] if len(preferred) == 1 else packs
        entry.product = database.names.get(entry.ean, '')
        doubts = [text for text, applies in [('paczki na fakturze, pudełka w arkuszu', entry.multiplier < 1),
                                             ('inna ilość', entry.multiplier > 1),
                                             ('odległa data', days_after > DNI_PO_FAKTURZE[0])] if applies]
        entry.hint = ', '.join([PASUJE_DO_ZAKUPOW, *(f'UWAGA: {text}' for text in doubts)])


def suggest_again(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], purchases: List[Purchase],
                  database: ProductDatabase, boxes: Boxes) -> List[InvoiceLine]:
    """Liczy podpowiedzi od nowa. Wcześniejsza zostaje, gdy nie ma lepszej."""
    earlier = {key: (e.ean, e.product, e.multiplier, e.hint) for key, e in entries.items()
               if e.kind == SPRAWDZ and e.ean and e.hint.startswith(PASUJE_DO_ZAKUPOW)}
    guessed = [key for key, e in entries.items() if e.kind == SPRAWDZ and e.hint.startswith(PODOBNA_NAZWA)]
    for key in [*earlier, *guessed]:
        entries[key].ean, entries[key].product, entries[key].multiplier, entries[key].hint = '', '', Fraction(1), ''

    missing = take_recorded(lines, entries, purchases, database, boxes)
    for days_after in DNI_PO_FAKTURZE:
        suggest_products(missing, entries, purchases, database, boxes, days_after)
        missing = take_recorded(missing, entries, purchases, database, boxes)

    for key, values in earlier.items():
        if not entries[key].ean:
            entries[key].ean, entries[key].product, entries[key].multiplier, entries[key].hint = values
    return missing


def usual_price_fits(price: float, usual_price: Optional[float]) -> bool:
    return not usual_price or price <= 0 or 1 / MAKS_ROZNICA_CENY <= price / usual_price <= MAKS_ROZNICA_CENY


def piece_count_fits(entry: DictionaryEntry, boxes: Boxes) -> bool:
    """Czy liczba z nazwy, np. (36), pasuje do zawartości pudełka."""
    count = piece_count(entry.name)
    if count in (None, 1, entry.multiplier):
        return True
    if entry.ean not in boxes.contents:
        return is_box(entry.product)
    return count in (boxes.contents[entry.ean][1], boxes.to_packs(entry.ean, Fraction(1))[1])


def reason_to_ask(entry: DictionaryEntry, lines: List[InvoiceLine], from_sheet: bool, prices: Dict[str, float],
                  codes: Dict[str, str], boxes: Boxes) -> str:
    """Zwraca powód, dla którego produktu z pewną nazwą nie można potwierdzić bez pytania."""
    if not piece_count_fits(entry, boxes):
        return 'inna liczba sztuk w nazwie'
    if not from_sheet and any(KOD_EAN.fullmatch(l.gtin) and l.gtin.lstrip('0') not in codes for l in lines):
        return 'EAN-u z faktury nie ma w bazie'
    usual_price = prices.get(entry.ean)
    if not all(usual_price_fits(l.net_total / float(line_quantity(l, entry)), usual_price) for l in lines):
        return f'nietypowa cena, zwykle {format_pln(usual_price)}'
    return ''


def recognise_names(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], matcher: NameMatcher,
                    prices: Dict[str, float], database: ProductDatabase, boxes: Boxes
                    ) -> List[Tuple[DictionaryEntry, List[InvoiceLine]]]:
    """Potwierdza nazwy, które pasują tylko do jednego produktu, a przy podobnych wpisuje podpowiedź."""
    waiting: Dict[Key, List[InvoiceLine]] = {}
    for line in lines:
        if entries[line.key].kind == SPRAWDZ:
            waiting.setdefault(line.key, []).append(line)

    codes, confirmed = products_by_code(database), []
    for key, found in waiting.items():
        entry, match = entries[key], matcher.find(entries[key].name)
        if not match:
            continue
        from_sheet = bool(entry.ean)
        if from_sheet and not same_product(entry.ean, match.ean, boxes):
            warning = f'UWAGA: nazwa wygląda na {database.names[match.ean]}'
            if match.sure and warning not in entry.hint:
                entry.hint = f'{entry.hint}, {warning}'
            continue
        if not from_sheet:
            entry.ean, entry.product = match.ean, database.names[match.ean]
            entry.hint = PODOBNA_NAZWA
        if not match.sure:
            continue
        reason = reason_to_ask(entry, found, from_sheet, prices, codes, boxes)
        if not reason:
            entry.kind, entry.hint = TOWAR, ROZPOZNANE_PO_NAZWIE
            confirmed.append((entry, found))
        elif not from_sheet:
            entry.hint = f'{PODOBNA_NAZWA}, UWAGA: {reason}'
    return confirmed


def suggest_box_sellers(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry]):
    """Podpowiada sprzedawców, którzy wystawiają faktury na paczki, choć w arkuszu są pudełka."""
    counts: Dict[str, List[InvoiceLine]] = {}
    for line in lines:
        if line.recorded and is_box(line.recorded.product) and line.recorded.quantity < line.quantity:
            counts.setdefault(line.nip, []).append(line)
    for nip, found in counts.items():
        if len(found) >= MIN_POZYCJI_Z_PACZKAMI and (nip, CALY_SPRZEDAWCA) not in entries:
            entries[nip, CALY_SPRZEDAWCA] = DictionaryEntry(
                nip, found[0].seller, CALY_SPRZEDAWCA, SPRAWDZ,
                hint=f'PUDEŁKA? paczki zamiast pudełek w {len(found)} pozycjach. Zmień rodzaj na {PUDELKA}')


def usual_prices(purchases: List[Purchase]) -> Dict[str, float]:
    prices: Dict[str, List[float]] = {}
    for purchase in purchases:
        if purchase.net_price > 0:
            prices.setdefault(purchase.ean, []).append(purchase.net_price)
    return {ean: median(found) for ean, found in prices.items()}


def check_new_purchase(line: InvoiceLine, ean: str, net_price: float, usual_price: Optional[float],
                       database: ProductDatabase, boxes: Boxes) -> str:
    """Zwraca powód, dla którego produkt z faktury może być źle rozpoznany."""
    invoiced = products_by_code(database).get(line.gtin.lstrip('0'))
    if invoiced and not same_product(invoiced, ean, boxes):
        return f'EAN na fakturze to {database.names[invoiced]}'
    if is_box(line.name) and boxes.boxes_with_pack_code(ean, Fraction(1)):
        return 'nazwa na fakturze wygląda na pudełko'
    if not usual_price_fits(net_price, usual_price):
        return f'nietypowa cena, zwykle {format_pln(usual_price)}'
    return ''


def choose_form(line: InvoiceLine, entry: DictionaryEntry, boxes: Boxes, database: ProductDatabase,
                seller_kind: str) -> Tuple[str, Fraction, str]:
    """Wybiera paczki albo pudełka dla nowego zakupu. Zwraca EAN, ilość i uwagę, gdy trzeba to sprawdzić."""
    quantity = line_quantity(line, entry)
    if quantity.denominator != 1 and entry.multiplier < 1:
        ean, packs = boxes.to_packs(entry.ean, quantity)
        if packs.denominator == 1:
            return ean, packs, ''
        return entry.ean, quantity, 'ilość z faktury nie dzieli się na całe pudełka'

    options = [] if seller_kind == PACZKI else boxes.to_boxes(entry.ean, quantity)
    if seller_kind == PUDELKA and len(options) == 1:
        return *options[0], ''
    note = ' albo '.join(f'{count} × {database.names[box]}' for box, count in options)
    return entry.ean, quantity, f'może to pudełka: {note}' if note else ''


def join_displays(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], boxes: Boxes,
                  seller_kinds: Dict[str, str]) -> Tuple[List[Tuple[InvoiceLine, DictionaryEntry]], List[InvoiceLine]]:
    """Łączy komplet wariantów z jednej faktury, np. 10 różnych mini tinów po 2 sztuki to 2 zamknięte displaye.

    Dotyczy tylko sprzedawców z rodzajem 'pudełka'. Zwraca displaye i pozostałe pozycje.
    """
    groups: Dict[tuple, List[InvoiceLine]] = {}
    for line in lines:
        entry = entries[line.key]
        if seller_kinds.get(line.nip) == PUDELKA and entry.kind == TOWAR and entry.multiplier == 1:
            groups.setdefault((line.nip, line.invoice, entry.ean, line.quantity), []).append(line)

    displays, joined = [], []
    for (nip, _, ean, quantity), group in groups.items():
        found = [box for box, (content, count) in boxes.contents.items() if content == ean and count == len(group)]
        if len(found) != 1:
            continue
        first = group[0]
        display = replace(first, net_total=sum(line.net_total for line in group), gtin='')
        displays.append((display, DictionaryEntry(nip, first.seller, first.name, TOWAR, found[0])))
        joined += group
    return displays, [line for line in lines if line not in joined]


def find_similar(line: InvoiceLine, entry: DictionaryEntry, purchases: List[Purchase], boxes: Boxes) -> List[Purchase]:
    eans = {ean for ean, _ in boxes.forms(entry.ean, line_quantity(line, entry))}
    return [p for p in purchases if p.ean in eans and days_apart(line, p) <= DNI_PO_FAKTURZE[-1]]


def format_pln(value: float) -> str:
    return f"{value:,.2f} zł".replace(',', '\xa0').replace('.', ',')


def to_purchase_row(line: InvoiceLine, ean: str, product: str, quantity: Fraction) -> list:
    net_price = line.net_total / float(quantity)
    gross_price = format_pln(net_price * (1 + line.vat_rate / 100)) if line.vat_rate else ''
    return [f'{line.day:%d-%m-%Y}', product, ean, gross_price, format_pln(net_price),
            f'{float(quantity):g}', format_pln(line.net_total)]


def import_invoices(lines: List[InvoiceLine], entries: Dict[Key, DictionaryEntry], purchases: List[Purchase],
                    database: ProductDatabase, recorded_costs: Optional[List[Cost]] = None,
                    boxes: Optional[Boxes] = None, matcher: Optional[NameMatcher] = None,
                    earlier_prices: Optional[Dict[str, float]] = None) -> ImportResult:
    """Uzupełnia słownik i dzieli pozycje na nowe zakupy i koszty oraz te podobne do już wpisanych."""
    recorded_costs = [] if recorded_costs is None else recorded_costs
    boxes = boxes or Boxes()
    prices = {**(earlier_prices or {}), **usual_prices(purchases)}
    separate_shared_names(lines, entries, database, boxes)
    lines, cost_lines = apply_whole_sellers(lines, entries)
    generic, mixed = separate_invoices(lines, entries, database, matcher)
    lines = split_mixed(lines, entries, database)
    add_new_names(lines, entries, database)
    lines = sorted(spread_shipping(lines, entries), key=lambda line: line.day)
    cost_lines += [line for line in lines if entries[line.key].kind == KOSZT]
    lines = [line for line in lines if entries[line.key].kind != KOSZT]

    missing = suggest_again(lines, entries, purchases, database, boxes)
    confirmed = []
    if matcher:
        named = [line for line in lines if line not in generic and line not in mixed]
        confirmed = recognise_names(named, entries, matcher, prices, database, boxes)
        missing = take_recorded(missing, entries, purchases, database, boxes)
    missing = take_recorded_groups(missing, entries, purchases, boxes)
    # Ceny bez wysyłki dopiero na końcu, żeby pojedyncza faktura nie zabrała wiersza całej grupie.
    missing = take_recorded_groups(missing, entries, purchases, boxes, without_shipping=True)
    missing = take_recorded(missing, entries, purchases, database, boxes, without_shipping=True)

    questions = [line for line in generic if entries[line.key].kind == SPRAWDZ]
    for line in questions:
        entries[line.key].hint = entries[line.key].hint or NAZWA_OGOLNA
    mixed = [line for line in mixed if entries[line.key].kind == SPRAWDZ]
    for line in mixed:
        entries[line.key].hint = entries[line.key].hint or TOWAR_MIESZANY

    seller_kinds = {nip: entry.kind for (nip, name), entry in entries.items() if name == CALY_SPRZEDAWCA}
    new, similar = [], []
    displays, single = join_displays(missing, entries, boxes, seller_kinds)
    for line, entry in displays + [(line, entries[line.key]) for line in single]:
        if entry.kind != TOWAR:
            continue
        ean, quantity, note = choose_form(line, entry, boxes, database, seller_kinds.get(line.nip, ''))
        note = note or check_new_purchase(line, ean, line.net_total / float(quantity), prices.get(ean), database, boxes)
        row = to_purchase_row(line, ean, database.names[ean], quantity)
        in_sheet = find_similar(line, entry, purchases, boxes)
        if in_sheet or note:
            correction = f', korekta {line.corrected_by}' if line.corrected_by else ''
            similar.append([*row, f'{line.seller}, {line.invoice}{correction}', '; '.join(map(str, in_sheet)), note])
        else:
            new.append(row)
    suggest_box_sellers(lines, entries)

    missing_costs = take_recorded_costs(to_costs(cost_lines, entries), recorded_costs)
    missing_costs = sorted(take_combined_costs(missing_costs, recorded_costs), key=lambda c: c.day)
    suggest_cost_sellers(missing, entries, recorded_costs)
    new_costs, similar_costs = [], []
    for cost in missing_costs:
        in_sheet = [r for r in recorded_costs if same_cost_seller(cost, r) and cost_recorded_near(cost, r)]
        if in_sheet:
            similar_costs.append((cost, in_sheet))
        else:
            new_costs.append(cost)

    return ImportResult(pd.DataFrame(new, columns=KOLUMNY_ZAKUPOW),
                        pd.DataFrame(similar, columns=[*KOLUMNY_ZAKUPOW, 'Faktura', 'Podobne w zakupy.csv', 'Uwagi']),
                        new_costs, similar_costs, questions, mixed, confirmed)


def main(year: str):
    project_root = Path(__file__).parent.parent
    ksef_folder = project_root / year / 'ksef'
    dictionary_path = project_root / 'baza' / 'slownik_ksef.csv'
    output_path = ksef_folder / 'do_dopisania.csv'
    similar_path = ksef_folder / 'do_porownania.csv'
    costs_path = ksef_folder / 'koszty_do_dopisania.csv'

    files = sorted((ksef_folder / 'faktury').glob('*.xml'))
    if not files:
        raise FileNotFoundError(f"Brak faktur XML w {ksef_folder / 'faktury'}")

    database = load_product_database(project_root / 'baza' / 'baza_produktow.csv')
    boxes = Boxes.from_recipes(load_recipes(project_root / 'baza' / 'receptury.csv', database), database)
    entries = load_dictionary(dictionary_path, database)
    purchases_path = project_root / year / 'zakupy.csv'
    purchases = load_purchases(purchases_path, database) if purchases_path.exists() else []
    recorded = len(purchases)
    earlier_path = project_root / str(int(year) - 1) / 'zakupy.csv'
    earlier_prices = usual_prices(load_purchases(earlier_path, database)) if earlier_path.exists() else {}
    matcher = NameMatcher(database.names, load_set_codes(project_root / 'baza' / 'kody_zestawow.csv'))

    all_lines, returned, to_check = read_invoices(files, entries)
    lines = [line for line in all_lines if str(line.day.year) == year]
    to_check += [f"{line} (data zakupu spoza {year})" for line in all_lines if str(line.day.year) != year]

    recorded_costs = load_costs(project_root / year / 'koszty.csv')
    categories = {cost.category for cost in recorded_costs}
    costs_before = len(recorded_costs)

    result = import_invoices(lines, entries, purchases, database, recorded_costs, boxes, matcher, earlier_prices)
    new_rows, similar_rows = result.new_purchases, result.similar_purchases
    new_rows.to_csv(output_path, index=False)
    similar_rows.to_csv(similar_path, index=False)
    pd.DataFrame([[f'{c.day:%d-%m-%Y}', c.category, c.description, format_pln(c.net_total)] for c in result.new_costs],
                 columns=KOLUMNY_KOSZTOW).to_csv(costs_path, index=False)
    save_dictionary(dictionary_path, entries)

    unconfirmed = [e for e in entries.values() if e.kind == SPRAWDZ]
    with_hint = sum(1 for e in unconfirmed if e.hint)
    print(f"Faktury: {len(files)}, pozycje: {len(lines)}")
    print(f"Zakupy znalezione na fakturach: {recorded - len(purchases)} z {recorded}")
    print(f"Nowe zakupy: {len(new_rows)} → {output_path.relative_to(project_root)}")
    print(f"Podobne do już wpisanych: {len(similar_rows)} → {similar_path.relative_to(project_root)}")
    print(f"Koszty znalezione na fakturach: {costs_before - len(recorded_costs)} z {costs_before}")
    print(f"Nowe koszty: {len(result.new_costs)} → {costs_path.relative_to(project_root)}")
    print(f"Nazwy do sprawdzenia: {len(unconfirmed)} (w tym {with_hint} z podpowiedzią) "
          f"→ {dictionary_path.relative_to(project_root)}")
    if result.confirmed:
        print(f"  ✓ Rozpoznane po nazwie: {len(result.confirmed)}. Jeśli produkt jest zły, popraw go w słowniku:")
        for entry, found in sorted(result.confirmed, key=lambda item: (item[0].product, item[0].seller)):
            line, more = found[0], f' i {len(found) - 1} kolejnych' if len(found) > 1 else ''
            name = ' '.join(entry.name.split())
            print(f"      - {entry.product} ← {entry.seller}: {name}, "
                  f"{line.quantity:g} × {format_pln(line.net_total / line.quantity)}{more}")
    print_items('Jaki to produkt? Faktura ma tylko ogólną nazwę. Odpowiedz w słowniku, w wierszu z numerem faktury', [
        f"{line.day:%d-%m-%Y} {line.seller}: {line.name}, {line.quantity:g} × {format_pln(line.net_total / line.quantity)}"
        + (f" → może {entries[line.key].product}" if entries[line.key].product else '') for line in result.questions])
    print_items(f"Mieszany towar. Ustaw w słowniku rodzaj '{PODZIAL}' i wpisz w Produkt ilości, np. 2 × Produkt A | 4 × Produkt B",
                [f"{line.day:%d-%m-%Y} {line.seller}: {line.name}, {line.quantity:g} × "
                 f"{format_pln(line.net_total / line.quantity)}" for line in result.mixed])
    waiting_sellers = sorted(f'{e.seller} → {e.product}' for e in unconfirmed if e.name == CALY_SPRZEDAWCA and e.product)
    print_items(f"Sprzedawcy, którzy wyglądają na koszty. Zmień '{SPRAWDZ}' na '{KOSZT}' na górze słownika i uruchom ponownie",
                waiting_sellers)
    print_items(f"Sprzedawcy, którzy wystawiają faktury na paczki zamiast pudełek. Zmień '{SPRAWDZ}' na '{PUDELKA}'",
                sorted(e.seller for e in unconfirmed if e.name == CALY_SPRZEDAWCA and not e.product))
    print_items('Podobne koszty są już w koszty.csv, dopisz tylko brakujące',
                [f"{cost} → {'; '.join(map(str, in_sheet))}" for cost, in_sheet in result.similar_costs])
    new_categories = {e.product for e in entries.values() if e.kind == KOSZT} - categories
    print_items('Kategorie kosztów, których nie ma jeszcze w koszty.csv (literówka?)', sorted(new_categories))
    print_items('Zwrócone według korekty, a nadal w zakupy.csv', returned_in_sheet(returned, entries, purchases, boxes))
    print_items('Do ręcznego sprawdzenia', to_check)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('Użycie: uv run python src/ksef_import.py <rok>')
    try:
        main(sys.argv[1])
    except (FileNotFoundError, ValueError) as error:
        sys.exit(f"❌ {error}")
