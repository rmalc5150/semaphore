"""Map narrow industry labels from official exchanges for the approved EODHD cohort."""
import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
from lxml import html

from eodhd_company_rds_import import norm,name_key,isin,clean,dump,taxonomy,ROOT

SOURCES={
 'psx':('official-psx.html','https://dps.psx.com.pk/screener'),
 'ngx':('official-market-ngx','https://doclib.ngxgroup.com/REST/api/issuers/companydirectory?$orderby=CompanyName'),
}
PSX_ISIC={'0801':'29','0802':'29','0803':'27','0804':'23','0805':'20','0807':'6419','0809':'20','0811':'23',
          '0812':'65','0813':'L','0814':'13','0816':'15','0820':'06','0822':'C','0823':'21','0824':'35','0825':'19',
          '0826':'10','0827':'13','0829':'13','0830':'13','0831':'13','0832':'12','0833':'H','0834':'10','0835':'13',
          '0836':'68','0838':'68','0839':'14'}
NGX_SUB={
 'banking':'6419','micro-finance banks':'64','other financial institutions':'L','building materials':'23','food products':'10',
 'pharmaceuticals':'21','infrastructure/heavy construct':'42','beverages--brewers/distillers':'11','crop production':'01',
 'real estate investment trusts':'68','telecommunications services':'61','mortgage carriers, brokers an':'L',
 'insurance carriers, brokers a':'L','printing/publishing':'J','electronic and electrical prod':'C','packaging/containers':'C',
 'food products--diversified':'10','it services':'62','electric power generation':'35','real estate development':'68',
 'hotels/lodging':'55','transport-related services':'H','road transportation':'49','advertising':'73','media/entertainment':'J',
 'petroleum refining':'19','healthcare providers':'R','livestock/animal specialties':'01','mining services':'09',
 'computers and peripherals':'26','automobile/auto part retailers':'47','building construction':'41',
 'exploration and production':'06','hospitality':'I','waste management':'38','support and logistics':'H',
 'courier/freight/delivery':'H','chemicals':'20'}
regex=lambda s:re.compile(s,re.I)
NGX_ACTIVITY=[
 ('6419',regex(r'\b(?:commercial banking|provision of banking|operates a commercial bank|deposit money bank)\b')),
 ('65',regex(r'\b(?:general insurance|life insurance|insurance services|underwriting)\b')),
 ('11',regex(r'\b(?:brewery|brewing|breweries|beer and malt)\b')),
 ('23',regex(r'\b(?:cement manufactur|manufactur\w* of cement|produces cement)\w*\b')),
 ('61',regex(r'\btelecommunication(?:s)? services\b')),
 ('24',regex(r'\bmanufactur\w*[^.]{0,40}(?:extruded aluminium|steel billets)\b')),
 ('35',regex(r'\b(?:generation of electricity|electrical power generation)\b')),
]
def text(s):
    if not s:return ''
    return ' '.join(html.fromstring('<div>'+s+'</div>').text_content().split())
def name_core(s):
    y=norm(s)
    for _ in range(3):
        y=re.sub(r'\b(?:company|co|plc|ltd|limited|inc|share class [a-z])\b\.?\s*$', '',y,flags=re.I).strip(' .,-')
    return name_key(y)
def co_match(old,new):
    a,b=name_core(old),name_core(new)
    return bool(a and b and (a==b or (min(len(a),len(b))>=9 and (a.startswith(b) or b.startswith(a)))))
def parse_psx(body):
    doc=html.fromstring(body)
    names={x.get('value'):x.text_content().strip() for x in doc.xpath('//option[@value]')}
    for row in doc.xpath('//tr[td]'):
        symbol=row.xpath('./td[1]//strong/text()'); name=row.xpath('./td[1]//a/@data-title'); sec=row.xpath('./td[2]/text()')
        if not symbol or not sec or sec[0].strip() not in PSX_ISIC or not name:continue
        label=sec[0].strip();symbol=symbol[0].strip().upper()
        yield symbol,dict(name=name[0],code=PSX_ISIC[label],label=names[label],raw_code=label,selector='/listed_symbol/'+symbol)
def parse_ngx(body):
    for i,x in enumerate(json.loads(body)):
        symbol=clean(x['Symbol']).upper()
        label=clean(x['SubSector']).strip('"')
        activity=clean(text(x.get('NatureofBusiness') or ''))
        choices={code for code,p in NGX_ACTIVITY if p.search(activity)}
        if len(choices)==1:
            code=next(iter(choices))
        else:
            code=NGX_SUB.get(norm(label))
        if code and symbol:
            yield symbol,dict(name=x['CompanyName'],code=code,label=label,activity=activity[:350],
                security_isin=isin(x.get('InternationSecIN')),raw_code=label,selector=f'/{i}/SubSector')
def main():
    pa=argparse.ArgumentParser(description=__doc__)
    pa.add_argument('run',type=Path)
    pa.add_argument('--archive',action='store_true')
    a=pa.parse_args()
    tax=taxonomy(ROOT/'config/semiotic-isic-rev5.csv')
    out={};stats=Counter()
    if a.archive:
        from collection_storage import StorageSettings
        from regulatory_collection import EvidenceClient
        store=StorageSettings.load(ROOT/'config/collection-storage.s3.json').store()
    with gzip.open(a.run/'snapshot.jsonl.gz','rt',encoding='utf-8') as f:
        profiles=list(map(json.loads,f))
    for exchange,parser,ext in (('psx',parse_psx,'KAR'),('ngx',parse_ngx,'XNSA')):
        filename,url=SOURCES[exchange]
        body=(a.run/filename).read_bytes();sha=sha256(body).hexdigest()
        if a.archive:
            evidence=EvidenceClient(store,'official_exchange_industry')
            evidence.save(body,url,'application/json' if exchange=='ngx' else 'text/html')
            raw_key=evidence.evidence[0]['key']
        else:
            raw_key=''
        evidence={k:v for k,v in parser(body)}
        for p in profiles:
            sym=p['provider_symbol']; ticker,suffix=sym.rsplit('.',1)
            if suffix.upper()!=ext:continue
            key=ticker.upper()
            found=evidence.get(key)
            if not found and exchange=='psx' and key.endswith('-CSEP'):
                found=evidence.get(key.removesuffix('-CSEP'))
            if not found:continue
            if not (co_match(p['name'],found['name']) or (isin(p['isin']) and isin(p['isin'])==found.get('security_isin'))):continue
            assert found['code'] in tax
            out[sym]={**found,'url':url,'raw_sha256':sha,'raw_key':raw_key,'exchange':exchange}
            stats[exchange]+=1
    (a.run/'official-market-evidence.json').write_text(dump(out)+'\n')
    print(dump({'matched_listing_evidence':stats,'archive':a.archive}),flush=True)
if __name__=='__main__':main()
