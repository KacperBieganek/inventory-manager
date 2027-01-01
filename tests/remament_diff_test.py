"""Testy jednostkowe dla remament_diff.py."""
import os

import pandas as pd
import pytest

from product_db import ProductDatabase
from remament_diff import compare, outdated_inputs


@pytest.fixture
def database():
    db = ProductDatabase()
    db.add('111', '151 Booster')
    db.add('222', 'Moltres UPC')
    return db


def stock(*rows):
    return pd.DataFrame(rows, columns=['Produkt', 'EAN', 'Data_zakupu', 'Ilosc_pozostala', 'Cena_zakupu'], dtype=str)


def count(*rows):
    return pd.DataFrame(rows, columns=['Nazwa', 'Ilosc'], dtype=str)


def result(diff):
    return diff[['Nazwa', 'Roznica', 'Status']].values.tolist()


def test_matching_count_gives_no_differences(database):
    fifo = stock(('151 Booster', '111', '2026-01-01', '4', '10'), ('151 Booster', '111', '2026-02-01', '6', '20'))
    assert compare(fifo, count(('151 - booster', '7'), ('151 Booster', '3')), database).empty


def test_difference_is_valued_at_average_cost(database):
    fifo = stock(('151 Booster', '111', '2026-01-01', '4', '10'), ('151 Booster', '111', '2026-02-01', '6', '20'))
    diff = compare(fifo, count(('151 Booster', '8')), database)
    assert result(diff) == [['151 Booster', -2.0, 'za mało']]
    assert diff['Wartosc_roznicy'].tolist() == [-32.0]


def test_negative_stock_is_included(database):
    fifo = stock(('151 Booster', '111', 'brak_zakupu', '-4', '0'))
    assert result(compare(fifo, count(('151 Booster', '3')), database)) == [['151 Booster', 7.0, 'za dużo']]


def test_same_product_under_two_eans_is_joined(database):
    fifo = stock(('Moltres UPC', 'OLD-EAN', '2025-12-15', '1', '569'), ('Moltres UPC', '222', '2026-01-01', '1', '828'))
    assert compare(fifo, count(('Moltres UPC', '2')), database).empty


def test_counted_zero_differs_from_not_counted(database):
    fifo = stock(('151 Booster', '111', '2026-01-01', '4', '10'), ('Moltres UPC', '222', '2026-01-01', '1', '828'))
    diff = compare(fifo, count(('151 Booster', '0'), ('Moltres UPC', None)), database)
    assert result(diff) == [['151 Booster', -4.0, 'za mało'], ['Moltres UPC', -1.0, 'nie policzono']]


def test_product_unknown_to_fifo_is_reported(database):
    diff = compare(stock(('151 Booster', '111', '2026-01-01', '1', '10')),
                   count(('151 Booster', '1'), ('Nowość', '2')), database)
    assert result(diff) == [['Nowość', 2.0, 'brak w systemie']]


def test_product_without_ean_is_matched_by_name(database):
    fifo = stock(('Mini Tin Vol 3', 'Mini Tin Vol 3', '2026-10-29', '20', '56.91'))
    assert compare(fifo, count(('mini tin vol 3', '20')), database).empty


def test_outdated_report_is_detected(tmp_path):
    year = tmp_path / '2026'
    (year / 'podsumowanie').mkdir(parents=True)
    report, sales, counted = year / 'podsumowanie' / 'r.csv', year / 'sprzedaze.csv', year / 'spis_calosc.csv'
    for path, modified in [(report, 100), (sales, 200), (counted, 300)]:
        path.touch()
        os.utime(path, (modified, modified))
    assert outdated_inputs(year, report) == ['sprzedaze.csv']
