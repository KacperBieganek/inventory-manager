"""
Testy jednostkowe dla data_loader.py.

Uruchomienie: uv run pytest tests/ -v
"""
import pytest
import pandas as pd
from pathlib import Path

from data_loader import parse_pl_number, parse_pl_date, load_data


# ---------------------------------------------------------------------------
# 1. parse_pl_number
# ---------------------------------------------------------------------------

class TestParsePlNumber:

    def test_basic_decimal_comma(self):
        assert parse_pl_number('12,50') == pytest.approx(12.5)

    def test_basic_decimal_dot(self):
        assert parse_pl_number('12.50') == pytest.approx(12.5)

    def test_thousands_space(self):
        assert parse_pl_number('1 104,12') == pytest.approx(1104.12)

    def test_thousands_nbsp(self):
        """Niełamiąca spacja \xa0 z eksportu Excel/Google Sheets."""
        assert parse_pl_number('1\xa0104,12') == pytest.approx(1104.12)

    def test_with_zl_suffix(self):
        assert parse_pl_number('29,63 zł') == pytest.approx(29.63)

    def test_with_Zl_suffix(self):
        assert parse_pl_number('29,63 Zł') == pytest.approx(29.63)

    def test_large_number(self):
        assert parse_pl_number('19\xa0259,50 zł') == pytest.approx(19259.5)

    def test_integer_value(self):
        assert parse_pl_number('42') == pytest.approx(42.0)

    def test_zero(self):
        assert parse_pl_number('0') == pytest.approx(0.0)

    def test_zero_comma(self):
        assert parse_pl_number('0,00') == pytest.approx(0.0)

    def test_nan_returns_zero(self):
        assert parse_pl_number(float('nan')) == pytest.approx(0.0)

    def test_none_returns_zero(self):
        assert parse_pl_number(None) == pytest.approx(0.0)

    def test_pd_na_returns_zero(self):
        assert parse_pl_number(pd.NA) == pytest.approx(0.0)

    def test_empty_string_raises(self):
        """Pusty string nie jest liczbą — powinien rzucić ValueError."""
        with pytest.raises(ValueError):
            parse_pl_number('')


# ---------------------------------------------------------------------------
# 2. parse_pl_date
# ---------------------------------------------------------------------------

class TestParsePlDate:

    def test_dash_format(self):
        assert parse_pl_date('15-01-2026') == '2026-01-15'

    def test_dot_format_backward_compat(self):
        assert parse_pl_date('15.01.2026') == '2026-01-15'

    def test_no_leading_zeros_dot(self):
        assert parse_pl_date('1.1.2026') == '2026-01-01'

    def test_no_leading_zeros_dash(self):
        assert parse_pl_date('1-1-2026') == '2026-01-01'

    def test_end_of_year(self):
        assert parse_pl_date('31-12-2025') == '2025-12-31'

    def test_nan_returns_default(self):
        assert parse_pl_date(float('nan')) == '1900-01-01'

    def test_none_returns_default(self):
        assert parse_pl_date(None) == '1900-01-01'

    def test_pd_na_returns_default(self):
        assert parse_pl_date(pd.NA) == '1900-01-01'

    def test_invalid_string_returns_default(self):
        assert parse_pl_date('not-a-date') == '1900-01-01'

    def test_whitespace_stripped(self):
        assert parse_pl_date('  15-01-2026  ') == '2026-01-15'


# ---------------------------------------------------------------------------
# 3. load_data — wymagane pliki
# ---------------------------------------------------------------------------

class TestLoadDataRequired:

    def test_missing_zakupy_raises(self, tmp_path):
        """Brak zakupy.csv rzuca FileNotFoundError."""
        (tmp_path / 'sprzedaze.csv').write_text('Data,Nazwa,Liczba sztuk\n')
        with pytest.raises(FileNotFoundError, match='zakupy'):
            load_data(tmp_path)

    def test_missing_sprzedaze_raises(self, tmp_path):
        """Brak sprzedaze.csv rzuca FileNotFoundError."""
        (tmp_path / 'zakupy.csv').write_text('Data zakupu,Nazwa,EAN,Cena netto,Ilość\n')
        with pytest.raises(FileNotFoundError, match='sprzedaze'):
            load_data(tmp_path)

    def test_zakupy_parsed_correctly(self, tmp_path):
        """Zakupy: daty, liczby i ilości poprawnie sparsowane."""
        (tmp_path / 'zakupy.csv').write_text(
            'Data zakupu,Nazwa,EAN,Cena Brutto,Cena netto,Ilość,Koszt całkowity netto\n'
            '15-01-2026,Phantasmal Flames Booster,196214126084,"14,22 zł","11,56 zł",216,"2 496,96 zł"\n',
            encoding='utf-8'
        )
        (tmp_path / 'sprzedaze.csv').write_text('Data,Nazwa,Liczba sztuk\n', encoding='utf-8')
        data = load_data(tmp_path)

        zakupy = data['zakupy']
        assert zakupy.iloc[0]['Data zakupu'] == '2026-01-15'
        assert zakupy.iloc[0]['Cena netto'] == pytest.approx(11.56)
        assert zakupy.iloc[0]['Ilość'] == pytest.approx(216.0)

    def test_sprzedaze_old_format_no_price_columns(self, tmp_path):
        """Stary format sprzedaży (bez kolumn cenowych) nie rzuca błędu."""
        (tmp_path / 'zakupy.csv').write_text(
            'Data zakupu,Nazwa,EAN,Cena Brutto,Cena netto,Ilość\n'
            '15-01-2026,Test,123,10,8,5\n',
            encoding='utf-8'
        )
        (tmp_path / 'sprzedaze.csv').write_text(
            'Data,Nazwa,Liczba sztuk\n'
            '20-01-2026,Test,3\n',
            encoding='utf-8'
        )
        data = load_data(tmp_path)
        sprzedaze = data['sprzedaze']
        assert 'Cena netto za sztukę' not in sprzedaze.columns
        assert sprzedaze.iloc[0]['Data'] == '2026-01-20'
        assert sprzedaze.iloc[0]['Liczba sztuk'] == pytest.approx(3.0)

    def test_sprzedaze_new_format_with_price_columns(self, tmp_path):
        """Nowy format sprzedaży (z kolumnami cenowymi) poprawnie sparsowany."""
        (tmp_path / 'zakupy.csv').write_text(
            'Data zakupu,Nazwa,EAN,Cena Brutto,Cena netto,Ilość\n'
            '15-01-2026,Test,123,10,8,5\n',
            encoding='utf-8'
        )
        (tmp_path / 'sprzedaze.csv').write_text(
            'Data,Nazwa,EAN,Liczba sztuk,Cena brutto za sztukę,VAT %,Cena netto za sztukę,Suma netto\n'
            '26-06-2026,Test,123,10,"36,45 zł",23,"29,63 zł","296,30 zł"\n',
            encoding='utf-8'
        )
        data = load_data(tmp_path)
        sprzedaze = data['sprzedaze']
        assert sprzedaze.iloc[0]['Cena netto za sztukę'] == pytest.approx(29.63)
        assert sprzedaze.iloc[0]['Suma netto'] == pytest.approx(296.30)
        assert sprzedaze.iloc[0]['VAT %'] == pytest.approx(23.0)

    def test_sprzedaze_nbsp_in_prices(self, tmp_path):
        """Niełamiące spacje w cenach sprzedaży są obsługiwane."""
        (tmp_path / 'zakupy.csv').write_text(
            'Data zakupu,Nazwa,EAN,Cena Brutto,Cena netto,Ilość\n'
            '15-01-2026,Test,123,10,8,5\n',
            encoding='utf-8'
        )
        (tmp_path / 'sprzedaze.csv').write_text(
            'Data,Nazwa,EAN,Liczba sztuk,Cena brutto za sztukę,VAT %,Cena netto za sztukę,Suma netto\n'
            '26-06-2026,Test,123,650,"36\xa045\xa0zł",23,"29\xa063\xa0zł","19\xa0259,50\xa0zł"\n',
            encoding='utf-8'
        )
        data = load_data(tmp_path)
        sprzedaze = data['sprzedaze']
        assert sprzedaze.iloc[0]['Suma netto'] == pytest.approx(19259.50)


# ---------------------------------------------------------------------------
# 4. load_data — opcjonalne pliki
# ---------------------------------------------------------------------------

class TestLoadDataOptional:

    @pytest.fixture
    def required_files(self, tmp_path):
        """Tworzy wymagane pliki — fixture do ponownego użycia."""
        (tmp_path / 'zakupy.csv').write_text(
            'Data zakupu,Nazwa,EAN,Cena Brutto,Cena netto,Ilość\n'
            '15-01-2026,Test,123,10,8,5\n',
            encoding='utf-8'
        )
        (tmp_path / 'sprzedaze.csv').write_text(
            'Data,Nazwa,Liczba sztuk\n',
            encoding='utf-8'
        )
        return tmp_path

    def test_all_optional_missing_returns_empty_dataframes(self, required_files):
        """Brak wszystkich opcjonalnych plików — zwraca puste DataFrame z właściwymi kolumnami."""
        data = load_data(required_files)
        assert data['produkty_zuzyte'].empty
        assert data['produkty_powstale'].empty
        assert data['marketing'].empty
        assert data['koszty'].empty

    def test_empty_dataframes_have_correct_columns(self, required_files):
        """Puste DataFrame mają właściwe kolumny do dalszego przetwarzania."""
        data = load_data(required_files)
        assert 'ID Operacji' in data['produkty_zuzyte'].columns
        assert 'Liczba Sztuk' in data['produkty_zuzyte'].columns
        assert 'ID Operacji (Produkty zużyte)' in data['produkty_powstale'].columns
        assert 'Ilosc' in data['marketing'].columns
        assert 'Kwota_netto' in data['koszty'].columns

    def test_produkty_powstale_without_cena_netto(self, required_files):
        """produkty_powstale bez kolumny Cena Netto nie rzuca błędu."""
        (required_files / 'produkty_powstale.csv').write_text(
            'ID Operacji (Produkty zużyte),Nazwa,EAN,Liczba Sztuk\n'
            '1,151 Booster,PKM-151-BOOSTER,6\n',
            encoding='utf-8'
        )
        data = load_data(required_files)
        assert len(data['produkty_powstale']) == 1
        assert 'Cena Netto' not in data['produkty_powstale'].columns

    def test_produkty_powstale_with_cena_netto(self, required_files):
        """produkty_powstale z kolumną Cena Netto — poprawnie sparsowana."""
        (required_files / 'produkty_powstale.csv').write_text(
            'ID Operacji (Produkty zużyte),Nazwa,EAN,Liczba Sztuk,Cena Netto\n'
            '1,151 Booster,PKM-151-BOOSTER,6,"28,05 zł"\n',
            encoding='utf-8'
        )
        data = load_data(required_files)
        assert data['produkty_powstale'].iloc[0]['Cena Netto'] == pytest.approx(28.05)

    def test_marketing_loaded_correctly(self, required_files):
        """marketing.csv poprawnie wczytany z ilościami."""
        (required_files / 'marketing.csv').write_text(
            'Nazwa,EAN,Ilosc\n'
            '151 Booster,PKM-151-BOOSTER,2\n',
            encoding='utf-8'
        )
        data = load_data(required_files)
        assert len(data['marketing']) == 1
        assert data['marketing'].iloc[0]['Ilosc'] == pytest.approx(2.0)

    def test_koszty_loaded_correctly(self, required_files):
        """koszty.csv poprawnie wczytany z datami i kwotami."""
        (required_files / 'koszty.csv').write_text(
            'Data,Kategoria,Opis,Kwota_netto\n'
            '15-01-2026,Wysyłka,Paczka InPost,12.50\n'
            '20-01-2026,Opakowania,Koperty x100,45.00\n',
            encoding='utf-8'
        )
        data = load_data(required_files)
        koszty = data['koszty']
        assert len(koszty) == 2
        assert koszty.iloc[0]['Data'] == '2026-01-15'
        assert koszty.iloc[0]['Kwota_netto'] == pytest.approx(12.5)
        assert koszty.iloc[1]['Kwota_netto'] == pytest.approx(45.0)

    def test_produkty_zuzyte_date_parsed(self, required_files):
        """Data Transformacji w produkty_zuzyte poprawnie sparsowana."""
        (required_files / 'produkty_zuzyte.csv').write_text(
            'ID Operacji,Data Transformacji,Nazwa,EAN,Liczba Sztuk\n'
            '1,01-01-2026,151 Mini Tin Mix,820650853067,3\n',
            encoding='utf-8'
        )
        data = load_data(required_files)
        assert data['produkty_zuzyte'].iloc[0]['Data Transformacji'] == '2026-01-01'
