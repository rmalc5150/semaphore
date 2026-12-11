"""Source templates for named mentions in official notices, awards and filings."""
import re
from free_text_entity_round2 import row, mkey, canonical, GENERIC

V='source-shaped-free-text@1.0.0'
def r(pattern,flags=0):return re.compile(pattern,flags)
PLACE_WORD=r"[A-Z][A-Za-zÀ-ÖØ-öø-ÿ'’-]+"
FORMAL=r"[A-Z][A-Za-zÀ-ÖØ-öø-ÿ0-9&.'’/-]*"
FOLLOW_CAP=re.compile(r'^(?:the |a |an )?',re.I)
US_STATE_CODES='AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC'
GENERIC_MORE=GENERIC|{'you','we','us','the fund','company management','investment fund','fund operating expenses',
 'engines','engine','cable assembly','assembly','letterhead','base 4 oy','federal government','vacuum cleaner',
 'pickups','4x4 pickup','4x2 van wagon','full size','crew cab','intermediate','forms','upgrade','apparatus','food additives',
 'foods','equipment','supplies','native agency','commercial solutions opening','no default','online','janitorial services'}
CO={'043','062'}
PARTS=[
 ('facility',r'\b(?P<n>(?:(?:'+FORMAL+r' ){1,4})(?:Power Plant|Water Treatment Plant|Dam|Medical Center|Army Depot|Research Center))\b',re.I),
 ('facility',r'\b(?P<n>(?:(?:[A-Z]{3,6}|'+PLACE_WORD+r') ){1,3}VAMC)\b'),
 ('facility',r'\b(?P<n>(?:FCI|USP|FPC) '+PLACE_WORD+r'(?: '+PLACE_WORD+r')?)\b'),
 ('organizational_unit',r'\b(?P<n>(?:'+PLACE_WORD+r' ){1,3}(?:FIELD OFFICE|CONTRACTING OFFICE))\b',re.I),
 ('legal_or_regulatory_instrument',r'\b(?:BPA|contract(?:\s+number)?|solicitation(?:\s+number)?)\s*[:#]?\s+(?P<n>[A-Z0-9][A-Z0-9-]{11,27})\b',re.I),
 ('project',r'\b(?P<n>Project [A-Z][^.!?;:\n(]{5,95})\s*\((?P<short>[A-Z][A-Z0-9]{2,9})\)'),
]
PROC_PROOF=r(r'\b(?:in|at|near|within)\s+(?P<city>'+PLACE_WORD+r'(?: '+PLACE_WORD+r'){0,3})\s+(?P<state>'+US_STATE_CODES+r')\b')
VESSEL=r(r'\b(?P<n>(?:USNS|USS|HMS|USCGC|HMCS)\s+(?:[A-Z][a-z]+|[A-Z]{2,}|[A-Z]\.)(?:\s+(?:[A-Z][a-z]+|[A-Z]{2,}|[A-Z]\.)){0,4})(?=\s*(?:\(|[—,:;]|$|\s+(?:[A-Z]{2,5}\s+)?\d|\s+(?:Services?|Equipment|Repairs?|Parts?|Maintenance|Modernization|Coupling)\b))')
EEC=r(r'\b(?P<u>Collegium) of the (?P<o>[A-Z][A-Za-z]+ Economic Commission)\b')
STD_PC=r(r'\bPC\s+(?:No\.|N[°º])\s*\d{1,5}/\d{1,4}:\s*\d{4}\b',re.I)
DRAFT_STD=r(r'(?i)^(?:this )?(?:final )?draft(?:\s+[a-z]+){1,5}\s+standard$')
CIVIC=r(r'\b(?:U\.S\.|United States) Securities and Exchange Commission\b',re.I)
INDEX=r(r'(?<=return of )(?P<n>[A-Z][^.;\n]{6,125}? Index)\b',re.I)
CORP=r(r'\b(?P<n>(?:'+FORMAL+r' ){1,6}(?:LLC|LLP|Inc\.|Limited|Ltd\.|PLC))(?=\b|\s|$|[,.)])')
SEC_RULES=r(r'\b(?P<act>Exchange Act) Rules?\s+(?P<rule>\d+[a-z]?-[\da-z]+(?:\([\da-z]+\))*)\s*(?:(?:and|or)\s+(?P<second>\d+[a-z]?-[\da-z]+(?:\([\da-z]+\))*))?',re.I)
SCHOOL=r(r'\b(?P<n>(?:'+FORMAL+r' )?(?:School of '+FORMAL+r'|Business School))\b')
DC=r(r'\bWashington,? D\.?\s?C\.?\b',re.I)
GENERIC_GEO_PREFIXES={'janitorial','services','service','replacement','replace','repair','inspection','maintenance','av equipment',
                      'procurement','station','for','fy','acquisition','refresh','awning','project'}
def prune_fragment(tag,x):
    if x['type'] in {'organization','facility','organizational_unit','person','physical_asset','place','product'}:
        u=canonical(x['text']).strip(' .,')
        if u in GENERIC_MORE:return True
        if tag in CO and x['type']=='physical_asset' and not re.search(r'\b(?:USNS|USS|USCGC|HMS|HMCS|IMO)\b',x['text']):
            # A general item model or capacity is not a uniquely identified asset.
            return True
        if tag in CO and x['type']=='organization' and (re.fullmatch(r'[A-Z]{2,5}',x['text']) or
            re.search(r'(?i)\b(?:inspection|janitorial|support|purchase|treatment) services?$',x['text'])):
            return True
    if tag=='073':
        if x['type']=='standard' and (DRAFT_STD.match(x['text']) or re.match(r'(?i)^model international veterinary certificate',x['text'])):
            return True
        if x['type']=='legal_or_regulatory_instrument' and re.fullmatch(r'(?i)(?:draft )?commission implementing regulation',x['text']):
            return True
    return False

def specialize(p,d,base):
    s=p['text'];tag=d['cat'];strong=[]
    def add(lo,hi,t,rule):
        a=row(s,lo,hi,t,rule)
        if a:strong.append(a)
    def match(rx,t,rule,group=0):
        for m in rx.finditer(s):add(*m.span(group),t,rule)
    if tag in CO:
        for t,pattern,*flags in PARTS:
            for m in r(pattern,flags[0] if flags else 0).finditer(s):
                a,b=m.span('n')
                # Only consume the name portion of a title. Leave work cues outside.
                while True:
                    hit=re.match(r'(?i)^(?:janitorial services(?: for)?|maintenance(?: services)?(?: for)?|services for|repair(?:s)?(?: to)?|replace|at|for)\s+',s[a:b])
                    if not hit:break
                    a+=hit.end()
                if t in {'facility','organizational_unit'} and s[a:b].split()[0].casefold() in GENERIC_GEO_PREFIXES:continue
                if t=='legal_or_regulatory_instrument' and not any(x.isdigit() for x in s[a:b]):continue
                add(a,b,t,'procurement_'+t+'_shape')
                if 'short' in m.groupdict():add(*m.span('short'),t,'explicit_project_initialism')
        for m in VESSEL.finditer(s):
            a,b=m.span('n')
            trailing_code=re.search(r'\s+[A-Z]{2,4}$',s[a:b])
            if trailing_code and re.match(r'\s+\d{2,}\b',s[b:]):b=a+trailing_code.start()
            add(a,b,'physical_asset','named_naval_vessel_prefix')
        for m in PROC_PROOF.finditer(s):
            add(*m.span('city'),'place','procurement_place_and_state')
            add(*m.span('state'),'place','procurement_place_and_state')
    if tag=='073':
        for m in EEC.finditer(s):
            add(*m.span('u'),'organizational_unit','native_regulatory_body_role')
            add(*m.span('o'),'organization','native_regulatory_body_role')
        match(STD_PC,'standard','protocol_designator_shape')
        match(r(r'\b(?:Food Sanitation Act|Small Business Act|General Food Law)\b',re.I),
              'legal_or_regulatory_instrument','controlled_short_act_title')
        for term in ('EEA','Gulf'):
            for m in re.finditer(r'\b'+term+r'\b',s):add(*m.span(),'place','trade_area_short_name')
    if tag=='005':
        match(CIVIC,'organization','sec_agency_title')
        match(INDEX,'financial_instrument','index_named_in_prospectus','n')
        match(SCHOOL,'organizational_unit','named_academic_unit','n')
        for m in DC.finditer(s):
            a,b=m.span()
            if b<len(s) and s[b]=='.':b+=1
            add(a,b,'place','capital_jurisdiction_name')
        for m in SEC_RULES.finditer(s):
            for g in ('act','rule','second'):
                if m[g]:add(*m.span(g),'legal_or_regulatory_instrument','connected_sec_rule_citations')
        for m in CORP.finditer(s):
            a,b=m.span('n')
            txt=s[a:b]
            if re.search(r'(?i)\b(?:of|under|on|for|see|date|report|registrant|inc|LLC)\b',txt.rsplit(' ',1)[0]):
                continue
            if len(txt.split())>=3 or any(x['type']=='organization' and x['start']==a for x in base):
                add(a,b,'organization','sec_legal_suffix_name')
    merged={}
    for x in base:
        if prune_fragment(tag,x):continue
        lo,hi,t=mkey(x)
        if any(y['start']==lo and y['end']==hi and y['type']!=t for y in strong):continue
        if any(y['start']<=lo<hi<=y['end'] and (lo,hi)!=(y['start'],y['end']) and
          (y['type']==t or y['type'] in {'physical_asset','facility','organizational_unit','financial_instrument','organization'})
          for y in strong):continue
        if (t in {'organization','place'} and any(
            y['start']==lo and hi<y['end']<=hi+30 and y['type'] in {'legal_or_regulatory_instrument','facility'} for y in strong)):continue
        merged[mkey(x)]=x
    for x in strong:
        k=mkey(x)
        if k in merged:x={**merged[k],'methods':sorted(set(merged[k]['methods']+x['methods']))}
        merged[k]=x
    return sorted(merged.values(),key=mkey)
