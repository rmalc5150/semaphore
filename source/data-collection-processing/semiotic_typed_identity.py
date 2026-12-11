"""Resolve a typed observation against reviewed, point-in-time sandbox bindings."""
from datetime import datetime,timezone
import re, unicodedata

def strict_utc(s):
    if not isinstance(s,str):return None
    try:dt=datetime.fromisoformat(s.replace('Z','+00:00'))
    except ValueError:return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else None

def active_at(row,at):
    k=strict_utc(row.get('known_at'))
    lo=strict_utc(row.get('valid_from'));hi=strict_utc(row.get('valid_to'))
    return bool(at and k and k<=at and (lo is None or lo<=at) and (hi is None or at<hi))

def key_name(s):
    return ''.join(c for c in unicodedata.normalize('NFKC',s or '').casefold() if c.isalnum())

def valid_isin(s):
    if not isinstance(s,str) or not re.fullmatch(r'[A-Z]{2}[A-Z0-9]{9}[0-9]',s):return False
    digits=''.join(str(ord(c)-55) if 'A'<=c<='Z' else c for c in s)
    return sum(n if i%2==0 else (n*2)//10+(n*2)%10 for i,n in enumerate(map(int,digits[::-1])))%10==0

def id_key(ns,value):
    if ns=='CIK' and re.fullmatch(r'[0-9]{1,10}',value or '') and int(value):
        return 'CIK|'+value.zfill(10)
    if ns=='UEI' and re.fullmatch(r'[A-Z0-9]{12}',value or ''):
        return 'UEI|'+value
    if ns=='ISIN' and valid_isin(value):
        return 'ISIN|'+value
    return None

def clear(status,external_id=None):
    return {'status':status,'registry_uuid':None,'node_key':None,'external_id':external_id}

def select_org(rows,at,name,external_id):
    good=[r for r in rows if active_at(r,at) and r.get('registry_uuid')]
    if not good:return clear('not_yet_eligible',external_id)
    # A unique exact ID is tested before a name. A matching name cannot
    # "resolve" a collision on two verified UUIDs for that external ID.
    uuids={r['registry_uuid'] for r in good}
    if len(uuids)!=1:return clear('conflicting_verified_uuid',external_id)
    if name and not any(key_name(name) in {key_name(n) for n in r['names']} for r in good):
        return clear('legal_name_conflicts_with_identifier',external_id)
    uid=next(iter(uuids))
    return {'status':'linked_issuer_uuid','registry_uuid':uid,'node_key':'entity:'+uid,'external_id':external_id}

def resolve(request,bundle):
    """An identifier not from authenticated source evidence cannot become a link."""
    kind=request.get('kind')
    required={'issuer_id':'organization','name_only':'organization','listing':'financial_listing','instrument':'financial_instrument'}
    if request.get('entity_type')!=required.get(kind) or kind not in required:
        return clear('type_mismatch')
    at=strict_utc(request.get('as_of'))
    if at is None:return clear('valid_as_of_required')
    name=request.get('name')
    if kind in {'issuer_id','listing','instrument'} and request.get('anchored_native_identifier') is not True:
        return clear('unanchored_identifier')
    if kind=='issuer_id':
        ns=request.get('namespace')
        if ns not in {'CIK','UEI'}:return clear('identifier_not_organization_scoped')
        k=id_key(ns,request.get('value'))
        if not k:return clear('invalid_identifier')
        rows=bundle['organizations'].get(k,[])
        if rows:return select_org(rows,at,name,k)
        external=bundle['external_only'].get(k)
        if not external:return clear('no_reviewed_authority_identity',k)
        if not active_at(external,at):
            # Original assertion may still be kept as an observation, never
            # as a review-admitted historical binding.
            return clear('not_yet_eligible',k)
        if name and key_name(name) not in {key_name(v) for v in external['names']}:
            return clear('legal_name_conflicts_with_identifier',k)
        return clear('verified_external_identifier_only',k)
    if kind=='name_only':
        k=key_name(name)
        if not k:return clear('no_verified_name_binding')
        if k in bundle['blocked_issuer_name_aliases']:
            return clear('same_name_issuer_listing_collision')
        matches=[(external,r) for external,rows in bundle['organizations'].items() for r in rows
                 if any(key_name(n)==k for n in r['names'])]
        if not matches:return clear('no_verified_name_binding')
        possible=[(i,r) for i,r in matches if active_at(r,at)]
        if len({r['registry_uuid'] for _,r in possible})>1:return clear('ambiguous_verified_name')
        if len({i for i,_ in possible})>1:return clear('ambiguous_name_identifier')
        if not possible:return clear('not_yet_eligible')
        k=possible[0][0]
        return select_org(bundle['organizations'][k],at,name,k)
    if kind=='listing':
        exchange=(request.get('exchange') or '').strip().upper()
        token=(request.get('value') or '').strip().upper()
        if not exchange:return clear('exchange_required')
        rows=[r for r in bundle['listings'] if r['exchange']==exchange and token in r['aliases']]
        if not rows:return clear('no_reviewed_listing')
        eligible=[r for r in rows if active_at(r,at)]
        if not eligible:return clear('not_yet_eligible')
        if len({r['listing_key'] for r in eligible})!=1:return clear('conflicting_scoped_listing')
        return {**clear('scoped_listing',exchange+'|'+token),'node_key':eligible[0]['listing_key']}
    k=id_key('ISIN',request.get('value')) if request.get('namespace')=='ISIN' else None
    if not k:return clear('invalid_identifier')
    instr=bundle['instruments'].get(k)
    if not instr:return clear('no_reviewed_instrument',k)
    if not active_at(instr,at):return clear('not_yet_eligible',k)
    return {**clear('scoped_instrument',k),'node_key':'instrument:'+k}
