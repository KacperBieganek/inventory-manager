"""Testy podsumowania finansowego roku."""
import pandas as pd
import pytest

from data_loader import load_data, parse_pl_number
from main import financial_summary

REPORT = {'saleslog': [{'Przychod_netto': 1000.0, 'Koszt_FIFO_netto': 600.0},
                       {'Przychod_netto': 0.0, 'Koszt_FIFO_netto': 50.0, 'Typ': 'marketing'}],
          'total_value_netto': 500.0, 'stock': []}
COSTS = pd.DataFrame([['2026-01-01', 'Wysyłki', 'Inpost', 100.0]], columns=['Data', 'Kategoria', 'Opis', 'Kwota_netto'])
NO_INCOME = pd.DataFrame(columns=['Data', 'Opis', 'Kwota_netto'])


def amount(lines, label):
    [line] = [line for line in lines if label in line]
    return parse_pl_number(line.split()[-2].replace(',', '').rstrip('%'))


def income(*rows):
    return pd.DataFrame(rows, columns=['Data', 'Opis', 'Kwota_netto'])


def test_summary_without_other_income():
    lines = financial_summary(REPORT, 2000.0, COSTS, NO_INCOME)
    assert not any('Inne przychody' in line for line in lines)
    assert amount(lines, 'Ryczałt') == 30
    assert amount(lines, 'Zysk rzeczywisty (po') == pytest.approx(350 - 30 - 100)


def test_other_income_is_taxed_and_added_to_the_profit():
    shipping = income(['2026-12-31', 'Wysyłka - Empik', 200.0], ['2026-12-31', 'Wysyłka - Cardmarket', 100.0])
    lines = financial_summary(REPORT, 2000.0, COSTS, shipping)
    assert amount(lines, 'Inne przychody') == 300
    assert amount(lines, '- Wysyłka - Empik') == 200
    assert amount(lines, 'Ryczałt') == 39
    assert amount(lines, 'Zysk rzeczywisty (po') == pytest.approx(350 + 300 - 39 - 100)
    assert amount(lines, 'Wynik łączny') == pytest.approx(511 + 500)


def test_other_income_does_not_change_the_margin_on_goods():
    before = financial_summary(REPORT, 2000.0, COSTS, NO_INCOME)
    after = financial_summary(REPORT, 2000.0, COSTS, income(['2026-12-31', 'Wysyłka', 300.0]))
    for label in ('Przychód netto (sprzedaż)', 'Zysk netto', 'Wartość magazynu'):
        assert amount(before, label) == amount(after, label)
    assert [l for l in before if 'Marża' in l or 'Narzut' in l] == [l for l in after if 'Marża' in l or 'Narzut' in l]


def test_income_file_is_read(tmp_path):
    (tmp_path / 'zakupy.csv').write_text('Data zakupu,Nazwa,Cena netto,Ilość\n01-01-2026,A,1,1\n')
    (tmp_path / 'sprzedaze.csv').write_text('Data,Nazwa,Liczba sztuk\n01-01-2026,A,1\n')
    assert load_data(tmp_path)['przychody'].empty
    (tmp_path / 'przychody.csv').write_text('Data,Opis,Kwota_netto\n31-12-2026,Wysyłka,"1 489,40 zł"\n')
    [row] = load_data(tmp_path)['przychody'].to_dict('records')
    assert row == {'Data': '2026-12-31', 'Opis': 'Wysyłka', 'Kwota_netto': pytest.approx(1489.40)}
