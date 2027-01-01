"""Rozpoznaje produkt po nazwie z faktury, bez nazw gier i dopisków sklepów."""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Dict, FrozenSet, List, Optional, Set

import pandas as pd

MIN_PODOBIENSTWO_SLOW = 0.82
MIN_PODOBIENSTWO_NAZW = 0.6
MIN_PRZEWAGA = 0.08

# Kolejność ma znaczenie: dłuższe określenia muszą być przed krótszymi, które się w nich zawierają.
OPAKOWANIA = [(name, re.compile(pattern)) for name, pattern in [
    ('UPC', r'\bultra[ -]premium( collection)?|\bupc\b'),
    ('SPC', r'\bsuper premium( coll\w*)?'),
    ('HALFBOX', r'\bhalf booster (box|display)( \d+ booster\w*)?'),
    ('ETB', r'\belite trainer box( etb)?|\betb\b'),
    ('SLEEVED', r'\bsleeved booster( pack)?'),
    ('COLLECTOR', r'\bcollector\w*( booster)?s?( box| display)?( \d+ packs)?'),
    ('PLAYBOX', r'\bplay booster (box|display)'),
    ('PLAY', r'\bplay booster'),
    ('JUMPSTART', r'\bjumpstart booster (box|display)'),
    ('BUNDLE', r'\bbooster bundle'),
    ('CASE', r'\bbooster ?box case|\bbooster case|\bcase\b'),
    ('ENHANCEDBOX', r'\benhanced booster (box|display)'),
    ('BOX', r'\bbooster ?(display|box)( display)?( box)?|\bb\. box|\bbox booster'),
    ('CHECKLANE', r'\bcheck\w+ blister'),
    ('3PACK', r'\b3 ?-?pa?c?k? ?bli\w+( bundle)?'),
    ('2PACK', r'\b2 ?-?pack( blister)?'),
    ('MINITINBOX', r'\bmini ?tin display'),
    ('MINITIN', r'\bmini ?tin( mix)?'),
    ('TIN', r'\btin\b|\bpuszka\b'),
    ('TECHSTICKER', r'\btech sticker( collection)?'),
    ('TROVE', r'\btrove( pack)?'),
    ('STARTER', r'\bcollection starter'),
    ('POSTER', r'\bposter collection'),
    ('BINDER', r'\bbinder collection'),
    ('COMMANDER', r'\bcommander deck'),
    ('BOOSTER', r'\bbooster\w*( pack)?|\bboooster\b'),
]]
GRY_I_SKLEPY = re.compile(
    r'magic:? the gathering|\bmtg\b|\bdisney\b|\blorcana\b|\bone piece( card game| tcg| cg)?|\bcyberpunk( tcg)?|\briftbound\b'
    r'|\bleague of legends\b|\bpokemon company international\b|\bpokemon\b|\bpok\b|\btcg\b|\bptcg\b|\bdbscg\b|\bpanini\b'
    r'|\bkayou\b|\brebel\b|\bgra karciana\b|\bkarty do gry\b|\bkarty\b|\bzestaw( gier)?\b|\brozmiar uniwersalny\b'
    r'|\bone size( bandai| brak)?\b')
SLOWA_BEZ_ZNACZENIA = set('''
    the of and a an on in to with en eng na kart dodatek opakowanie preorder pre order przedsprzedaz eurozaw
    pack packs card cards collection premium box deck illumineers
'''.split())
# Nazwy serii i dopiski, które sklepy dodają albo pomijają. Same nie mówią, który to produkt.
SLOWA_SERII = frozenset('mega evolution scarlet violet ex 2026 q1 q2'.split())
ROK = re.compile(r'20[23]\d')
LICZBA_SZTUK = re.compile(r'\((\d+)(?: ?(?:b|szt|packs?|booster\w*))?\W*\)|\b(\d+) ?(?:szt|booster[oó]w)\b')


def plain_text(name: str) -> str:
    text = name.lower().replace('ł', 'l').replace('&amp;', '&').replace('–', '-')
    return unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().replace("'", '')


def piece_count(name: str) -> Optional[int]:
    """Liczba sztuk podana w nazwie, np. 36 z 'Booster Display (36)'."""
    counts = [int(a or b) for a, b in LICZBA_SZTUK.findall(plain_text(name)) if not ROK.fullmatch(a or b)]
    return max(counts, default=None)


def load_set_codes(path: Path) -> Dict[str, str]:
    if not path.exists():
        return {}
    rows = pd.read_csv(path, dtype=str).fillna('').to_dict('records')
    return {row['Kod'].strip().lower(): plain_text(row['Zestaw'].strip()) for row in rows if row['Kod'].strip()}


@dataclass(frozen=True)
class NameParts:
    packaging: FrozenSet[str]
    words: FrozenSet[str]


@dataclass(frozen=True)
class NameMatch:
    ean: str
    sure: bool


@lru_cache(maxsize=None)
def similar_words(word: str, other: str) -> bool:
    if word == other:
        return True
    return (min(len(word), len(other)) > 4 and not word.isdigit()
            and SequenceMatcher(None, word, other).ratio() >= MIN_PODOBIENSTWO_SLOW)


def without_known(words: FrozenSet[str], known: FrozenSet[str]) -> Set[str]:
    return {word for word in words if not any(similar_words(word, other) for other in known)}


class NameMatcher:
    def __init__(self, products: Dict[str, str], set_codes: Optional[Dict[str, str]] = None):
        self.set_codes = set_codes or {}
        self.products = {ean: self.split(name) for ean, name in products.items()}
        self.word_counts = Counter(word for parts in self.products.values() for word in parts.words)

    def expand_set_codes(self, text: str) -> str:
        def pokemon_set(match):
            code = f'{match[1]}{int(match[2]):02d}' + (f'.{match[3]}' if match[3] else '')
            return f' {self.set_codes.get(code, match[0])} '

        text = re.sub(r'\b(me|sv) ?(\d{1,2})(?:[.,](\d))?\b', pokemon_set, text)
        if 'lorcana' in text:
            text = re.sub(r'\b(?:set|ch|s)(\d{1,2})\b',
                          lambda match: f" {self.set_codes.get(f'lorcana {int(match[1])}', match[0])} ", text)
        return text

    def split(self, name: str) -> NameParts:
        text = self.expand_set_codes(plain_text(name))
        text = re.sub(r'\b(op|eb|st|ib|fb|dp|sb)-? ?(\d+)\b', r'\1\2', text)
        text = re.sub(r'\b\d{8,}\b|\b\d+-\d{5}-\d+\b|\bvol\.? ?|\bseries\b|#', ' ', text)
        text = re.sub(r'\s*[-:,|"]+\s+|\s+[-:]+\s*', ' ', text)
        text = re.sub(r'\s+', ' ', text)
        text = text.replace('pokemon day', 'pokeday').replace('poke ball', 'pokeball')
        text = GRY_I_SKLEPY.sub(' ', text)
        text = re.sub(r'\b\d+ ?(szt|kart)\b|\(\d+( ?booster\w*|b)?\)', ' ', text)
        text = re.sub(r'\s+', ' ', text)

        packaging = set()
        for kind, pattern in OPAKOWANIA:
            text, found = pattern.subn(' ', text)
            if found:
                packaging.add(kind)
        if len(packaging) > 1:
            packaging.discard('BOOSTER')

        shop_code = re.compile(r'\d{4,}')
        words = {word for word in re.findall(r'[a-z0-9]+', text)
                 if word not in SLOWA_BEZ_ZNACZENIA and (ROK.fullmatch(word) or not shop_code.fullmatch(word))}
        return NameParts(frozenset(packaging), frozenset(words))

    def is_mixed(self, name: str) -> bool:
        """Czy jedna pozycja obejmuje kilka produktów, np. 'Tin - Sylveon ex/Greninja ex' albo 'Spring Tin MIX'."""
        invoice = self.split(name)
        included = {product.words - SLOWA_SERII for product in self.products.values()
                    if product.packaging == invoice.packaging and product.words <= invoice.words} - {frozenset()}
        separate = [words for words in included if not any(words < other for other in included)]
        if not invoice.packaging and separate and not frozenset.intersection(*separate):
            return False
        return len(separate) > 1 or ('mix' in invoice.words and not any('mix' in words for words in separate))

    def weight(self, words) -> float:
        return sum((1 + self.word_counts[word]) ** -0.3 for word in words)

    def find(self, name: str) -> Optional[NameMatch]:
        """Pewny jest tylko jedyny produkt, w którym zgadza się opakowanie i każde ważne słowo."""
        invoice = self.split(name)
        fitting, scores = [], []
        for ean, product in self.products.items():
            if product.packaging != invoice.packaging or not product.words:
                continue
            missing = without_known(product.words, invoice.words)
            extra = without_known(invoice.words, product.words) - SLOWA_SERII
            if not extra and missing <= SLOWA_SERII and missing != product.words:
                fitting.append((ean, missing))
            matched = self.weight(product.words - missing)
            series = missing & SLOWA_SERII
            total = matched + self.weight(missing - series) + 0.3 * self.weight(series) + 0.5 * self.weight(extra)
            scores.append((matched / total, ean))

        if len(fitting) == 1:
            [(ean, missing)] = fitting
            if not missing and (invoice.packaging or len(self.products[ean].words) >= 3):
                return NameMatch(ean, sure=True)
        return self.likely(scores)

    @staticmethod
    def likely(scores: List[tuple]) -> Optional[NameMatch]:
        ranked = sorted(scores, reverse=True)[:2]
        if not ranked or ranked[0][0] < MIN_PODOBIENSTWO_NAZW:
            return None
        if len(ranked) == 2 and ranked[0][0] - ranked[1][0] < MIN_PRZEWAGA:
            return None
        return NameMatch(ranked[0][1], sure=False)
