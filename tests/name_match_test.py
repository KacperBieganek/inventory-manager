"""Testy jednostkowe dla name_match.py."""
import pytest

from name_match import NameMatcher, load_set_codes, piece_count

PRODUCTS = {
    'DR-B': 'Delta Reign Booster', 'DR-BB': 'Delta Reign Booster Box', 'DR-HB': 'Delta Reign Half Booster Box',
    'DR-ETB': 'Delta Reign Elite Trainer Box', 'DR-3P': 'Delta Reign 3 Pack Blister',
    'ME-B': 'Mega Evolution Booster', 'SV-B': 'Scarlet & Violet Booster', 'PO-BB': 'Perfect Order Booster Box',
    'PF-B': 'Phantasmal Flames Booster', 'FP2': 'First Partner Illustration Collection Series 2',
    'FP3': 'First Partner Illustration Collection Series 3', 'BALL24': 'Poke Ball Tin 2024 - Reprint',
    'BALL25': 'Poke Ball Tin 2025', 'CH-X': 'Charizard X Spring Tin', 'CH-Y': 'Charizard Y Spring Tin',
    'ARCH': "Archazia's Island Illumineer's Trove", 'EMBOAR': 'Ascended Heroes Emboar Ex Box',
    'DAY': '30th Celebration Ultra Premium Collection Day', 'NIGHT': '30th Celebration Ultra Premium Collection Night',
}


@pytest.fixture
def matcher():
    return NameMatcher(PRODUCTS, {'me06': 'delta reign', 'me01': 'mega evolution', 'me02.5': 'ascended heroes',
                                  'lorcana 7': 'archazias island'})


@pytest.mark.parametrize('name, ean', [
    ('Pokémon TCG: Mega Evolution - Delta Reign - Booster Display (36)', 'DR-BB'),
    ('Pokémon TCG: Mega Evolution - Delta Reign - Booster Box 3311 - one size Pokémon', 'DR-BB'),
    ('Pokémon TCG: Mega Evolution - Delta Reign - Half Booster Box (18)', 'DR-HB'),
    ('Pokemon TCG ME06 Delta Reign ETB', 'DR-ETB'),
    ('10-10410-108 - Pokemon TCG: First Partner Illustration Collection - Series 3', 'FP3'),
    ('POKEMON TCG: ME06 BOOSTER', 'DR-B'),
    ('POKEMON: Mega Evolution - Delta Reign - 3PK bliste', 'DR-3P'),
    ('GRA KARCIANA POKEMON TCG: ME 01 BOOSTER', 'ME-B'),
    ('Booster Pokemon Mega Evolution', 'ME-B'),
    ('Booster Pokemon Phanstmal Flames', 'PF-B'),
    ('Pokémon TCG: First Partner - Illustration Collection - Series 3 - Przedsprzedaż', 'FP3'),
    ("Disney Lorcana TCG S07 Archazia's Island Illumineer's Trove", 'ARCH'),
    ('Pokemon TCG: ME02,5 Mega Emboar Ex Box\n2044 - one size', 'EMBOAR'),
    ('Pokémon TCG: 30th Celebration - Ultra-Premium Collection - Night', 'NIGHT'),
])
def test_find_recognises_shop_names(matcher, name, ean):
    match = matcher.find(name)
    assert (match.ean, match.sure) == (ean, True)


@pytest.mark.parametrize('name', [
    'Pokemon TCG: Poke Ball Tin',
    'Pokémon TCG: Poké Ball Tin (2025)',
    'Pokemon TCG: Spring Tin - Mega Charizard MIX',
    'Pokémon TCG: First Partner - Illustration Collection',
    'Pokémon TCG: Mega Evolution - Pitch Black - Booster',
    'Pokémon TCG: Mega Evolution - Delta Reign',
    'Kurier InPost',
    'Item',
])
def test_find_is_not_sure_when_the_product_is_unclear(matcher, name):
    match = matcher.find(name)
    assert match is None or not match.sure


def test_find_suggests_product_with_an_extra_word(matcher):
    match = matcher.find('Pokémon TCG: Delta Reign - 3-Pack Blister (Seel)')
    assert (match.ean, match.sure) == ('DR-3P', False)


def test_find_does_not_choose_between_two_variants(matcher):
    assert matcher.find('Pokemon TCG: Spring Tin - Mega Charizard MIX') is None


@pytest.mark.parametrize('name, count', [
    ('Booster Display (36)', 36), ('Booster Box (36b)', 36), ('Booster Display (24 Packs)', 24),
    ('Half Booster box - 18 boosterów', 18), ('(48szt) b. box', 48), ('Booster 10 kart', None),
    ('Poké Ball Tin (2025)', None), ('3-Pack Blister', None),
])
def test_piece_count(name, count):
    assert piece_count(name) == count


def test_load_set_codes(tmp_path):
    path = tmp_path / 'kody.csv'
    path.write_text("Kod,Zestaw\nME06,Delta Reign\nLorcana 7,Archazia's Island\n,\n")
    assert load_set_codes(path) == {'me06': 'delta reign', 'lorcana 7': 'archazias island'}
    assert load_set_codes(tmp_path / 'brak.csv') == {}


@pytest.mark.parametrize('name, mixed', [
    ('Pokemon TCG: Spring Tin - Mega Charizard MIX', True),
    ('Pokémon TCG: 30th Celebration - Ultra-Premium Collection - Day / Night', True),
    ('Pokémon TCG: 30th Celebration - Ultra-Premium Collection - Day', False),
    ('Pokémon TCG: Mega Evolution - Delta Reign - Booster', False),
    ('Pokémon TCG: Delta Reign Tin Mix', False),
    ('Pokémon TCG: 30th Celebration - Elite Trainer Box', False),
    ('One Piece Card Game: Starter Deck Baroque Works ST-38', False),
    ('Pokémon TCG: Mega Evolution - Ascended Heroes - Mini Tin - set of 5', False),
    ('Kurier InPost', False),
])
def test_is_mixed(name, mixed):
    assert NameMatcher({
        **PRODUCTS, 'DR-MIX': 'Delta Reign Tin Mix', 'CEL': 'Celebrations - Elite Trainer Box',
        '30-ETB': '30th Celebration Elite Trainer Box', 'ST38': 'ST38 Starter Deck',
        'BW': 'Baroque Works Premium Card Collection', 'AH-MT': 'Ascended Heroes Mini Tin Mix',
        'MH-MT': 'Mega Heroes Mini Tin Mix'}).is_mixed(name) == mixed
