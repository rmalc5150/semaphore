"""Bounded native readers for the metadata v1.1 sandbox. No remote access."""
import csv
import io
import json
import os
import re
import zipfile
from pathlib import PurePosixPath

_limit = int(os.environ.get('OPTIMA_SANDBOX_ORIGINAL_MIB','8'))
if not 8 <= _limit <= 64:
    raise ValueError('sandbox originals budget must be 8–64 MiB')
MAX_BYTES = _limit * 1024 * 1024
MAX_ITEMS = 2000


class Blocked(ValueError):
    pass


def detect(raw):
    s = raw.lstrip()
    if raw.startswith(b'PK\x03\x04'):
        return 'zip'
    if raw.startswith(b'\x1f\x8b'):
        return 'gzip'
    if raw.startswith(b'%PDF-'):
        return 'pdf'
    if raw.startswith(b'WARC/'):
        return 'warc'
    if raw.startswith(b'<SEC-DOCUMENT>'):
        return 'sec_submission'
    if re.match(rb'<(?:!doctype html|html\b)', s, re.I):
        return 'html'
    if s.startswith(b'<'):
        return 'xml'
    if s.startswith((b'{', b'[')):
        return 'json'
    if b'\0' not in raw and re.search(rb'[,\t;]', raw.splitlines()[0] if raw else b''):
        return 'delimited'
    return 'unsupported'


def cell(value, locator_type, **locator):
    return (value, locator_type, locator)


def xml_read(raw):
    from lxml import etree
    root = etree.fromstring(raw, parser=etree.XMLParser(resolve_entities=False, no_network=True, recover=False))
    tree = root.getroottree()
    if tree.docinfo.doctype and tree.docinfo.internalDTD and list(tree.docinfo.internalDTD.iterentities()):
        raise Blocked('unsupported_xml_entity_declarations')
    fields = {}
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        path = tree.getelementpath(node)
        for attr, value in node.attrib.items():
            fields[f'{path}/@{attr}'] = cell(value, 'xml_path', path=path, attribute=attr)
        if node.text and node.text.strip():
            fields[f'{path}/text()'] = cell(node.text.strip(), 'xml_path', path=path)
    return root, fields


def json_read(raw):
    def reject(value):
        raise ValueError(f'nonfinite JSON value {value}')
    def pairs(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError('duplicate JSON key')
        return result
    data = json.loads(raw, parse_constant=reject, object_pairs_hook=pairs)
    fields = {}
    def visit(item, path):
        fields[path] = cell(item, 'json_pointer', path=path)
        if isinstance(item, dict):
            for k, v in item.items():
                visit(v, f'{path}/' + k.replace('~', '~0').replace('/', '~1'))
        elif isinstance(item, list):
            for i, v in enumerate(item):
                visit(v, f'{path}/{i}')
    visit(data, '')
    return data, fields


def archive_kind(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return 'xlsx' if '[Content_Types].xml' in z.namelist() and 'xl/workbook.xml' in z.namelist() else 'zip'


def pdfium_read(raw, requested):
    from pypdfium2 import PdfDocument, PdfiumError
    try:
        doc=PdfDocument(raw)
    except PdfiumError as exc:
        raise ValueError('PDFium could not open the original') from exc
    try:
        count=len(doc)
        if count>MAX_ITEMS and not (isinstance(requested,int) and 1<=requested<=10 and count<=12000):
            raise Blocked('item_budget_exceeded')
        if not isinstance(requested,int) or requested<1:
            raise ValueError('invalid PDF text page budget')
        origin={'text_backend':'pypdfium2'}
        fields={'page_count':cell(count,'pdf_document',path='pages',**origin),
                '@pdf_text_engine':cell('pypdfium2','pdf_document',path='pages',**origin)}
        if title:=doc.get_metadata_dict().get('Title'):
            fields['title']=cell(title,'pdf_document',path='/Title',**origin)
        text=[]
        for index in range(min(count,requested)):
            page=doc[index]
            try:
                textpage=page.get_textpage()
                try:
                    value=textpage.get_text_bounded().strip()
                    if value:
                        text.append(cell(value,'pdf_page',page=index+1,**origin))
                finally:
                    textpage.close()
            finally:
                page.close()
        return fields,text
    finally:
        doc.close()


def read(fmt, raw, spec):
    fields, text = {}, []
    if fmt == 'json':
        data, fields = json_read(raw)
        pointer = spec.get('text_pointer')
        if pointer is not None:
            item = fields.get(pointer)
            if not item or not isinstance(item[0], str):
                raise Blocked('unreadable_text_pointer')
            text = [item]
    elif fmt == 'xml':
        from lxml import etree
        root, fields = xml_read(raw)
        kind = etree.QName(root).localname
        if declared := root.get('{http://www.w3.org/XML/1998/namespace}lang'):
            fields['lang'] = cell(declared, 'xml_path', path='.', attribute='xml:lang')
        if spec.get('xml_root') and kind != spec['xml_root']:
            raise Blocked('native_record_kind_mismatch')
        if kind == 'article':
            bodies = root.xpath('./*[local-name()="body"]')
            for body in bodies:
                text.append(cell(' '.join(' '.join(body.itertext()).split()), 'xml_path',
                                 path=root.getroottree().getelementpath(body)))
    elif fmt == 'html':
        from lxml import html
        root = html.fromstring(raw)
        tree = root.getroottree()
        for node in root.xpath('//title | //h1 | //meta[@name or @property] | //link[@rel="canonical"]'):
            key = (node.get('name') or node.get('property') or ('canonical' if node.tag == 'link' else node.tag)).lower()
            value = node.get('content') or node.get('href') or ' '.join(node.text_content().split())
            if value:
                fields.setdefault(key, cell(value, 'html_path', path=tree.getpath(node)))
        matches = root.xpath(spec.get('content_xpath', '//article | //main'))
        if not matches and spec.get('allow_body_text'):
            matches = root.xpath('//body')
        if spec.get('read_multiple_content_regions'):
            match_set=set(matches)
            matches=[node for node in matches if not any(parent in match_set for parent in node.iterancestors())][:10]
        else:
            matches=matches[:1]
        for node in matches:
            path = tree.getpath(node)
            for child in node.xpath('.//script | .//style | .//nav | .//footer | .//noscript'):
                child.drop_tree()
            if value := ' '.join(node.text_content().split()):
                text.append(cell(value, 'html_path', path=path))
        if root.get('lang'):
            fields['lang'] = cell(root.get('lang'), 'html_path', path='/html/@lang')
    elif fmt == 'pdf':
        if spec.get('pdfium_text_pages') and spec.get('max_pdf_text_pages'):
            try:
                from pypdfium2 import PdfiumError
            except ImportError:
                pass
            else:
                try:
                    return pdfium_read(raw,spec['max_pdf_text_pages'])
                except Blocked:
                    raise
                except (ValueError,PdfiumError):
                    pass  # Retry with the baseline reader before declaring the PDF unreadable.
        from pypdf import PdfReader
        doc = PdfReader(io.BytesIO(raw))
        page_count=len(doc.pages)
        requested=spec.get('max_pdf_text_pages')
        # The full original remains checksum-verified. Only a small declared
        # page window may be opened on especially long PDFs in sandbox replay.
        if page_count>MAX_ITEMS and not (isinstance(requested,int) and 1<=requested<=10 and page_count<=12000):
            raise Blocked('item_budget_exceeded')
        fields['page_count'] = cell(page_count, 'pdf_document', path='pages')
        if doc.metadata and doc.metadata.title:
            fields['title'] = cell(doc.metadata.title, 'pdf_document', path='/Title')
        cap=spec.get('max_pdf_text_pages',len(doc.pages))
        if not isinstance(cap,int) or cap<1:
            raise ValueError('invalid PDF text page budget')
        text = [cell(value, 'pdf_page', page=i) for i, page in enumerate(doc.pages[:cap], 1)
                if (value := (page.extract_text() or '').strip())]
    elif fmt == 'delimited':
        decoded = raw.decode(spec.get('encoding', 'utf-8-sig'))
        delimiter = spec.get('delimiter') or csv.Sniffer().sniff(decoded[:8192], delimiters=',\t;').delimiter
        rows = csv.reader(io.StringIO(decoded, newline=''), delimiter=delimiter, strict=True)
        header = next(rows)
        if not header or len(set(header)) != len(header):
            raise Blocked('ambiguous_delimited_headers')
        index = spec.get('logical_row_number', 2)
        if not 2 <= index <= MAX_ITEMS + 1:
            raise Blocked('item_budget_exceeded')
        for i, values in enumerate(rows, 2):
            if i == index:
                if len(values) != len(header):
                    raise Blocked('unreadable_delimited_row')
                fields.update({key: cell(value, 'delimited_cell', row=i, column=col)
                               for col, (key, value) in enumerate(zip(header, values), 1)})
                break
        else:
            raise Blocked('native_record_not_found')
        fields.update({f'@{key}': cell(value, 'delimited_record', row=index)
                       for key, value in dict(delimiter=delimiter, column_names=header,
                                              header_row=1, logical_row_number=index).items()})
    elif fmt == 'xlsx':
        import openpyxl
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            expanded_limit = max(MAX_BYTES, 128*1024*1024) if spec.get('eia_bound_workbook') else MAX_BYTES
            if sum(i.file_size for i in z.infolist()) > expanded_limit:
                raise Blocked('expanded_archive_budget_exceeded')
        book = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True, keep_links=False)
        try:
            sheet = book[spec['sheet']] if 'sheet' in spec else book.worksheets[0]
            if spec.get('eia_bound_workbook'):
                ctx=spec.get('record_context') or {}
                expected=ctx.get('values') or {}
                identity={int(k.split(':',1)[0]):str(v).strip() for k,v in expected.items()
                          if k.partition(':')[2] in {'Plant ID','Generator ID','Entity ID'}}
                names={int(k.split(':',1)[0]):k.partition(':')[2] for k in expected if
                       k.partition(':')[2] in {'Plant ID','Generator ID','Entity ID'}}
                if len(identity)!=3 or max(identity)>79:
                    raise Blocked('committed_workbook_identity_missing')
                header=None
                matches=[]
                for i,r in enumerate(sheet.iter_rows(max_col=80),1):
                    if i>75000:
                        raise Blocked('bound_workbook_row_scan_budget')
                    if header is None:
                        if i>20:
                            raise Blocked('native_table_header_not_found')
                        if all(str(r[j].value or '').strip()==name for j,name in names.items()):
                            header=i
                        continue
                    if all(str(r[j].value or '').strip()==v for j,v in identity.items()):
                        matches.append((i,r))
                        if len(matches)>1:
                            break
                if len(matches)!=1:
                    raise Blocked('missing_or_ambiguous_native_record')
                row,selected=matches[0]
                if any(v is None for v in (row,selected)):
                    raise Blocked('native_record_not_found')
            else:
                row = spec.get('row', 2)
                if not 1 <= row <= MAX_ITEMS or (sheet.max_column or 0) > MAX_ITEMS:
                    raise Blocked('item_budget_exceeded')
                selected = next(sheet.iter_rows(min_row=row, max_row=row), ())
            fields = {c.coordinate: cell(c.value, 'workbook_cell', sheet=sheet.title, cell=c.coordinate)
                      for c in selected if c.value is not None}
            if spec.get('eia_bound_workbook'):
                fields['@native_row_key']=cell('|'.join(identity[j] for j in sorted(identity)),
                    'workbook_record',sheet=sheet.title,row=row,columns=[j+1 for j in sorted(identity)])
                # Match header positions by native path. Published payload values
                # are used only for binding, never as output measurements.
                headers=next(sheet.iter_rows(min_row=header,max_row=header,max_col=80,values_only=True))
                for h,c in zip(headers,selected):
                    if isinstance(h,str) and h in ('Nameplate Capacity (MW)','Net Summer Capacity (MW)',
                              'Net Winter Capacity (MW)') and c.value is not None:
                        fields['@eia:'+h]=cell(c.value,'workbook_cell',sheet=sheet.title,cell=c.coordinate)
            fields['@sheet_name'] = cell(sheet.title, 'workbook_sheet', sheet=sheet.title)
            fields['@sheet_index'] = cell(book.index(sheet), 'workbook_sheet', sheet=sheet.title)
            fields['@cell_refs'] = cell([c for c in fields if not c.startswith('@')], 'workbook_row',
                                       sheet=sheet.title, row=row)
        finally:
            book.close()
    elif fmt == 'sec_submission':
        from metadata_engine.sec_documents import validate_submission
        expected = spec.get('submission_identity', {})
        if set(expected) != {'accession', 'ciks', 'form'}:
            raise Blocked('missing_committed_submission_identity')
        result = validate_submission(raw, expected['accession'], expected['ciks'], expected['form'])
        end = raw.index(b'</SEC-HEADER>')
        header = raw[:end].decode('ascii', 'replace')
        keys = {'accession_number':'ACCESSION NUMBER', 'cik':'CENTRAL INDEX KEY',
                'form_type':'CONFORMED SUBMISSION TYPE', 'filed_on':'FILED AS OF DATE',
                'report_period_end':'CONFORMED PERIOD OF REPORT'}
        for key, label in keys.items():
            if m := re.search(rf'{label}:[ \t]*([^\r\n]+)', header):
                value = m[1].strip()
                if key in ('filed_on','report_period_end') and re.fullmatch(r'\d{8}', value):
                    value = f'{value[:4]}-{value[4:6]}-{value[6:]}'
                fields[key] = cell(value, 'sec_header', key=label)
        fields['exhibit_types'] = cell([d['type'] for d in result['documents'] if d['type'].startswith('EX-')],
                                       'sec_document_index', path='DOCUMENT')
        from lxml import html
        for doc in result['documents']:
            start, stop = doc['byte_start'], doc['byte_end']
            data = re.search(rb'<TEXT>(.*?)</TEXT>', raw[start:stop], re.S)[1]
            value = ' '.join(html.fromstring(data).text_content().split())
            if value:
                text.append(cell(value, 'sec_document_bytes', start=start, end=stop, filename=doc['filename']))
    elif fmt == 'warc':
        header, sep, tail = raw.partition(b'\r\n\r\n')
        if not sep:
            raise Blocked('unreadable_warc_header')
        mapping = {'WARC-Record-ID':'archive_record_id','WARC-Type':'capture_type',
                   'WARC-Date':'captured_at','WARC-Target-URI':'target_uri','WARC-Payload-Digest':'content_digest',
                   'Content-Length':'payload_size'}
        headers = dict(line.decode().split(':', 1) for line in header.split(b'\r\n')[1:])
        length = int(headers['Content-Length'].strip())
        if length < 0 or length > len(tail):
            raise Blocked('incomplete_warc_record')
        if tail[length:].strip():
            raise Blocked('multiple_warc_records_require_native_splitting')
        for k, name in mapping.items():
            if k in headers:
                fields[name] = cell(length if name == 'payload_size' else headers[k].strip(), 'warc_header', key=k)
        fields['payload_offset'] = cell(len(header) + len(sep), 'warc_record', path='payload')
    else:
        raise Blocked('unsupported_format')
    return fields, text


def zip_members(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = [item for item in archive.infolist() if not item.is_dir()]
        if len(entries) > MAX_ITEMS or sum(i.file_size for i in entries) > MAX_BYTES:
            raise Blocked('expanded_archive_budget_exceeded')
        counts = {name: archive.namelist().count(name) for name in set(archive.namelist())}
        for item in entries:
            name = item.filename
            path = PurePosixPath(name)
            bad = path.is_absolute() or '..' in path.parts or '\\' in name or ':' in name or counts[name] > 1
            bad = bad or ((item.external_attr >> 16) & 0o170000) == 0o120000
            if bad or item.flag_bits & 1:
                yield name, None, 'unsafe_or_ambiguous_member'
            else:
                yield name, archive.read(item), None

def zip_manifest(raw):
    """Read the central directory only. Do not turn listed members into verified data."""
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries=[i for i in archive.infolist() if not i.is_dir()]
        if len(entries)>MAX_ITEMS:
            raise Blocked('archive_member_count_budget')
        counts={n:archive.namelist().count(n) for n in set(archive.namelist())}
        for item in entries:
            path=PurePosixPath(item.filename)
            bad=(path.is_absolute() or '..' in path.parts or chr(92) in item.filename or ':' in item.filename
                 or counts[item.filename]>1 or (item.external_attr >> 16) & 0o170000 == 0o120000
                 or item.flag_bits & 1)
            yield item.filename,item.file_size,'unsafe_or_ambiguous_member' if bad else None
