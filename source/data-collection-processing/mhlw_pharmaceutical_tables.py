"""Identify and normalize the public MHLW 00450151 aggregate valuation tables."""
from decimal import Decimal
import re
import unicodedata


def compact(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(value or '')))


def monthly_role(title):
    """Use the native table label and allow the provider's published typo."""
    title = compact(title)
    if re.search(r'参考事項|調査の概要', title):
        return 'notes'
    if '都道府県別医薬品生産' in title:
        return 'prefecture'
    if re.search(r'医薬品薬効分類別用途区(?:分)?別生産', title):
        return 'production'
    if re.search(r'医薬品薬効分類別用途区(?:分)?別出荷', title):
        return 'shipments_stocks'
    return None


def source_format(display_label):
    """A file labelled CSV stays CSV even when no suffix appears in its URL."""
    return {'EXCEL': 'xlsx', 'PDF': 'pdf', 'CSV': 'csv'}.get(compact(display_label).upper())


def amount(cell):
    if isinstance(cell, bool):
        return None
    c = unicodedata.normalize('NFKC', str(cell if cell is not None else '')).strip().replace(',', '')
    if not re.fullmatch(r'-?\d+(?:\.\d+)?', c):
        return None
    v = Decimal(c)
    return int(v) if v == v.to_integral_value() else float(v)


def series_version(period):
    return 'redesigned_2019_onward' if period[:4] >= '2019' else 'legacy_through_2018'


def category_columns(rows, role):
    """Map the national total columns using the printed native headers."""
    ceiling = next((i for i, r in enumerate(rows) if any(compact(c) == '総数' for c in r)), len(rows))
    front = rows[:min(ceiling, 18)]
    head = [[compact(c) for c in r] for r in front]
    lcol = [x.index('薬効分類') for x in head if '薬効分類' in x]
    if not lcol:
        return None
    label = lcol[0]
    # The annual 2016 printable versions repeat the category header on the
    # right-hand continuation. Only the first national label is the row axis.
    if role == 'production':
        prod = [i for r in head for i, c in enumerate(r) if c == '生産']
        imports = [i for r in head for i, c in enumerate(r) if c.startswith('輸入品')]
        if not prod or not imports:
            return None
        return label, {'production': min(prod), 'finished_imports': min(imports)}
    if role == 'shipments_stocks':
        shipments = [i for r in head for i, c in enumerate(r) if c == '出荷']
        stocks = [i for r in head for i, c in enumerate(r) if re.fullmatch(r'(?:12)?月末在庫|在庫', c)]
        if not shipments or not stocks:
            return None
        return label, {'shipments': min(shipments), 'end_period_stocks': min(stocks)}
    return None
