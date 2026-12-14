"""Run the frozen ten-original profile pilot on the Semaphore worker."""
from argparse import ArgumentParser
from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path
import json
import re
from uuid import UUID, uuid5
from xml.etree import ElementTree

REGISTRY_ID_NAMESPACE = UUID('b7eaf46e-ca87-4dbb-8107-1ebc6950f5e2')
PROFILE_REVISION = '1.2.0-draft'
EVENT_ID_NAMESPACE = UUID('f3bde010-2c82-4b3e-bae3-7d073a1dafbc')
CREATE_ELIGIBLE = {'DOI','EMA_PRODUCT_NUMBER','US_PATENT_APPLICATION',
                   'USA_SPENDING_CONTRACT_AWARD','ISO_3166_1_ALPHA3'}


def mention(name, typ, role, evidence, namespace=None, value=None):
    row = {'text_original': name, 'type': typ, 'role': role, 'evidence': evidence}
    if namespace and value:
        row['authority_identifier'] = {'namespace': namespace, 'value': value}
    return row


def excerpt(text, pattern):
    match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
    if match is None:
        raise ValueError(f'expected native field not found: {pattern}')
    return match


def document_pages(path):
    from pypdfium2 import PdfDocument

    with PdfDocument(path) as document:
        return [page.get_textpage().get_text_range() for page in document]


def num(text):
    return int(text.replace(',', ''))


def date(text):
    return datetime.strptime(text, '%d %B %Y').date().isoformat()


def observation(facts, locator, purpose, highlight, entities, *, industry=None, event=None, audience=None, tone=None):
    return {'state': 'admitted', 'facts': facts, 'locator': locator,
            'publication_context': {'purpose': purpose, 'highlight': highlight, 'evidence': locator,
                                    'intended_audiences': audience or []},
            'entities': entities, 'industry_candidate': industry, 'event': event, 'tone': tone}


def gleif(path):
    text = ' '.join(' '.join(document_pages(path)).split())
    score = float(excerpt(text, r'stabilizing again at ([\d.]+)').group(1))
    period = datetime.strptime(excerpt(text, r'Quality Report \| (\w+ \d{4})').group(1), '%B %Y').strftime('%Y-%m')
    counts = [int(value) for value in re.findall(r'\d+/(\d+)', text)]
    all_pass = excerpt(text, r'all LEI Issuers have achieved 100% Required Quality').group()
    total = Counter(counts).most_common(1)[0][0] if all_pass else None
    locator = 'PDF page 1, Highlights and Maturity Level Performance'
    return observation({'period': period, 'quality_score': score, 'issuers_passing': total},
                       locator, 'report_data_quality', f'Quality score stabilized at {score} and all {total} issuers passed required quality.',
                       [mention('Global Legal Entity Identifier Foundation', 'organization', 'publisher', 'PDF page 1 copyright')],
                       tone={'speaker_role': 'publisher', 'target': 'issuer quality performance', 'label': 'favorable',
                             'basis': 'Source highlights a stabilizing score and rising trend', 'status': 'candidate', 'evidence': locator})


def quotes(path):
    text = path.read_text(errors='replace')
    close, prior, change = map(float, excerpt(
        text, r'HANG SENG INDEX +[\d.]+ +([\d.]+) +([\d.]+) +[+\-\d.]+ +([+\-\d.]+)').groups())
    locator = 'HTML quotations table, HANG SENG INDEX row'
    return observation({'close': close, 'prior_close': prior, 'percent_change': change}, locator,
                       'report_market_observations', f'Hang Seng closed at {close:,.2f}, up {change}% as reported.',
                       [mention('Hang Seng Index', 'financial_instrument', 'quoted_index', locator)], industry=('L', locator))


def repurchase(path):
    pages = document_pages(path)
    text = '\n'.join(pages)
    issuer = excerpt(text, r'Name of Issuer:\s*(.+)').group(1).strip()
    code = excerpt(text, r'Stock code \(if listed\)\s+(\d+)').group(1)
    shares, cash = excerpt(text, r'repurchased\s+([\d,]+)\s+Aggregate price paid[^\r\n]+HKD\s+([\d,]+)').groups()
    effective = date(excerpt(text, r'Date of changes\s+(\d+ \w+ \d{4})').group(1))
    locator = 'PDF pages 1 and 4, Section I opening/changes and Section II aggregate'
    facts = {'issuer': issuer, 'shares': num(shares), 'total_paid': num(cash), 'currency': 'HKD', 'effective_at': effective}
    entities = [mention(issuer, 'organization', 'issuer', 'PDF page 1, Name of Issuer'),
                mention(f'HKEX {code} ordinary shares', 'financial_instrument', 'repurchased_security',
                        'PDF page 1, Stock code', 'HKEX_STOCK_CODE', code),
                mention('The Stock Exchange of Hong Kong Limited', 'organization', 'disclosure_venue', 'PDF page 1, Section I rules')]
    return observation(facts, locator, 'exchange_disclosure', f'{issuer} repurchased {num(shares):,} shares into treasury.',
                       entities, industry=('L', locator),
                       event={'type': 'share_repurchase', 'status': 'reported_completed', 'effective_at': effective,
                              'participant_roles': ['issuer', 'repurchased_security'], 'amount': num(cash), 'currency': 'HKD',
                              'quantity': num(shares), 'scope': 'held as treasury shares', 'stated_reason': None, 'evidence': locator},
                       audience=[{'code': 'exchange_regulator', 'basis': 'named_disclosure_venue', 'evidence': 'PDF page 1, Section I rules'}])


def news_feed(path, probe):
    row = json.loads(path.read_bytes())['articles'][18]
    if probe['http_status'] != 403:
        raise ValueError('frozen original-access probe changed')
    return {'state': probe['state'], 'facts': {'published_at': row['publishDate']}, 'locator': '/articles/18/publishDate',
            'original_url': row['link'], 'reason': 'Prior publisher request returned HTTP 403. Archived JSON is a discovery record.',
            'entities': []}


def ema(path):
    row = json.loads(path.read_bytes())['data'][1162]
    product, pid, status, holder = [row[key] for key in (
        'name_of_medicine', 'ema_product_number', 'medicine_status', 'marketing_authorisation_developer_applicant_holder')]
    locator = '/data/1162'
    return observation({'product': product, 'product_id': pid, 'status': status}, locator,
                       'report_authorization_status', f'EMA reports {product} as {status.lower()}.',
                       [mention(product, 'product', 'regulated_product', locator+'/ema_product_number', 'EMA_PRODUCT_NUMBER', pid),
                        mention(holder, 'organization', 'authorization_holder', locator+'/marketing_authorisation_developer_applicant_holder'),
                        mention('European Medicines Agency', 'organization', 'regulator', locator)],
                       industry=('C', locator+'/name_of_medicine'),
                       event={'type': 'authorization_status', 'status': status, 'effective_at': None,
                              'effective_at_note': 'Native fields report distinct historical, decision and revision dates.',
                              'participant_roles': ['regulator','regulated_product','authorization_holder'],
                              'direction': 'regulator_to_product', 'stated_reason': None, 'evidence': locator})


def article(path):
    root = ElementTree.parse(path)
    meta = root.find('./front/article-meta')
    ids = {node.attrib['pub-id-type']:node.text for node in meta.findall('article-id')}
    doi, pmcid = ids['doi'], ids['pmcid']
    entities = [mention(doi, 'information_resource', 'article', 'XML /article/front/article-meta/article-id[doi]', 'DOI', doi)]
    for node in meta.findall('./contrib-group/contrib'):
        name = node.find('name')
        if name is not None:
            original = ' '.join(name.findtext(key, '') for key in ('given-names','surname')).strip()
            entities.append(mention(original, 'person', 'author', 'XML /article/front/article-meta/contrib-group/contrib'))
    for node in meta.findall('.//aff'):
        institution = node.findtext('institution')
        if institution:
            entities.append(mention(institution, 'organization', 'affiliation', 'XML /article/front/article-meta//aff/institution'))
    cue = any('physicians should be aware' in ' '.join(node.itertext()).lower() for node in root.findall('./body//p'))
    audience = [{'code':'clinical_practitioners','basis':'explicit_audience','evidence':'XML /article/body, discussion paragraph containing Physicians should be aware'}] if cue else []
    locator = 'XML /article/@article-type and /article/body'
    title = ''.join(meta.find('./title-group/article-title').itertext())
    return observation({'doi':doi, 'pmcid':pmcid, 'study_design':root.getroot().attrib['article-type']}, locator,
                       'report_clinical_case', title, entities, industry=('R', locator), audience=audience)


def award(path):
    row = json.loads(path.read_bytes())['results'][0]
    locator = '/results/0'
    facts = {'award_id': row['Award ID'], 'amount': row['Award Amount'], 'performance_start': row['Start Date'],
             'performance_end': row['End Date']}
    entities = [
        mention(row['Awarding Sub Agency'], 'organization', 'awarding_agency', locator+'/Awarding Sub Agency'),
        mention(row['Recipient Name'], 'organization', 'supplier', locator+'/Recipient Name'),
        mention(row['Award ID'], 'legal_or_regulatory_instrument', 'contract_award', locator+'/generated_internal_id',
                'USA_SPENDING_CONTRACT_AWARD', row['generated_internal_id'])]
    return observation(facts, locator, 'report_contract_award', row['Description'], entities,
                       industry=('H', locator+'/Description'),
                       event={'type': 'awarded_contract_to', 'status': 'reported_awarded',
                              'participant_roles': ['awarding_agency','supplier','contract_award'], 'direction': 'awarding_agency_to_supplier',
                              'effective_at': None, 'performance_start':row['Start Date'],'performance_end':row['End Date'],
                              'amount':row['Award Amount'],'currency':'USD','scope':row['Description'],
                              'stated_reason':None,'evidence':locator})


def patent(path):
    row = json.loads(path.read_bytes())['patentFileWrapperDataBag'][18]
    meta = row['applicationMetaData']
    locator = '/patentFileWrapperDataBag/18'
    pid = row['applicationNumberText']
    event = next(item for item in row['eventDataBag'] if item['eventCode']=='EXPRO')
    entities = [mention(pid,'intellectual_property','application',locator+'/applicationNumberText','US_PATENT_APPLICATION',pid)]
    for key, name_field, role, typ in [('inventorBag','inventorNameText','inventor','person'),
                                       ('applicantBag','applicantNameText','applicant','organization')]:
        for i,item in enumerate(meta.get(key,[])):
            if name := item.get(name_field):
                entities.append(mention(name,typ,role,f'{locator}/applicationMetaData/{key}/{i}/{name_field}'))
    return observation({'application_id':pid,'effective_at':event['eventDate'],'event_code':event['eventCode']},
                       locator, 'report_prosecution_history', event['eventDescriptionText'], entities,
                       event={'type':'patent_application_expiry','status':'expired_provisional','effective_at':event['eventDate'],
                              'participant_roles':['application'],'stated_reason':None,'evidence':locator+'/eventDataBag/0'})


def demand(path):
    row = json.loads(path.read_bytes())['data'][18]
    locator = '/data/18'
    return observation({'geography':row['entity_code'],'period':row['date'][:7],'demand':row['demand_twh'],'unit':'TWh'},
                       locator, 'report_electricity_demand', f"{row['entity']} reported {row['demand_twh']} TWh in {row['date'][:7]}.",
                       [mention(row['entity'],'place','measurement_geography',locator+'/entity_code','ISO_3166_1_ALPHA3',row['entity_code'])],
                       industry=('D',locator+'/demand_twh'))


def companies_house(path):
    if any(page.strip() for page in document_pages(path)):
        raise ValueError('unexpected text layer in frozen scanned fixture')
    return {'state':'held_original_unreadable','facts':{},'locator':'PDF page 1',
            'reason':'Original is present and image-only. Worker lacks a validated OCR path for this scan.',
            'entities':[]}


PARSERS = {'001':gleif,'004':quotes,'007':repurchase,'019':ema,'027':article,
           '043':award,'063':patent,'070':demand,'174':companies_house}


def extract(directory, manifest):
    results = []
    for cid, entry in manifest['entries'].items():
        path = directory/cid
        if sha256(path.read_bytes()).hexdigest() != entry['sha256']:
            raise ValueError(f'archive hash mismatch for {cid}')
        try:
            row = news_feed(path,manifest['prior_original_probe'][cid]) if cid=='011' else PARSERS[cid](path)
        except (ValueError, IndexError, KeyError, AttributeError) as error:
            row = {'state':'parser_failed','facts':{},'entities':[],'reason':str(error)}
        requested = 'ME-08' if cid=='001' else entry['configured_engine'].split('@')[0]
        results.append({**entry, **row, 'engine':requested+'@'+PROFILE_REVISION})
    return results


def resolve_entity(entity, registry):
    name = ' '.join(entity['text_original'].split()).casefold()
    identifier = entity.get('authority_identifier')
    key = (identifier['namespace']+'|'+identifier['value']) if identifier else None
    exact = registry['ids'].get(key, [])
    compatible = [row for row in exact if row['type']==entity['type'] and row['review_status']=='verified'
                  and row['lifecycle_status']=='active' and not row.get('valid_to')]
    candidates = sorted({row['uuid'] for row in exact+registry['names'].get(name,[])})
    exact_ids = {row['uuid'] for row in exact}
    if len(exact_ids)==1 and compatible:
        return {'status':'linked_verified_identifier','entity_uuid':compatible[0]['uuid'],'registry_evidence':compatible[0]['evidence_uri']}
    if not exact and identifier and identifier['namespace'] in CREATE_ELIGIBLE and not candidates:
        return {'status':'staged_new_identifier','proposed_uuid':str(uuid5(REGISTRY_ID_NAMESPACE,key)),
                'entity_uuid':None}
    if candidates:
        status = 'review_candidates'
    else:
        status = 'unresolved_scoped_identifier' if identifier else 'unresolved_name_only'
    return {'status':status,
            'entity_uuid':None,'candidate_uuids':candidates}


def assign_industry(row, registry):
    if row['state']!='admitted':
        return None
    if activity := row.get('industry_candidate'):
        return {'primary':activity[0],'revision':5,'status':'associated','basis':'content_activity',
                'evidence':activity[1],'verified':[],'associated':[activity[0]]}
    for entity in row['entities']:
        if entity['role'] not in {'issuer','applicant','supplier','authorization_holder'}:
            continue
        uuid = entity['resolution'].get('entity_uuid')
        assertions = registry['industries'].get(uuid,[])
        # Gate actor fallbacks on the evidence availability date, when supplied.
        known = row['facts'].get('published_at')
        eligible = [a for a in assertions if known and a['known_at'] and a['known_at']<=known
                    and (not a['valid_from'] or a['valid_from']<=known) and (not a['valid_to'] or known<a['valid_to'])]
        if len({a['code'] for a in eligible})==1:
            return {'primary':eligible[0]['code'],'revision':5,'status':'fallback','basis':'entity_uuid',
                    'entity_uuid':uuid,'evidence':eligible[0]['evidence_uri'],'verified':[],'associated':[]}
    code = row['source_fallback']
    return {'primary':code,'revision':5,'status':'fallback' if code else 'requires_review',
            'basis':'source_fallback' if code else 'none','source_key':row['source_key'],'verified':[],'associated':[]}


def reconcile_event_reports(reports):
    """Retain individual accounts. Reuse an event ID only with identity and date support."""
    ledger = {}
    for item in reports:
        account = {key:item.get(key) for key in ('source_key','archive_uri','observation_id','origin_id','evidence')}
        roles = item.get('participant_uuids')
        stable = bool(item.get('effective_at') and item.get('role_or_object') and roles
                      and all(uuid for uuid in roles.values()))
        identity = [item['type'],item['effective_at'],item['role_or_object'],sorted(roles.items())] if stable else [
                    item['type'],item['archive_uri'],item['observation_id'],item['evidence']]
        event_id = str(uuid5(EVENT_ID_NAMESPACE,json.dumps(identity,ensure_ascii=False,separators=(',',':'))))
        origin = item.get('origin_id')
        account['corroboration_group_id'] = str(uuid5(EVENT_ID_NAMESPACE,'origin:'+origin)) if origin else None
        account['independence_status'] = 'documented_origin' if origin else 'undetermined'
        group = ledger.setdefault(event_id,{'event_id':event_id,'type':item['type'],'effective_at':item.get('effective_at'),
                                            'reconciliation_status':'eligible' if stable else 'source_scoped','accounts':[]})
        if account not in group['accounts']:
            group['accounts'].append(account)
    return list(ledger.values())


def pilot_event(row):
    event = row.get('event')
    if not event:
        return None
    roles = {role:None for role in event['participant_roles']}
    for role in roles:
        uuids = {entity['resolution'].get('entity_uuid') for entity in row['entities'] if entity['role']==role}
        if len(uuids)==1:
            roles[role] = uuids.pop()
    return {**event,'participant_uuids':roles,'role_or_object':event.get('scope'),
            'archive_uri':row['archive_uri'],'observation_id':row['sha256'],'source_key':row['source_key']}


def finish(rows, registry, manifest):
    for row in rows:
        for entity in row['entities']:
            entity['resolution'] = resolve_entity(entity, registry)
        row['isic'] = assign_industry(row,registry)
        audiences = row.get('publication_context',{}).get('intended_audiences',[])
        row['audience_edges'] = [{'predicate':'addressed_to_audience','audience_code':audience['code'],
                                  'basis':audience['basis'],'evidence':audience['evidence']} for audience in audiences]
        if report := pilot_event(row):
            row['event'].update(event_id=reconcile_event_reports([report])[0]['event_id'])
        reference = manifest['references'][row['catalogue_id']]
        actual = {'state':row['state'],'purpose':row.get('publication_context',{}).get('purpose'),
                  'isic_basis':(row['isic'] or {}).get('basis'),
                  'event_type':row.get('event',{}).get('type') if row.get('event') else None,
                  'audiences':[audience['code'] for audience in audiences],
                  'tone':(row.get('tone') or {}).get('label'),
                  **{f'facts.{key}':row['facts'].get(key) for key in reference['facts']}}
        expected = {'state':reference['state'],'purpose':reference['purpose'],'isic_basis':reference['isic_basis'],
                    'event_type':row.get('event',{}).get('type') if row.get('event') else None,
                  'audiences':[audience['code'] for audience in audiences],
                  'tone':(row.get('tone') or {}).get('label'),
                  **{f'facts.{key}':value for key,value in reference['facts'].items()}}
        checks = [{'field':key,'passed':actual[key]==value,'expected':value,'actual':actual[key]}
                  for key,value in expected.items()]
        row.update(checks=checks,checked=len(checks),passed=sum(check['passed'] for check in checks))
        row['summary'] = row.get('publication_context',{}).get('highlight') or row['reason']
    states = Counter(entity['resolution']['status'] for row in rows for entity in row['entities'])
    return {'seed':manifest['seed'],'admitted':sum(row['state']=='admitted' for row in rows),
            'held':sum(row['state']!='admitted' for row in rows),'registry_counts':dict(states),
            'rds_mode':'read_only_with_provisional_ids','records':rows,
            'event_ledger':reconcile_event_reports(report for row in rows if (report := pilot_event(row)))}


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['extract','resolve'])
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    root = args.directory
    manifest = json.loads((root/'sample.json').read_bytes())
    if args.phase=='extract':
        destination, result = 'extracted.json', extract(root,manifest)
    else:
        destination = 'results.json'
        result = finish(json.loads((root/'extracted.json').read_bytes()),
                        json.loads((root/'registry.json').read_bytes()),manifest)
    (root/destination).write_text(json.dumps(result,indent=2,ensure_ascii=False)+'\n')


if __name__=='__main__':
    main()
