"""Identify exact Brazilian registrants in existing CVM DFP release packages."""
from collections import defaultdict
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import sys
from zipfile import ZipFile
from issuer_annual_archive_worker import BOARD,WORKER,BR,obj,event,write_jsonl,write_csv

def name_key(n):
    import unicodedata
    n=''.join(c for c in unicodedata.normalize('NFKD',n or '').casefold() if not unicodedata.combining(c))
    n=re.sub(r'\s+(?:s\s*[./]?\s*a\.?|sociedade anonima)$','',n).strip()
    return ''.join(c for c in n if c.isalnum())

def run(out):
    targets=obj((out/'targets.json').read_text()); refs=obj((out/'cvm-manifest.json').read_text(),[])
    aliases=defaultdict(set)
    for uid,t in targets.items():
        if BR not in t['routes']:continue
        for n in t['aliases']:
            nn=name_key(n)
            if len(nn)>=8:aliases[nn].add(uid)
    matches=defaultdict(list)
    for r in refs:
        path=out/('cvm-'+r['sha256'])
        if hashlib.sha256(path.read_bytes()).hexdigest()!=r['sha256']:raise ValueError('CVM archive checksum mismatch')
        with ZipFile(path) as z:
            for member in z.infolist():
                if not re.fullmatch(r'dfp_cia_aberta_\d{4}\.csv',member.filename) or member.file_size>100*1024*1024:continue
                with z.open(member) as raw, io.TextIOWrapper(raw,encoding='latin-1',newline='') as f:
                    for i,row in enumerate(csv.DictReader(f,delimiter=';'),2):
                        uid=aliases[name_key(row.get('DENOM_CIA',''))]
                        if len(uid)!=1:continue
                        if not row.get('CD_CVM') or not row.get('CNPJ_CIA'):continue
                        uid=next(iter(uid))
                        matches[uid].append({'issuer_uuid':uid,'issuer_name':targets[uid]['name'],'native_issuer_id':row['CD_CVM'],
                            'cnpj':row['CNPJ_CIA'],'issuer_legal_name':row['DENOM_CIA'],'archived_filing_id':row.get('ID_DOC'),
                            'period_end':event(row.get('DT_REFER')),'filing_date':event(row.get('DT_RECEB')),'version':row.get('VERSAO'),
                            'locator':{'type':'zip_csv_row','archive_member':member.filename,'row':i},
                            'original_uri':r['uri'],'original_sha256':r['sha256'],'source_url':r['source_url'],
                            'method':'cvm_exact_unique_legal_name_with_brazil_listing',
                            'status':'cvm_identity_and_filing_index_match'})
    outrows=[]
    for uid,rs in matches.items():
        if len({r['cnpj'] for r in rs})!=1:continue
        outrows.append(max(rs,key=lambda r:(r['period_end'] or '',r['filing_date'] or '',r['version'] or '')))
    write_jsonl(out/'cvm-issuer-matches.jsonl',outrows)
    write_csv(out/'cvm-issuer-matches.csv',outrows,'issuer_uuid issuer_name native_issuer_id cnpj issuer_legal_name archived_filing_id period_end filing_date original_uri status'.split())
    print(json.dumps({'cvm_release_packages':len(refs),'cvm_unique_issuer_matches':len(outrows)}),flush=True)

if __name__=='__main__':
    if BOARD.read_text().strip()!=WORKER:raise SystemExit('worker identity check failed')
    run(Path(sys.argv[1]))
