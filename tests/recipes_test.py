"""Testy jednostkowe dla recipes.py i kolejności transformacji."""
import pandas as pd
import pytest

from data_loader import load_data
from fifo_engine import InventoryFIFO
from processors import process_transformations
from product_db import ProductDatabase, apply_product_database
from recipes import check_against_recipes, expand_openings, load_recipes

RECIPES = {'BOX': {'BST': 36.0}, 'DISPLAY': {'TIN': 10.0}, 'TIN': {'BST': 2.0}}


@pytest.fixture
def database():
    db = ProductDatabase()
    for ean, name in [('BOX', 'Booster Box'), ('BST', 'Booster'), ('DISPLAY', 'Display'), ('TIN', 'Mini Tin')]:
        db.add(ean, name)
    return db


def make_data(openings=(), used=(), created=(), exceptions=()):
    return {
        'wyjatki': pd.DataFrame(exceptions, columns=['ID Operacji', 'Powód'], dtype=object),
        'transformacje': pd.DataFrame(openings, columns=['Data', 'Nazwa', 'EAN', 'Liczba Sztuk']),
        'produkty_zuzyte': pd.DataFrame(
            used, columns=['ID Operacji', 'Data Transformacji', 'Nazwa', 'EAN', 'Liczba Sztuk']),
        'produkty_powstale': pd.DataFrame(
            created, columns=['ID Operacji (Produkty zużyte)', 'Nazwa', 'EAN', 'Liczba Sztuk']),
    }


def write_recipes(tmp_path, rows):
    path = tmp_path / 'receptury.csv'
    path.write_text('EAN produktu,Produkt,EAN zawartości,Zawartość,Ilość\n' + rows, encoding='utf-8')
    return path


def test_load_recipes_fills_ean_by_name(tmp_path, database):
    path = write_recipes(tmp_path, ',Booster Box,,Booster,36\n,,,,\n')
    assert load_recipes(path, database) == {'BOX': {'BST': 36.0}}


@pytest.mark.parametrize('rows', [
    ',Nieznany,,Booster,36\n',
    ',Booster Box,,Booster,0\n',
    ',Booster Box,,Booster,\n',
    ',Booster Box,,Booster,36\n,Booster Box,,Booster,36\n',
])
def test_load_recipes_rejects_invalid_rows(tmp_path, database, rows):
    with pytest.raises(ValueError):
        load_recipes(write_recipes(tmp_path, rows), database)


def test_opening_becomes_transformation(database):
    data = make_data(openings=[('2026-01-02', 'Booster Box', 'BOX', 2)])
    opened, problems = expand_openings(data, RECIPES, database)
    assert (opened, problems) == (1, [])
    assert data['produkty_zuzyte'][['EAN', 'Liczba Sztuk']].values.tolist() == [['BOX', 2]]
    assert data['produkty_powstale'][['EAN', 'Liczba Sztuk']].values.tolist() == [['BST', 72.0]]


def test_openings_are_added_to_manual_transformations(database):
    data = make_data([('2026-01-02', 'Booster Box', 'BOX', 1)],
                     [('1', '2026-01-01', 'Mini Tin', 'TIN', 1)], [('1', 'Booster', 'BST', 2)])
    expand_openings(data, RECIPES, database)
    assert data['produkty_zuzyte']['ID Operacji'].nunique() == 2
    assert data['produkty_powstale']['Liczba Sztuk'].sum() == 38


@pytest.mark.parametrize('opening, reason', [
    (('2026-01-02', 'Booster', 'BST', 1), 'brak receptury'),
    (('1900-01-01', 'Booster Box', 'BOX', 1), 'niepoprawna data'),
    (('2026-01-02', 'Booster Box', 'BOX', float('nan')), 'niepoprawna liczba sztuk'),
])
def test_invalid_opening_is_skipped_and_reported(database, opening, reason):
    data = make_data(openings=[opening])
    opened, problems = expand_openings(data, RECIPES, database)
    assert opened == 0 and reason in problems[0]
    assert data['produkty_zuzyte'].empty


def test_mismatch_with_recipe_is_reported(database):
    data = make_data(used=[('129', '2026-01-01', 'Booster Box', 'BOX', 1)], created=[('129', 'Booster', 'BST', 26)])
    assert check_against_recipes(data, RECIPES, database) == (
        ['ID 129, 1x Booster Box — Booster: jest 26, powinno być 36'], [])


def test_accepted_exception_hides_only_its_own_mismatch(database):
    data = make_data(
        used=[('22', '2026-01-01', 'Booster Box', 'BOX', 1), ('129', '2026-01-01', 'Booster Box', 'BOX', 1)],
        created=[('22', 'Booster', 'BST', 37), ('129', 'Booster', 'BST', 26)],
        exceptions=[('22', 'Błąd producenta'), (None, None)])
    problems, accepted = check_against_recipes(data, RECIPES, database)
    assert accepted == ['22']
    assert len(problems) == 1 and problems[0].startswith('ID 129,')


def test_matching_contents_and_swaps_are_not_reported(database):
    data = make_data(
        used=[('1', '2026-01-01', 'Booster Box', 'BOX', 2), ('2', '2026-01-01', 'Booster Box', 'BOX', 1)],
        created=[('1', 'Booster', 'BST', 72), ('2', 'Display', 'DISPLAY', 1)])
    assert check_against_recipes(data, RECIPES, database) == ([], [])


def test_one_line_opening_from_file(tmp_path, database):
    (tmp_path / 'zakupy.csv').write_text('Data zakupu,Nazwa,EAN,Cena netto,Ilość\n', encoding='utf-8')
    (tmp_path / 'sprzedaze.csv').write_text('Data,Nazwa,EAN,Liczba sztuk\n', encoding='utf-8')
    (tmp_path / 'transformacje.csv').write_text(
        'Data,Nazwa,EAN,Liczba Sztuk\n05-01-2027,Booster Box,,3\n,,❌ BRAK W BAZIE,\n', encoding='utf-8')
    data = load_data(tmp_path)
    apply_product_database(data, database)
    assert expand_openings(data, RECIPES, database) == (1, [])
    assert data['produkty_powstale']['Liczba Sztuk'].tolist() == [108.0]


def test_transformations_run_by_date_not_by_id():
    """Display z 1 stycznia musi zostać otwarty przed mini tinami z 2 stycznia, mimo wyższego ID."""
    data = make_data(
        used=[('10', '2026-01-02', 'Mini Tin', 'TIN', 10), ('9', '2026-01-01', 'Display', 'DISPLAY', 1)],
        created=[('10', 'Booster', 'BST', 20), ('9', 'Mini Tin', 'TIN', 10)])
    inv = InventoryFIFO()
    inv.add_purchase('DISPLAY', 'Display', '2025-12-01', 1, 200.0)
    process_transformations(inv, data['produkty_zuzyte'], data['produkty_powstale'])
    assert inv.inventory['TIN'] == []
    assert inv.inventory['BST'] == [('2026-01-02', 20, 10.0)]
