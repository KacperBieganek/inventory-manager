"""Testy jednostkowe dla product_db.py."""
import pandas as pd
import pytest

from product_db import ProductDatabase, apply_product_database, load_product_database, normalize_name

WITHOUT_EAN = 'Produkty bez EAN — dopisz je do bazy'
NEW_PRODUCTS = 'EAN-y spoza bazy — dopisz je do bazy'
CONFLICTS = 'EAN niezgodny z nazwą — sprawdź wpis'


@pytest.fixture
def database():
    db = ProductDatabase()
    db.add('111', '151 Booster')
    db.add('222', 'Origins Booster', ['Riftbound Origins Booster'])
    return db


def sales(*rows):
    return {'sprzedaze': pd.DataFrame(rows, columns=['Nazwa', 'EAN'])}


def test_normalize_name_ignores_dashes_case_and_spaces():
    assert normalize_name('151 -  Booster ') == normalize_name('151 booster')


def test_normalize_name_keeps_dashes_inside_words():
    assert normalize_name('3-Pack Blister') != normalize_name('3 Pack Blister')


@pytest.mark.parametrize('ean', [None, '', '❌ BRAK W BAZIE'])
def test_missing_ean_is_filled_by_name(database, ean):
    data = sales(('151 - Booster', ean))
    problems = apply_product_database(data, database)
    assert data['sprzedaze']['EAN'].tolist() == ['111']
    assert not any(problems.values())


def test_missing_ean_is_filled_by_other_name(database):
    data = sales(('Riftbound Origins Booster ', '❌ BRAK W BAZIE'))
    apply_product_database(data, database)
    assert data['sprzedaze']['EAN'].tolist() == ['222']


def test_unknown_products_do_not_share_an_ean(database):
    data = sales(('BLK 067', '❌ BRAK W BAZIE'), ('FIFA Puszka', '❌ BRAK W BAZIE'))
    problems = apply_product_database(data, database)
    assert data['sprzedaze']['EAN'].isna().all()
    assert problems[WITHOUT_EAN] == ['BLK 067 (sprzedaze)', 'FIFA Puszka (sprzedaze)']


def test_new_ean_is_reported_and_kept(database):
    data = sales(('Nowy Booster', '333'))
    problems = apply_product_database(data, database)
    assert data['sprzedaze']['EAN'].tolist() == ['333']
    assert problems[NEW_PRODUCTS] == ['333,Nowy Booster (sprzedaze)']


def test_ean_of_another_product_is_reported_and_kept(database):
    data = sales(('151 Booster', '222'))
    problems = apply_product_database(data, database)
    assert data['sprzedaze']['EAN'].tolist() == ['222']
    assert problems[CONFLICTS] == ['151 Booster: jest 222, w bazie 111 (sprzedaze)']


def test_shared_ean_is_resolved_to_variant_by_name(database):
    database.add('820-A', 'Tin Iron Treads')
    database.add('820-B', 'Tin Great Tusk')
    data = sales(('Tin Iron Treads', '820'), ('Tin Great Tusk', '820'), ('Tin Great Tusk', '820-B'))
    problems = apply_product_database(data, database)
    assert data['sprzedaze']['EAN'].tolist() == ['820-A', '820-B', '820-B']
    assert not any(problems.values())


def test_shared_ean_with_unknown_name_is_reported(database):
    database.add('820-A', 'Tin Iron Treads')
    problems = apply_product_database(sales(('Tin Pikachu', '820')), database)
    assert problems[NEW_PRODUCTS] == ['820,Tin Pikachu (sprzedaze)']


def test_empty_spreadsheet_rows_are_not_reported(database):
    problems = apply_product_database(sales((None, '❌ BRAK W BAZIE')), database)
    assert not any(problems.values())


def test_file_without_ean_column_gets_one(database):
    data = {'marketing': pd.DataFrame({'Nazwa': ['151 Booster'], 'Ilosc': [1]})}
    apply_product_database(data, database)
    assert data['marketing']['EAN'].tolist() == ['111']


def test_load_reads_other_names(tmp_path):
    path = tmp_path / 'baza.csv'
    path.write_text('EAN,Nazwa,Inne nazwy\n001,A,B|C\n002,D,\n', encoding='utf-8')
    database = load_product_database(path)
    assert [database.find_ean(n) for n in ('A', 'B', 'C', 'D')] == ['001', '001', '001', '002']


@pytest.mark.parametrize('rows', ['1,A,\n1,B,\n', '1,A,\n2,a,\n'])
def test_load_rejects_duplicates(tmp_path, rows):
    path = tmp_path / 'baza.csv'
    path.write_text('EAN,Nazwa,Inne nazwy\n' + rows, encoding='utf-8')
    with pytest.raises(ValueError):
        load_product_database(path)


def test_load_skips_rows_without_ean_or_name(tmp_path):
    path = tmp_path / 'baza.csv'
    path.write_text('EAN,Nazwa,Inne nazwy\n,,\n,A,\n❌ BRAK W BAZIE,B,\n1,,\n2,C,\n', encoding='utf-8')
    assert load_product_database(path).names == {'2': 'C'}


def test_missing_database_file_is_not_fatal(tmp_path):
    assert load_product_database(tmp_path / 'brak.csv').names == {}
