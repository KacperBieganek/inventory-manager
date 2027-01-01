"""Testy jednostkowe dla ksef_import.py."""
from datetime import date, timedelta
from fractions import Fraction

import pytest

from ksef_boxes import Boxes
from ksef_import import (apply_corrections, is_ean, parse_correction, returned_in_sheet, KOSZT, PACZKI, PODZIAL, POMIN, PUDELKA, PYTAJ, SPRAWDZ, TOWAR, WYSYLKA, Cost, DictionaryEntry, InvoiceLine, Purchase, import_invoices,
                         is_generic, load_dictionary, parse_invoice, save_dictionary)
from name_match import NameMatcher
from product_db import ProductDatabase

NIP = '2222222222'


@pytest.fixture
def database():
    db = ProductDatabase()
    db.add('196214126084', 'Phantasmal Flames Booster')
    db.add('196214000001', 'Phantasmal Flames Booster Box')
    db.add('820650876202-A', 'Iron Treads Tin')
    db.add('820650876202-B', 'Great Tusk Tin')
    return db


def invoice_xml(rows, kind='VAT', currency='PLN', sale_date='<P_6>2026-03-04</P_6>', total='123.00'):
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
  <Podmiot1><DaneIdentyfikacyjne><NIP>{NIP}</NIP><Nazwa>Sklep</Nazwa></DaneIdentyfikacyjne></Podmiot1>
  <Fa><KodWaluty>{currency}</KodWaluty><P_1>2026-03-05</P_1><P_2>FV/1</P_2>{sale_date}<P_15>{total}</P_15>
  <RodzajFaktury>{kind}</RodzajFaktury>{rows}</Fa>
</Faktura>""".encode()


ROW = '<FaWiersz><P_7>PF booster</P_7><GTIN>0196214126084</GTIN><P_8B>10</P_8B>{}</FaWiersz>'


def line(name='PF booster', quantity=10, net_total=100.0, day=date(2026, 3, 4), gtin='', vat_rate=23):
    return InvoiceLine(NIP, 'Sklep', 'FV/1', day, name, gtin, quantity, net_total, vat_rate)


def purchases_from(result):
    return result.new_purchases, result.similar_purchases


def new_from(result):
    return result.new_purchases


def purchase(ean='196214126084', quantity=10, net_price=10.0, day=date(2026, 3, 5)):
    return Purchase(day, ean, 'x', quantity, net_price)


def entry(ean='196214126084', kind=TOWAR, multiplier=1):
    return {line().key: DictionaryEntry(NIP, 'Sklep', 'PF booster', kind, ean, 'Phantasmal Flames Booster', multiplier)}


def test_parse_invoice_reads_net_line():
    lines, problems = parse_invoice(invoice_xml(ROW.format('<P_9A>10</P_9A><P_11>95.00</P_11><P_12>23</P_12>'), total='116.85'))
    assert not problems
    assert [vars(parsed) for parsed in lines] == [vars(line(net_total=95.0, gtin='0196214126084'))]


def test_parse_invoice_converts_gross_line_to_net():
    [parsed], _ = parse_invoice(invoice_xml(ROW.format('<P_11A>123.00</P_11A><P_12>23</P_12>')))
    assert parsed.net_total == pytest.approx(100)


def test_parse_invoice_without_vat_rate_keeps_full_cost():
    [parsed], _ = parse_invoice(invoice_xml(ROW.format('<P_11A>123.00</P_11A>')))
    assert (parsed.net_total, parsed.vat_rate) == (123, None)


def test_parse_invoice_uses_issue_date_when_sale_date_is_missing():
    [parsed], _ = parse_invoice(invoice_xml(ROW.format('<P_11>1</P_11>'), sale_date=''))
    assert parsed.day == date(2026, 3, 5)


@pytest.mark.parametrize('xml, reason', [
    (invoice_xml(ROW.format('<P_11>1</P_11>'), kind='KOR'), 'typu KOR'),
    (invoice_xml('', kind='ZAL'), 'typu ZAL'),
    (invoice_xml(ROW.format('<P_11>1</P_11>'), currency='EUR'), 'waluta EUR'),
    (invoice_xml(''), 'bez pozycji'),
    (invoice_xml(ROW.format('')), 'bez ilości albo wartości'),
    (invoice_xml(ROW.format('<P_11>5</P_11>') + ROW.format('<P_11>-5</P_11>')), 'rabat większy'),
    (b'<Invoice/>', 'nieobs'),
])
def test_unusual_invoices_go_to_manual_check(xml, reason):
    lines, problems = parse_invoice(xml)
    assert not lines
    assert reason in problems[0]


def test_ean_on_invoice_needs_no_dictionary(database):
    entries = {}
    rows = new_from(import_invoices([line(gtin='0196214126084')], entries, [], database))
    assert rows.values.tolist() == [['04-03-2026', 'Phantasmal Flames Booster', '196214126084',
                                     '12,30 zł', '10,00 zł', '10', '100,00 zł']]


def test_shared_ean_is_left_for_the_user(database):
    entries = {}
    rows = new_from(import_invoices([line(gtin='820650876202')], entries, [], database))
    assert rows.empty
    assert entries[line().key].kind == SPRAWDZ


def test_recorded_purchase_is_not_added_again(database):
    purchases = [purchase()]
    new, similar = purchases_from(import_invoices([line()], entry(), purchases, database))
    assert new.empty and similar.empty
    assert not purchases


def test_one_purchase_covers_only_one_invoice_line(database):
    new, similar = purchases_from(import_invoices([line(), line()], entry(), [purchase()], database))
    assert (len(new), len(similar)) == (1, 0)


def test_unknown_name_is_suggested_from_purchases(database):
    entries = {}
    rows = new_from(import_invoices([line()], entries, [purchase()], database))
    suggestion = entries[line().key]
    assert rows.empty
    assert (suggestion.kind, suggestion.ean, suggestion.multiplier) == (SPRAWDZ, '196214126084', 1)


def test_suggestion_recognises_a_pack_recorded_as_pieces(database):
    entries = {}
    import_invoices([line(quantity=1, net_total=360)], entries, [purchase(quantity=36)], database)
    assert entries[line().key].multiplier == 36


def test_ambiguous_match_is_not_suggested(database):
    entries = {}
    import_invoices([line()], entries, [purchase(), purchase(ean='196214000001')], database)
    assert entries[line().key].ean == ''


def test_second_invoice_resolves_an_ambiguous_match(database):
    entries = {}
    later = date(2026, 6, 1)
    import_invoices([line(), line(day=later)], entries,
                    [purchase(), purchase(ean='196214000001'), purchase(day=later)], database)
    assert entries[line().key].ean == '196214126084'


def test_multiplier_and_missing_vat(database):
    rows = new_from(import_invoices([line(quantity=1, net_total=360, vat_rate=None)], entry(multiplier=36), [], database))
    assert rows.iloc[0].tolist()[3:] == ['', '10,00 zł', '36', '360,00 zł']


def test_skipped_names_are_not_imported(database):
    new, similar = purchases_from(import_invoices([line()], entry(kind=POMIN), [], database))
    assert new.empty and similar.empty


def test_dictionary_survives_saving(tmp_path, database):
    path = tmp_path / 'slownik.csv'
    save_dictionary(path, entry(multiplier=36))
    assert load_dictionary(path, database) == entry(multiplier=36)


@pytest.mark.parametrize('row, reason', [
    ('towar,,Nieznany,1,', 'nie ma w bazie'),
    ('towar,196214000001,Phantasmal Flames Booster,1,', 'nie pasuje'),
    ('twar,,Phantasmal Flames Booster,1,', 'nieznany rodzaj'),
    ('towar,,Phantasmal Flames Booster,0,', 'mnożnik'),
    ('wysylka,,,1,', 'nieznany rodzaj'),
    ('koszt,,,1,', 'wpisz w kolumnie Produkt kategorię'),
    ('koszt,,Phantasmal Flames Booster,1,', 'wpisz w kolumnie Produkt kategorię'),
])
def test_dictionary_mistakes_are_reported(tmp_path, database, row, reason):
    path = tmp_path / 'slownik.csv'
    path.write_text(f'NIP,Sprzedawca,Nazwa na fakturze,Rodzaj,EAN,Produkt,Mnożnik,Podpowiedź\n{NIP},Sklep,PF,{row}\n')
    with pytest.raises(ValueError, match=reason):
        load_dictionary(path, database)


def test_dictionary_accepts_product_name_without_ean(tmp_path, database):
    path = tmp_path / 'slownik.csv'
    path.write_text('NIP,Sprzedawca,Nazwa na fakturze,Rodzaj,EAN,Produkt,Mnożnik,Podpowiedź\n'
                    f'{NIP},Sklep,PF,towar,,phantasmal flames - booster,,\n')
    [loaded] = load_dictionary(path, database).values()
    assert (loaded.ean, loaded.product) == ('196214126084', 'Phantasmal Flames Booster')


@pytest.mark.parametrize('days_late', [20, 60, 200])
def test_purchase_typed_in_late_is_not_added_again(database, days_late):
    purchases = [purchase(day=line().day + timedelta(days=days_late))]
    new, similar = purchases_from(import_invoices([line()], entry(), purchases, database))
    assert new.empty and similar.empty and not purchases


def test_each_invoice_takes_the_closest_purchase(database):
    late, close = purchase(day=date(2026, 5, 1)), purchase(day=date(2026, 3, 6))
    purchases = [late, close]
    import_invoices([line()], entry(), purchases, database)
    assert purchases == [late]


def test_same_product_with_another_quantity_is_left_for_comparison(database):
    new, similar = purchases_from(import_invoices([line()], entry(), [purchase(quantity=12, day=date(2026, 4, 1))], database))
    assert new.empty
    assert similar.iloc[0].tolist()[-3:] == ['Sklep, FV/1', '01-04-2026: 12 × 10,00 zł', '']


def test_late_suggestion_is_marked_as_less_certain(database):
    entries = {}
    import_invoices([line()], entries, [purchase(day=date(2026, 4, 20))], database)
    assert entries[line().key].ean == '196214126084'
    assert 'odległa data' in entries[line().key].hint


@pytest.mark.parametrize('prices', [
    '<P_9A>10</P_9A><P_12>23</P_12>',
    '<P_9A>11</P_9A><P_10>10</P_10><P_12>23</P_12>',
    '<P_9B>12.30</P_9B><P_12>23</P_12>',
    '<P_9B>13.30</P_9B><P_10>10</P_10><P_12>23</P_12>',
])
def test_value_is_calculated_from_the_unit_price(prices):
    [parsed], problems = parse_invoice(invoice_xml(ROW.format(prices)))
    assert parsed.net_total == pytest.approx(100)
    assert not problems


def test_product_split_over_many_lines_is_merged():
    row = '<FaWiersz><P_7>PF booster</P_7><P_8B>{}</P_8B><P_11>{}</P_11><P_12>23</P_12></FaWiersz>'
    [parsed], _ = parse_invoice(invoice_xml(row.format(4, 40) + row.format(1, 10) + row.format(1, 10)))
    assert (parsed.quantity, parsed.net_total) == (6, 60)


def test_coupon_is_spread_over_the_products():
    row = '<FaWiersz><P_7>{}</P_7><P_8B>1</P_8B><P_11A>{}</P_11A><P_12>23</P_12></FaWiersz>'
    rows = row.format('A', 369) + row.format('B', 123) + row.format('Kupon', -49.2)
    lines, problems = parse_invoice(invoice_xml(rows, total='442.80'))
    assert [round(parsed.net_total, 2) for parsed in lines] == [270, 90]
    assert not problems


def test_lines_that_do_not_add_up_to_the_invoice_are_reported():
    lines, problems = parse_invoice(invoice_xml(ROW.format('<P_11>100</P_11><P_12>23</P_12>'), total='150.00'))
    assert len(lines) == 1
    assert '123,00 zł, a faktura 150,00 zł' in problems[0]


def test_several_invoices_recorded_as_one_purchase(database):
    purchases = [purchase(quantity=6)]
    lines = [line(quantity=4, net_total=40), line(quantity=1, net_total=10), line(quantity=1, net_total=10)]
    new, similar = purchases_from(import_invoices(lines, entry(), purchases, database))
    assert new.empty and similar.empty and not purchases


def test_shipping_is_added_to_the_product_cost(database):
    purchases = [purchase(quantity=2, net_price=81.75)]
    entries = entry()
    lines = [line(quantity=2, net_total=157), line(name='Koszt dostawy', quantity=1, net_total=6.5)]
    new, similar = purchases_from(import_invoices(lines, entries, purchases, database))
    assert new.empty and similar.empty and not purchases
    assert entries[lines[1].key].kind == WYSYLKA


def test_invoice_with_shipping_only_is_ignored(database):
    new, similar = purchases_from(import_invoices([line(name='Koszt dostawy')], {}, [], database))
    assert new.empty and similar.empty


def test_whole_seller_can_be_skipped(database):
    entries = {(NIP, '*'): DictionaryEntry(NIP, 'InPost', '*', POMIN), **entry(ean='', kind=SPRAWDZ)}
    new = new_from(import_invoices([line(name='Paczkomat 123'), line()], entries, [], database))
    assert new.empty
    assert list(entries) == [(NIP, '*')]


def test_whole_seller_rule_only_skips(tmp_path, database):
    path = tmp_path / 'slownik.csv'
    save_dictionary(path, {(NIP, '*'): DictionaryEntry(NIP, 'Sklep', '*', WYSYLKA)})
    with pytest.raises(ValueError, match='tylko z rodzajem'):
        load_dictionary(path, database)


def cost_entries(name='*', kind=KOSZT):
    entry = DictionaryEntry(NIP, 'Inpost', name, kind, '', 'Wysyłki')
    return {(NIP, name.lower()): entry}


def recorded_cost(net_total=30.0, day=date(2026, 3, 10), description='Inpost'):
    return Cost(day, 'Wysyłki', description, net_total)


def cost_rows(costs):
    return [(c.day, c.category, c.description, c.net_total) for c in costs]


def test_whole_seller_becomes_one_cost_per_invoice(database):
    lines = [line(name='Paczkomat 1', net_total=10), line(name='Paczkomat 2', net_total=20)]
    result = import_invoices(lines, cost_entries(), [], database)
    assert cost_rows(result.new_costs) == [(date(2026, 3, 4), 'Wysyłki', 'Inpost, FV/1', 30)]
    assert result.new_purchases.empty


def test_single_line_can_be_a_cost_next_to_products(database):
    entries = {**entry(), **cost_entries('Folia')}
    result = import_invoices([line(), line(name='Folia', net_total=5)], entries, [], database)
    assert len(result.new_purchases) == 1
    assert [c.net_total for c in result.new_costs] == [5]


def test_recorded_cost_is_not_added_again(database):
    recorded = [recorded_cost()]
    result = import_invoices([line(net_total=30)], cost_entries(), [], database, recorded)
    assert not result.new_costs and not result.similar_costs and not recorded


def test_cost_with_another_amount_is_left_for_comparison(database):
    result = import_invoices([line(net_total=30)], cost_entries(), [], database, [recorded_cost(net_total=31)])
    assert not result.new_costs
    assert len(result.similar_costs) == 1


def cost_invoices(*amounts):
    return [InvoiceLine(NIP, 'Sklep', f'FV/{i}', date(2026, 3, i), 'Paczka', '', 1, amount, 23)
            for i, amount in enumerate(amounts, start=1)]


def test_recorded_cost_can_combine_consecutive_invoices(database):
    recorded = [recorded_cost(net_total=60, day=date(2026, 5, 10))]
    result = import_invoices(cost_invoices(10, 20, 30, 45), cost_entries(), [], database, recorded)
    assert [c.net_total for c in result.new_costs] == [45]
    assert not result.similar_costs and not recorded


def test_single_invoice_is_matched_before_combined_ones(database):
    recorded = [recorded_cost(net_total=30)]
    result = import_invoices(cost_invoices(10, 20, 30), cost_entries(), [], database, recorded)
    assert [c.net_total for c in result.new_costs] == [10, 20]


@pytest.mark.parametrize('combined', [
    recorded_cost(net_total=40),
    recorded_cost(net_total=60, description='Apaczka'),
    recorded_cost(net_total=60, day=date(2026, 8, 1)),
])
def test_cost_that_only_resembles_a_combined_one_is_kept(database, combined):
    recorded = [combined]
    import_invoices(cost_invoices(10, 20, 30), cost_entries(), [], database, recorded)
    assert recorded == [combined]


def test_cost_seller_is_suggested_from_recorded_costs(database):
    entries = {}
    result = import_invoices([line(name='Paczkomat 1', net_total=30)], entries, [], database, [recorded_cost()])
    suggestion = entries[NIP, '*']
    assert (suggestion.kind, suggestion.seller, suggestion.product) == (SPRAWDZ, 'Inpost', 'Wysyłki')
    assert not result.new_costs


def test_unconfirmed_seller_suggestion_changes_nothing(database):
    entries = cost_entries(kind=SPRAWDZ)
    result = import_invoices([line(name='Paczkomat 1')], entries, [], database)
    assert not result.new_costs
    assert len(entries) == 2


def test_product_seller_is_not_suggested_as_a_cost(database):
    entries = entry()
    import_invoices([line(), line(name='Inne', net_total=30)], entries, [], database, [recorded_cost(net_total=130)])
    assert (NIP, '*') not in entries


def test_cost_dictionary_survives_saving(tmp_path, database):
    path = tmp_path / 'slownik.csv'
    save_dictionary(path, cost_entries())
    assert load_dictionary(path, database) == cost_entries()


PACK, BOX, HALF_BOX = '196214126084', '196214000001', '196214000002'


@pytest.fixture
def box_database(database):
    database.add(HALF_BOX, 'Phantasmal Flames Half Booster Box')
    database.add('5', 'Hobbit Collector Booster Box')
    database.add('6', 'Heroines Gift Edition')
    return database


@pytest.fixture
def boxes():
    return Boxes({BOX: (PACK, 36)})


@pytest.fixture
def both_boxes():
    return Boxes({BOX: (PACK, 36), HALF_BOX: (PACK, 18)})


def box_purchase(quantity, net_price=360.0, ean=BOX, product='Phantasmal Flames Booster Box', day=date(2026, 3, 5)):
    return Purchase(day, ean, product, quantity, net_price)


def packs_line(quantity, **options):
    return line(quantity=quantity, net_total=quantity * 10.0, **options)


def box_entry(kind=TOWAR):
    return entry(ean=BOX, kind=kind, multiplier=Fraction(1, 36))


def box_seller():
    return {(NIP, '*'): DictionaryEntry(NIP, 'Sklep', '*', PUDELKA)}


def test_packs_on_invoice_match_boxes_in_the_sheet(box_database, boxes):
    purchases = [box_purchase(3)]
    new, similar = purchases_from(import_invoices([packs_line(108)], entry(), purchases, box_database, boxes=boxes))
    assert new.empty and similar.empty and not purchases


def test_box_is_suggested_when_the_invoice_lists_packs(box_database, boxes):
    entries = {}
    import_invoices([packs_line(108)], entries, [box_purchase(3)], box_database, boxes=boxes)
    suggestion = entries[line().key]
    assert (suggestion.ean, suggestion.multiplier) == (BOX, Fraction(1, 36))
    assert 'pudełka w arkuszu' in suggestion.hint


def test_box_without_a_recipe_is_suggested_by_name(box_database):
    entries = {}
    import_invoices([packs_line(24)], entries, [box_purchase(2, 120, '5', 'Hobbit Collector Booster Box')], box_database)
    assert (entries[line().key].ean, entries[line().key].multiplier) == ('5', Fraction(1, 12))


def test_product_that_is_not_a_box_is_not_suggested_for_packs(box_database):
    entries = {}
    import_invoices([packs_line(24)], entries, [box_purchase(2, 120, '6', 'Heroines Gift Edition')], box_database)
    assert entries[line().key].ean == ''


def test_same_name_can_be_loose_packs_and_boxes(box_database, boxes):
    entries = {}
    later = date(2026, 6, 1)
    purchases = [box_purchase(3), purchase(quantity=5, day=later)]
    import_invoices([packs_line(108), packs_line(5, day=later)], entries, purchases, box_database, boxes=boxes)
    assert entries[line().key].ean == BOX
    assert not purchases


def test_new_purchase_from_a_box_seller_is_written_as_boxes(box_database, boxes):
    new = new_from(import_invoices([packs_line(72)], {**entry(), **box_seller()}, [], box_database, boxes=boxes))
    assert new.values.tolist() == [['04-03-2026', 'Phantasmal Flames Booster Box', BOX,
                                    '442,80 zł', '360,00 zł', '2', '720,00 zł']]


def test_loose_packs_from_a_box_seller_stay_packs(box_database, boxes):
    new = new_from(import_invoices([packs_line(10)], {**entry(), **box_seller()}, [], box_database, boxes=boxes))
    assert new[['EAN', 'Ilość']].values.tolist() == [[PACK, '10']]


def test_other_seller_needs_a_check_when_packs_make_full_boxes(box_database, boxes):
    new, similar = purchases_from(import_invoices([packs_line(72)], entry(), [], box_database, boxes=boxes))
    assert new.empty
    assert similar.iloc[0]['Uwagi'] == 'może to pudełka: 2 × Phantasmal Flames Booster Box'


def test_two_box_sizes_need_a_check_even_from_a_box_seller(box_database, both_boxes):
    entries = {**entry(), **box_seller()}
    new, similar = purchases_from(import_invoices([packs_line(36)], entries, [], box_database, boxes=both_boxes))
    assert new.empty
    assert 'Booster Box albo 2 × Phantasmal Flames Half Booster Box' in similar.iloc[0]['Uwagi']


def test_confirmed_box_name_falls_back_to_packs(box_database, boxes):
    lines = [packs_line(36), packs_line(10, day=date(2026, 6, 1))]
    new = new_from(import_invoices(lines, box_entry(), [], box_database, boxes=boxes))
    assert new[['EAN', 'Ilość']].values.tolist() == [[BOX, '1'], [PACK, '10']]


def test_box_seller_is_suggested(box_database, boxes):
    entries = entry()
    lines = [packs_line(36), packs_line(72, day=date(2026, 6, 1))]
    import_invoices(lines, entries, [box_purchase(1), box_purchase(2, day=date(2026, 6, 1))], box_database, boxes=boxes)
    assert entries[NIP, '*'].kind == SPRAWDZ
    assert 'PUDEŁKA?' in entries[NIP, '*'].hint


def test_wrong_earlier_suggestion_is_replaced(box_database, boxes):
    entries = entry(ean='820650876202-A', kind=SPRAWDZ)
    entries[line().key].hint = 'pasuje do zakupy.csv'
    import_invoices([packs_line(36)], entries, [box_purchase(1)], box_database, boxes=boxes)
    assert entries[line().key].ean == BOX


def test_earlier_suggestion_stays_when_there_is_no_better_one(box_database, boxes):
    entries = entry(kind=SPRAWDZ)
    entries[line().key].hint = 'pasuje do zakupy.csv'
    import_invoices([packs_line(36)], entries, [], box_database, boxes=boxes)
    assert entries[line().key].ean == PACK


@pytest.mark.parametrize('written, multiplier, saved', [
    ('', 1, '1'), ('36', 36, '36'), ('/36', Fraction(1, 36), '/36'), ('1/36', Fraction(1, 36), '/36'),
])
def test_multiplier_works_both_ways(tmp_path, database, written, multiplier, saved):
    path = tmp_path / 'slownik.csv'
    path.write_text('NIP,Sprzedawca,Nazwa na fakturze,Rodzaj,EAN,Produkt,Mnożnik,Podpowiedź\n'
                    f'{NIP},Sklep,PF,towar,,Phantasmal Flames Booster,{written},\n')
    entries = load_dictionary(path, database)
    assert [e.multiplier for e in entries.values()] == [multiplier]
    save_dictionary(path, entries)
    assert f',{saved},' in path.read_text()


def test_all_dictionary_mistakes_are_reported_at_once(tmp_path, database):
    path = tmp_path / 'slownik.csv'
    path.write_text('NIP,Sprzedawca,Nazwa na fakturze,Rodzaj,EAN,Produkt,Mnożnik,Podpowiedź\n'
                    f'{NIP},Sklep,A,koszt,,,,\n{NIP},Sklep,B,towar,,Nieznany,,\n')
    with pytest.raises(ValueError, match=r'(?s)wiersz 2: .*wiersz 3: '):
        load_dictionary(path, database)


def test_box_billed_as_a_box_stays_a_box(box_database, boxes):
    entries = {}
    import_invoices([line(name='PF Booster Box', quantity=2, net_total=720)], entries, [box_purchase(2)],
                    box_database, boxes=boxes)
    [suggestion] = entries.values()
    assert (suggestion.ean, suggestion.multiplier) == (BOX, 1)


def test_free_delivery_is_not_a_cost(database):
    result = import_invoices([line(name='Dostawa gratis', net_total=0)], cost_entries(), [], database)
    assert not result.new_costs


def test_products_with_the_same_shortened_name_are_told_apart_by_ean(box_database):
    lines = [line(name='PF', quantity=5, gtin='0' + PACK), line(name='PF', quantity=2, gtin='0' + BOX)]
    entries = {}
    new = new_from(import_invoices(lines, entries, [], box_database))
    assert sorted(new['EAN']) == sorted([PACK, BOX])
    assert {entry.name for entry in entries.values()} == {f'PF [{PACK}]', f'PF [{BOX}]'}


def test_earlier_decision_stays_with_its_own_product(box_database):
    lines = [line(gtin=PACK), line(quantity=2, gtin=BOX)]
    entries = entry()
    new = new_from(import_invoices(lines, entries, [], box_database))
    assert sorted(new['EAN']) == sorted([PACK, BOX])
    assert line().key in entries and len(entries) == 2


def test_ean_that_contradicts_the_dictionary_needs_a_check(box_database):
    new, similar = purchases_from(import_invoices([line(gtin='5')], entry(), [], box_database))
    assert new.empty
    assert similar.iloc[0]['Uwagi'] == 'EAN na fakturze to Hobbit Collector Booster Box'


def test_pack_seller_never_gets_boxes(box_database, boxes):
    entries = {**entry(), (NIP, '*'): DictionaryEntry(NIP, 'Bonito', '*', PACZKI)}
    new, similar = purchases_from(import_invoices([packs_line(72)], entries, [], box_database, boxes=boxes))
    assert similar.empty
    assert new[['EAN', 'Ilość']].values.tolist() == [[PACK, '72']]


def test_price_rounded_in_the_sheet_still_matches(database):
    purchases = [purchase(quantity=180, net_price=14.41)]
    new, similar = purchases_from(import_invoices([line(quantity=180, net_total=2592.85)], entry(), purchases, database))
    assert new.empty and similar.empty and not purchases


def test_one_box_billed_as_packs_does_not_suggest_a_rule_for_the_seller(box_database, boxes):
    entries = entry()
    import_invoices([packs_line(36)], entries, [box_purchase(1)], box_database, boxes=boxes)
    assert (NIP, '*') not in entries


def test_box_billed_with_the_pack_ean_is_recognised(box_database, boxes):
    entries, purchases = {}, [box_purchase(5)]
    billed = line(name='PF Display (36)', quantity=5, net_total=1800, gtin=PACK)
    new, similar = purchases_from(import_invoices([billed], entries, purchases, box_database, boxes=boxes))
    assert new.empty and similar.empty and not purchases
    assert entries[billed.key].ean == BOX


def test_new_box_billed_with_the_pack_ean_needs_a_check(box_database, boxes):
    billed = line(name='PF Display (36)', quantity=5, net_total=1800, gtin=PACK)
    new, similar = purchases_from(import_invoices([billed], {}, [], box_database, boxes=boxes))
    assert new.empty
    assert 'wygląda na pudełko' in similar.iloc[0]['Uwagi']


def test_unusual_price_needs_a_check(database):
    earlier = purchase(day=date(2025, 11, 1))
    new, similar = purchases_from(import_invoices([line(net_total=450)], entry(), [earlier], database))
    assert new.empty
    assert similar.iloc[0]['Uwagi'] == 'nietypowa cena, zwykle 10,00 zł'


def test_free_product_is_a_new_purchase(database):
    earlier = purchase(day=date(2025, 11, 1))
    new = new_from(import_invoices([line(quantity=1, net_total=0)], entry(), [earlier], database))
    assert new['Cena netto'].tolist() == ['0,00 zł']


@pytest.mark.parametrize('net_price', [36.50, 36.53, 36.58])
def test_price_typed_from_a_proforma_matches_without_the_delivery(database, net_price):
    purchases = [purchase(quantity=30, net_price=net_price, day=line().day - timedelta(days=23))]
    lines = [line(quantity=30, net_total=1095), line(name='KOSZTY PRZESYŁKI', quantity=1, net_total=2.44)]
    new, similar = purchases_from(import_invoices(lines, entry(), purchases, database))
    assert new.empty and similar.empty and not purchases


@pytest.mark.parametrize('net_price', [36.40, 36.70])
def test_price_outside_the_delivery_range_needs_a_check(database, net_price):
    purchases = [purchase(quantity=30, net_price=net_price, day=line().day - timedelta(days=23))]
    lines = [line(quantity=30, net_total=1095), line(name='KOSZTY PRZESYŁKI', quantity=1, net_total=2.44)]
    new, similar = purchases_from(import_invoices(lines, entry(), purchases, database))
    assert new.empty and len(similar) == 1


def test_group_of_invoices_is_matched_before_prices_without_delivery(database):
    invoices = [line(quantity=1, net_total=78.5) for _ in range(3)]
    deliveries = [line(name='Koszt dostawy', quantity=1, net_total=3.25) for _ in range(3)]
    for number, (product, delivery) in enumerate(zip(invoices, deliveries)):
        product.invoice = delivery.invoice = f'FV/{number}'
    purchases = [purchase(quantity=3, net_price=81.75), purchase(quantity=1, net_price=79, day=date(2026, 4, 25))]
    new, similar = purchases_from(import_invoices([*invoices, *deliveries], entry(), purchases, database))
    assert new.empty and similar.empty
    assert [p.quantity for p in purchases] == [1]


@pytest.mark.parametrize('name, generic', [
    ('Item', True),
    ('POKEMON ETB BOX', True),
    ('Pokémon TCG: Booster Box (36)', True),
    ('Pokemon TCG 3-Pack Blister', True),
    ('Pokemon TCG: ME 06 Booster (36)', False),
    ('Pokemon 151 Booster', False),
    ('Poke Ball Tin', False),
    ('One Piece Card Game: Premium Card Collection 6', False),
])
def test_generic_names_are_recognised(name, generic):
    assert is_generic(name) == generic


def generic_line(invoice, **options):
    found = line(name='Item', **options)
    found.invoice = invoice
    return found


def test_generic_name_is_asked_about_on_every_invoice(database):
    lines = [generic_line('FV/1'), generic_line('FV/2')]
    entries = {}
    result = import_invoices(lines, entries, [], database)
    assert [e.name for e in entries.values()] == ['Item [FV/1]', 'Item [FV/2]']
    assert result.questions == lines
    assert result.new_purchases.empty


def test_answer_about_a_generic_name_covers_only_its_invoice(database):
    answer = DictionaryEntry(NIP, 'Sklep', 'Item [FV/1]', TOWAR, '196214126084', 'Phantasmal Flames Booster')
    entries = {(NIP, 'item [fv/1]'): answer}
    result = import_invoices([generic_line('FV/1'), generic_line('FV/2')], entries, [], database)
    assert list(result.new_purchases['Nazwa']) == ['Phantasmal Flames Booster']
    assert [question.name for question in result.questions] == ['Item [FV/2]']


def test_generic_name_with_a_real_ean_is_not_asked_about(database):
    assert not import_invoices([generic_line('FV/1', gtin='0196214126084')], {}, [], database).questions
    assert import_invoices([generic_line('FV/1', gtin='000134919')], {}, [], database).questions


def test_earlier_unconfirmed_generic_name_is_replaced(database):
    entries = {(NIP, 'item'): DictionaryEntry(NIP, 'Sklep', 'Item')}
    import_invoices([generic_line('FV/1')], entries, [], database)
    assert [e.name for e in entries.values()] == ['Item [FV/1]']


def test_any_name_can_be_marked_to_be_asked_about(database):
    entries = entry(ean='', kind=PYTAJ)
    result = import_invoices([line()], entries, [], database)
    assert [question.name for question in result.questions] == ['PF booster [FV/1]']
    assert len(entries) == 2


def test_single_invoice_can_differ_from_the_confirmed_name(database):
    entries = entry()
    entries[NIP, 'pf booster [fv/1]'] = DictionaryEntry(NIP, 'Sklep', 'PF booster [FV/1]', POMIN)
    assert import_invoices([line()], entries, [], database).new_purchases.empty


BOX = '196214000001'
BOX_CONTENTS = Boxes({BOX: ('196214126084', 36)})


def import_by_name(database, lines, purchases=(), entries=None, earlier_prices=None):
    entries = {} if entries is None else entries
    result = import_invoices(lines, entries, list(purchases), database, boxes=BOX_CONTENTS,
                             matcher=NameMatcher(database.names), earlier_prices=earlier_prices)
    return result, entries


def test_sure_name_is_confirmed_listed_and_imported(database):
    bought = line(name='Pokémon TCG: Phantasmal Flames - Booster')
    result, entries = import_by_name(database, [bought])
    assert (entries[bought.key].kind, entries[bought.key].ean) == (TOWAR, '196214126084')
    assert [(e.product, lines) for e, lines in result.confirmed] == [('Phantasmal Flames Booster', [bought])]
    assert list(result.new_purchases['Nazwa']) == ['Phantasmal Flames Booster']


def test_confirmed_name_is_listed_only_once(database):
    _, entries = import_by_name(database, [line(name='Pokémon TCG: Phantasmal Flames - Booster')])
    result, _ = import_by_name(database, [line(name='Pokémon TCG: Phantasmal Flames - Booster')], entries=entries)
    assert not result.confirmed


@pytest.mark.parametrize('kind', [KOSZT, POMIN, TOWAR])
def test_name_does_not_change_earlier_decision(database, kind):
    bought = line(name='Pokémon TCG: Phantasmal Flames - Booster')
    entries = {bought.key: DictionaryEntry(NIP, 'Sklep', bought.name, kind, '820650876202-A', 'Iron Treads Tin')}
    result, _ = import_by_name(database, [bought], entries=entries)
    assert not result.confirmed
    assert (entries[bought.key].kind, entries[bought.key].ean) == (kind, '820650876202-A')


@pytest.mark.parametrize('name, details, reason', [
    ('Phantasmal Flames - Booster - TCG', {'net_total': 5000.0}, 'nietypowa cena'),
    ('Pokemon Phantasmal Flames Booster (36)', {}, 'inna liczba sztuk'),
    ('Phantasmal Flames Booster Box (48)', {'quantity': 1, 'net_total': 700.0}, 'inna liczba sztuk'),
    ('Pokemon Phantasmal Flames Booster', {'gtin': '5060705221150'}, 'nie ma w bazie'),
])
def test_doubtful_sure_name_waits_for_an_answer(database, name, details, reason):
    bought = line(name=name, **details)
    result, entries = import_by_name(database, [bought], earlier_prices={'196214126084': 10.0})
    assert not result.confirmed and result.new_purchases.empty
    assert entries[bought.key].kind == SPRAWDZ and entries[bought.key].ean
    assert reason in entries[bought.key].hint


def test_box_with_matching_piece_count_is_confirmed(database):
    bought = line(name='Pokemon Phantasmal Flames Booster Display (36)', quantity=1, net_total=700.0)
    _, entries = import_by_name(database, [bought])
    assert (entries[bought.key].kind, entries[bought.key].ean) == (TOWAR, BOX)


def test_confirmed_name_keeps_box_from_sheet(database):
    bought = line(name='Pokemon Phantasmal Flames Booster', quantity=36, net_total=700.0)
    box = Purchase(date(2026, 3, 5), BOX, 'Phantasmal Flames Booster Box', 1, 700.0)
    result, entries = import_by_name(database, [bought], [box])
    assert (entries[bought.key].kind, entries[bought.key].ean, entries[bought.key].multiplier) == (TOWAR, BOX, Fraction(1, 36))
    assert result.new_purchases.empty and result.similar_purchases.empty


def test_name_different_from_sheet_suggestion_is_not_confirmed(database):
    bought = line(name='Pokemon Phantasmal Flames Booster')
    for _ in range(2):
        result, entries = import_by_name(database, [bought], [purchase(ean='820650876202-A')])
        assert not result.confirmed and entries[bought.key].kind == SPRAWDZ
        assert entries[bought.key].hint.count('nazwa wygląda na Phantasmal Flames Booster') == 1


def test_similar_name_is_only_suggested(database):
    bought = line(name='Pokemon Phantasmal Flames Booster Charmander')
    result, entries = import_by_name(database, [bought])
    assert not result.confirmed and result.new_purchases.empty
    assert (entries[bought.key].kind, entries[bought.key].ean) == (SPRAWDZ, '196214126084')
    assert entries[bought.key].hint == 'podobna nazwa'


def test_sheet_replaces_suggestion_from_similar_name(database):
    bought = line(name='Pokemon Phantasmal Flames Booster Charmander')
    _, entries = import_by_name(database, [bought])
    _, entries = import_by_name(database, [bought], [purchase(ean='820650876202-A')], entries)
    assert entries[bought.key].ean == '820650876202-A'


def test_ask_every_time_is_never_confirmed_by_name(database):
    bought = line(name='Pokemon Phantasmal Flames Booster')
    entries = {bought.key: DictionaryEntry(NIP, 'Sklep', bought.name, PYTAJ)}
    result, _ = import_by_name(database, [bought], entries=entries)
    assert not result.confirmed and len(result.questions) == 1


TINS = 'Iron Treads / Great Tusk Tin'


def tins(quantity=6, net_total=600.0):
    return line(name=TINS, quantity=quantity, net_total=net_total)


def split_answer(product):
    return {(NIP, f'{TINS} [fv/1]'.lower()): DictionaryEntry(NIP, 'Sklep', f'{TINS} [FV/1]', PODZIAL, product=product)}


def test_mixed_product_is_left_for_the_user(database):
    result, entries = import_by_name(database, [tins()])
    assert [mixed.name for mixed in result.mixed] == [f'{TINS} [FV/1]']
    assert not result.confirmed and not result.questions and result.new_purchases.empty
    [waiting] = entries.values()
    assert (waiting.kind, waiting.ean) == (SPRAWDZ, '') and 'mieszany towar' in waiting.hint


def test_mixed_product_is_divided_by_the_given_quantities(database):
    result, _ = import_by_name(database, [tins()], entries=split_answer('2 × Iron Treads Tin | 4 x Great Tusk Tin'))
    rows = result.new_purchases[['Nazwa', 'Ilość', 'Koszt całkowity netto']].values.tolist()
    assert rows == [['Iron Treads Tin', '2', '200,00 zł'], ['Great Tusk Tin', '4', '400,00 zł']]
    assert not result.mixed


def test_divided_product_is_found_in_the_sheet(database):
    recorded = [purchase('820650876202-A', 2, 100.0), purchase('820650876202-B', 4, 100.0)]
    result, _ = import_by_name(database, [tins()], recorded, split_answer('2 × Iron Treads Tin | 4 × Great Tusk Tin'))
    assert result.new_purchases.empty and result.similar_purchases.empty


def test_division_must_match_the_invoice(database):
    with pytest.raises(ValueError, match='ma 5 szt., a na fakturze jest 6'):
        import_by_name(database, [tins()], entries=split_answer('2 × Iron Treads Tin | 3 × Great Tusk Tin'))


@pytest.mark.parametrize('name, product, error', [
    ('Mix [FV/1]', 'Iron Treads Tin', 'wpisz w kolumnie Produkt'),
    ('Mix [FV/1]', '2 × Nieznany Tin', 'nie ma w bazie'),
    ('Mix', '2 × Iron Treads Tin', 'z numerem faktury'),
])
def test_wrong_division_in_dictionary_is_reported(tmp_path, database, name, product, error):
    path = tmp_path / 'slownik.csv'
    save_dictionary(path, {(NIP, name): DictionaryEntry(NIP, 'Sklep', name, PODZIAL, product=product)})
    with pytest.raises(ValueError, match=error):
        load_dictionary(path, database)


def test_division_survives_saving_the_dictionary(tmp_path, database):
    path, entries = tmp_path / 'slownik.csv', split_answer('2 × Iron Treads Tin | 4 × Great Tusk Tin')
    save_dictionary(path, entries)
    assert load_dictionary(path, database) == entries


def test_shipping_is_divided_evenly_between_pieces(database):
    delivery = line(name='Kurier', quantity=1, net_total=10.0)
    entries = {delivery.key: DictionaryEntry(NIP, 'Sklep', 'Kurier', WYSYLKA)}
    result, _ = import_by_name(database, [
        line(name='Phantasmal Flames Booster', quantity=4, net_total=40.0),
        line(name='Phantasmal Flames Booster Box', quantity=1, net_total=700.0), delivery], entries=entries)
    assert list(result.new_purchases['Cena netto']) == ['12,00 zł', '702,00 zł']


MINI_TINS = Boxes({'DISPLAY': ('MINI', 2)})


def import_mini_tins(database, quantities, seller_kind):
    database.add('MINI', 'Mini Tin Mix')
    database.add('DISPLAY', 'Mini Tin Display')
    lines = [line(name=f'Mini Tin {name}', quantity=quantity, net_total=60.0 * quantity)
             for name, quantity in zip(['Mew', 'Lapras'], quantities)]
    entries = {l.key: DictionaryEntry(NIP, 'Sklep', l.name, TOWAR, 'MINI', 'Mini Tin Mix') for l in lines}
    entries[NIP, '*'] = DictionaryEntry(NIP, 'Sklep', '*', seller_kind)
    result = import_invoices(lines, entries, [], database, boxes=MINI_TINS)
    return result.new_purchases[['Nazwa', 'Ilość', 'Cena netto']].values.tolist()


def test_full_set_of_variants_is_a_sealed_display(database):
    assert import_mini_tins(database, [2, 2], PUDELKA) == [['Mini Tin Display', '2', '120,00 zł']]


def test_incomplete_set_of_variants_stays_loose(database):
    assert import_mini_tins(database, [3, 1], PUDELKA) == [['Mini Tin Mix', '3', '60,00 zł'], ['Mini Tin Mix', '1', '60,00 zł']]


def test_full_set_from_other_sellers_stays_loose(database):
    assert import_mini_tins(database, [2, 2], PACZKI) == [['Mini Tin Mix', '2', '60,00 zł']] * 2


def correction_xml(rows, total, corrected='<DaneFaKorygowanej><NrFaKorygowanej>FV/1</NrFaKorygowanej></DaneFaKorygowanej>'):
    return invoice_xml(rows, kind='KOR', total=total).replace(b'<P_2>FV/1</P_2>', b'<P_2>KOR/1</P_2>' + corrected.encode())


def correction_row(quantity, net_total, before=False, number=1, name='PF booster'):
    return (f'<FaWiersz><NrWierszaFa>{number}</NrWierszaFa><P_7>{name}</P_7><P_8B>{quantity}</P_8B><P_11>{net_total}</P_11>'
            f'<P_12>23</P_12>{"<StanPrzed>1</StanPrzed>" if before else ""}</FaWiersz>')


def after_correction(xml, lines=None, entries=None):
    correction, problems = parse_correction(xml)
    assert not problems
    return apply_corrections(lines or [line()], [correction], entries or {})


@pytest.mark.parametrize('rows, total, expected', [
    (correction_row(10, 100, before=True) + correction_row(4, 40), '-73.80', (4, 40)),
    (correction_row(-6, -60), '-73.80', (4, 40)),
    (correction_row(10, 100, before=True) + correction_row(35, 350), '307.50', (35, 350)),
    (correction_row(25, 250), '307.50', (35, 350)),
    (correction_row(10, -20), '-24.60', (10, 80)),
    (correction_row(1, 5), '6.15', (10, 105)),
    (correction_row(10, 100, before=True) + correction_row(10, 80), '-24.60', (10, 80)),
])
def test_correction_changes_the_original_invoice(rows, total, expected):
    [corrected], returned, problems = after_correction(correction_xml(rows, total))
    assert (corrected.quantity, corrected.net_total) == pytest.approx(expected)
    assert (corrected.invoice, corrected.corrected_by) == ('FV/1', 'KOR/1')
    assert not returned and not problems


@pytest.mark.parametrize('rows', [
    correction_row(-10, -100), correction_row(10, 100, before=True) + correction_row(0, 0)])
def test_fully_returned_line_disappears(rows):
    original = line()
    lines, returned, problems = after_correction(correction_xml(rows, '-123.00'), [original])
    assert (lines, returned, problems) == ([], [original], [])


def test_correction_with_each_piece_in_its_own_row():
    rows = ''.join(correction_row(1, 10, before=True, number=n) + correction_row(0, 0, number=n) for n in range(9))
    [corrected], _, _ = after_correction(correction_xml(rows, '-110.70'))
    assert (corrected.quantity, corrected.net_total) == pytest.approx((1, 10))


def test_correction_of_the_name_changes_nothing():
    rows = correction_row(10, 100, before=True) + correction_row(10, 100, name='Inna nazwa')
    [corrected], returned, problems = after_correction(correction_xml(rows, '0'))
    assert (corrected.name, corrected.quantity, corrected.net_total) == ('PF booster', 10, 100)
    assert not returned and not problems


def test_correction_without_rows_and_amount_is_ignored():
    assert parse_correction(correction_xml('', '0.00')) == (None, [])


@pytest.mark.parametrize('xml', [
    correction_xml('', '-10.00'),
    correction_xml(correction_row(-6, -60), '-10.00'),
    correction_xml(correction_row(-6, -60), '-73.80', corrected=''),
    correction_xml(correction_row(-6, -60), '-73.80').replace(b'PLN', b'EUR'),
])
def test_unclear_correction_is_checked_by_hand(xml):
    correction, [problem] = parse_correction(xml)
    assert correction is None and 'typu KOR' in problem


@pytest.mark.parametrize('lines', [[line(name='Inny produkt')], [line(quantity=2, net_total=20)]])
def test_correction_that_does_not_fit_changes_nothing(lines):
    correction, _ = parse_correction(correction_xml(correction_row(-6, -60), '-73.80'))
    after, returned, [problem] = apply_corrections(lines, [correction], {})
    assert after == lines and not returned
    assert 'nie pasuje do pobranej faktury' in problem


def test_correction_of_a_cost_is_a_separate_cost(database):
    entries = {(NIP, '*'): DictionaryEntry(NIP, 'Kurier', '*', KOSZT, product='Wysyłki')}
    lines, returned, _ = after_correction(correction_xml(correction_row(1, -8.4), '-10.33'), entries=entries)
    result = import_invoices(lines, entries, [], database)
    assert [(c.net_total, c.description) for c in result.new_costs] == [(100, 'Kurier, FV/1'), (-8.4, 'Kurier, KOR/1')]
    assert not returned


def test_purchase_with_corrected_quantity_is_found_in_the_sheet(database):
    purchases = [purchase(quantity=4)]
    lines, _, _ = after_correction(correction_xml(correction_row(-6, -60), '-73.80'))
    result = import_invoices(lines, entry(), purchases, database)
    assert not purchases and result.new_purchases.empty and result.similar_purchases.empty


def test_uncorrected_purchase_is_listed_with_the_correction_number(database):
    lines, _, _ = after_correction(correction_xml(correction_row(-6, -60), '-73.80'))
    result = import_invoices(lines, entry(), [purchase(quantity=10)], database)
    assert list(result.similar_purchases['Faktura']) == ['Sklep, FV/1, korekta KOR/1']


def test_returned_purchase_still_in_the_sheet_is_reported():
    assert returned_in_sheet([line()], entry(), [purchase()], Boxes())
    assert not returned_in_sheet([line()], entry(), [purchase(quantity=4)], Boxes())


@pytest.mark.parametrize('row_rate, invoice_rate, net_total', [
    ('<KursWaluty>4.407000</KursWaluty>', '', 44.07),
    ('', '<KursWalutyZ>4.3180</KursWalutyZ>', 43.18),
    ('<KursWaluty>4.5</KursWaluty>', '<KursWalutyZ>4.0</KursWalutyZ>', 45.0),
])
def test_foreign_currency_is_converted_with_the_rate_from_the_invoice(row_rate, invoice_rate, net_total):
    row = ROW.format(f'<P_11A>12.30</P_11A><P_12>23</P_12>{row_rate}')
    xml = invoice_xml(row, currency='EUR', total='12.30')
    [parsed], problems = parse_invoice(xml.replace(b'<RodzajFaktury>', invoice_rate.encode() + b'<RodzajFaktury>'))
    assert not problems
    assert parsed.net_total == pytest.approx(net_total)


def test_discount_in_foreign_currency_is_converted_too():
    rows = ROW.format('<P_11>20</P_11><KursWaluty>4</KursWaluty>')
    rows += '<FaWiersz><P_7>Rabat</P_7><P_8B>1</P_8B><P_11>-5</P_11><KursWaluty>4</KursWaluty></FaWiersz>'
    [parsed], problems = parse_invoice(invoice_xml(rows, currency='EUR', total='15.00'))
    assert parsed.net_total == pytest.approx(60) and not problems


def test_correction_in_foreign_currency_uses_the_rate():
    row = correction_row(-6, -15).replace('</FaWiersz>', '<KursWaluty>4</KursWaluty></FaWiersz>')
    [corrected], _, problems = after_correction(correction_xml(row, '-18.45').replace(b'PLN', b'EUR'))
    assert (corrected.quantity, corrected.net_total) == pytest.approx((4, 40)) and not problems


@pytest.mark.parametrize('index, gtin', [
    ('196214152281', '196214152281'), ('196214152282', ''), ('10-10410-108', ''), ('2028878', '')])
def test_ean_can_be_in_the_shop_code_field(index, gtin):
    [parsed], _ = parse_invoice(invoice_xml(
        f'<FaWiersz><P_7>Blister</P_7><Indeks>{index}</Indeks><P_8B>1</P_8B><P_11>100</P_11><P_12>23</P_12></FaWiersz>'))
    assert parsed.gtin == gtin


def test_is_ean():
    assert is_ean('0196214126084') and is_ean('196214126084') and is_ean('5702017824291')
    assert not is_ean('5702017824292') and not is_ean('00000000') and not is_ean('')


@pytest.mark.parametrize('name, is_shipping', [
    ('Usługa dostawy - Usługa dostawy', True), ('Opłata za wysyłkę. FV 600-900 zł.', True), ('Dostawa (21.0)', True),
    ('Usługi transportu kolejowego Bilet Nr: WH1', False), ('Usługa rachunkowa', False)])
def test_shipping_is_recognised_by_name(database, name, is_shipping):
    delivery = line(name=name)
    _, entries = import_by_name(database, [delivery])
    assert (entries[delivery.key].kind == WYSYLKA) == is_shipping
