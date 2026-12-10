"""Bounded, source-located table extraction for the v1.1 runner."""
import io
import math
import re

from metadata_profile_native import cell

VERSION = 'metadata-tables@1.1.0'
UNIT = r'%|GW|MW|kW|GWh|MWh|kWh|USD|EUR|kg|km|mm|m|t|°C'
NUMBER = re.compile(rf'^(?P<number>[+−-]?\d+(?:[.,]\d+)?)\s*(?P<unit>{UNIT})?$')


def numeric(text, decimal_mark='.'):
    if isinstance(text, bool):
        return None, None
    if isinstance(text, (float, int)):
        return (text, None) if math.isfinite(text) else (None, None)
    match = NUMBER.fullmatch(str(text).strip())
    if not match:
        return None, None
    value = match['number'].replace('−', '-')
    if (',' in value or '.' in value) and decimal_mark not in value:
        return None, None
    parsed = float(value.replace(decimal_mark, '.')) if decimal_mark in value else int(value)
    return (parsed, match['unit']) if math.isfinite(parsed) else (None, None)


def as_text(value):
    return ' '.join(str(value).split()) if value is not None else None


def html_grid(raw, spec):
    from lxml import html
    root = html.fromstring(raw)
    tree = root.getroottree()
    for table in root.xpath(spec.get('table_xpath', '//article//table | //main//table')):
        if table.tag.lower() != 'table' or table.xpath('.//table | .//*[@rowspan or @colspan]'):
            continue
        tr = table.xpath('./tr | ./thead/tr | ./tbody/tr | ./tfoot/tr')
        if not tr or not tr[0].xpath('./th'):
            continue
        grid = [[(as_text(td.text_content()), dict(path=tree.getpath(td))) for td in row.xpath('./th|./td')]
                for row in tr[:201]]
        if len(grid) < 2 or len(tr) > 201:
            continue
        caption = table.xpath('./caption')
        yield grid, 'html_table', dict(path=tree.getpath(table)), as_text(caption[0].text_content()) if caption else None


def xlsx_grid(raw, spec):
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
    try:
        sheet = book[spec['sheet']] if 'sheet' in spec else book.worksheets[0]
        if (sheet.max_column or 0) > 80 or (sheet.max_row or 0) > 201:
            return
        grid = [[(c.value, dict(sheet=sheet.title, cell=c.coordinate)) if c.value is not None else (None, {})
                 for c in row] for row in sheet.iter_rows()]
        if len(grid) > 1:
            yield grid, 'workbook_table', dict(sheet=sheet.title), sheet.title
    finally:
        book.close()


def pdf_grid(raw, spec):
    import pdfplumber
    settings = spec.get('pdf_tables', {})
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        pages = settings.get('pages', list(range(1, min(20, len(pdf.pages))+1)))
        for i in pages[:20]:
            if not 1 <= i <= len(pdf.pages):
                raise ValueError('pdf table page outside document')
            page = pdf.pages[i-1]
            if ranked := settings.get('ranked_capacity'):
                # A governed, source-specific rule, pinned to the printed table title.
                if ranked['title'] not in ' '.join((page.extract_text() or '').split()):
                    continue
                pattern = re.compile(r'^(\d+)\s+(.+?)\s+(\d+(?:[.,]\d+)?\s+GW)\s+(\d+(?:[.,]\d+)?\s+GW)$')
                grid = [[(name,{}) for name in ('Rank','Country','Annual installed capacity (GW)',
                                                 'Cumulative installed capacity (GW)')]]
                for line in page.extract_text_lines():
                    match = pattern.fullmatch(' '.join(line['text'].split()))
                    if not match:
                        continue
                    chars = line['chars']
                    flat = ''.join(c['text'] for c in chars if not c['text'].isspace())
                    offsets = [c for c in chars if not c['text'].isspace()]
                    row = []
                    cursor = 0
                    for value in match.groups():
                        needle = ''.join(value.split())
                        start = flat.find(needle, cursor)
                        if start < 0:
                            row = []
                            break
                        cursor = start+len(needle)
                        selected = offsets[start:cursor]
                        bbox = [min(c['x0'] for c in selected), min(c['top'] for c in selected),
                                max(c['x1'] for c in selected), max(c['bottom'] for c in selected)]
                        row.append((value,dict(page=i,bbox=bbox)))
                    if row:
                        grid.append(row)
                if len(grid) > 1:
                    yield grid, 'pdf_table_cell', dict(page=i, extraction='reviewed_layout_rule', rows_complete=False), ranked['title']
                continue
            for n, table in enumerate(page.find_tables()[:20], 1):
                rows = table.extract()
                if not 2 <= len(rows) <= 200 or not 2 <= len(rows[0]) <= 30:
                    continue
                if len({len(r) for r in rows}) != 1 or any(not as_text(v) for v in rows[0]):
                    continue
                grid = [[(as_text(value), dict(page=i, table=n, bbox=list(box))) if box else (None, {})
                         for value, box in zip(row, geometry.cells, strict=True)]
                        for row, geometry in zip(rows, table.rows, strict=True)]
                yield grid, 'pdf_table_cell', dict(page=i, table=n, bbox=list(table.bbox)), None


def extract_tables(env, raw, fmt, spec, stable):
    extractor = {'html':html_grid,'pdf':pdf_grid,'xlsx':xlsx_grid}.get(fmt)
    if not extractor:
        return [], [], 'not_applicable', 'not_a_supported_tabular_format'
    result, all_eids, uncertain = [], [], False
    try:
        for grid, kind, loc, title in extractor(raw, spec):
            heads = [as_text(item[0]) for item in grid[0]]
            if not heads or len(set(heads)) != len(heads) or None in heads or len(heads) > 80:
                continue
            eid = env.evidence(cell(None, kind, **loc))
            table_id = stable('table', env.out['observation_version_id'], eid)
            # A visually guessed PDF grid stays a candidate, not a verified source cell mapping.
            reviewed = fmt != 'pdf' or loc.get('extraction') == 'reviewed_layout_rule'
            if loc.get('rows_complete') is False:
                uncertain = True
            cells, observed = [], set()
            for row_offset, row in enumerate(grid[1:], 2):
                if len(row) != len(heads):
                    uncertain = True
                    continue
                for col, (raw_value, address) in enumerate(row, 1):
                    if raw_value is None or raw_value == '':
                        continue
                    value, inline_unit = numeric(raw_value, spec.get('table_decimal_mark', '.'))
                    unit_match = re.search(rf'\(({UNIT})\)$', heads[col-1])
                    header_unit = unit_match[1] if unit_match else None
                    unit = inline_unit or header_unit
                    if inline_unit and header_unit and inline_unit != header_unit:
                        unit = None
                        uncertain = True
                    if value is not None:
                        observed.add(col)
                    ceid = env.evidence(cell(None, kind, **{**loc, **address, 'row':row_offset, 'column':col}))
                    if not isinstance(raw_value, (float, int, str, bool)):
                        raw_value = str(raw_value)
                    cells.append(dict(row=row_offset,column=col,raw_value=raw_value, numeric_value=value,
                                      unit=unit,header=heads[col-1],evidence_id=ceid))
            if not observed:
                continue
            note = spec.get('table_methodology_quote')
            methodology, note_eid = None, None
            if note:
                hits = [p for p in spec.get('_admitted_prose', ()) if p[0].count(note) == 1]
                if len(hits) == 1:
                    text, locator, address = hits[0]
                    offset = text.index(note)
                    note_eid = env.evidence(cell(None, locator, **{**address,'extracted_char_start':offset,
                                                                  'extracted_char_end':offset+len(note)}))
                    methodology = dict(methodology_id=stable('methodology', note_eid), name=None,
                                       description=note, evidence_id=note_eid)
            # Summaries describe the data, never sum mixed or overlapping columns.
            summary = dict(metrics=[heads[c-1] for c in sorted(observed)], grouping_keys=[],
                           time_window=None, sample_size=len({c['row'] for c in cells if c['numeric_value'] is not None}),
                           description='Numeric columns identified from source headings', aggregates=[])
            result.append(dict(table_id=table_id,title=title,data_kind='numeric_table',headings=heads,dimensions=[],
                               footnotes=[],row_count=len(grid)-1 if loc.get('rows_complete',True) else None,
                               extracted_row_count=len(grid)-1,cells=cells,methodology_id=(
                                   methodology['methodology_id'] if methodology else None),methodology=methodology,
                               summary=summary,evidence_id=eid,extraction_status=(
                                   'source_coordinates' if reviewed else 'layout_candidate')))
            all_eids.extend([eid,*[c['evidence_id'] for c in cells], *([note_eid] if note_eid else [])])
            if len(result) >= 20:
                uncertain = True
                break
    except (ImportError, ValueError, OSError, RuntimeError, KeyError) as exc:
        return [], [], 'failed', 'table_extraction_' + type(exc).__name__
    if uncertain:
        env.out['coverage_flags'].append('partial_table_coverage')
    if not result:
        return [], [], 'missing', 'no_supported_numeric_table'
    return result, list(dict.fromkeys(all_eids)), 'deterministically_derived', None
