"""Price-outcome and evidence-cutoff guards. No ticker-based identity guesses."""
from datetime import datetime,timezone
from decimal import Decimal,InvalidOperation
from collections import defaultdict
from pathlib import Path
import json,sys
H=(1,5,20)
def clock(s):
    ts=datetime.fromisoformat(s.replace('Z','+00:00'))
    if not ts.tzinfo:raise ValueError('timezone required')
    return ts.astimezone(timezone.utc)
def visible_signal(event,listing,cutoff):
    if event.get('listing_key')!=listing:return False
    k=['evidence_known_at','identity_known_at','signal_known_at']
    try:return all(clock(event[c])<=clock(cutoff) for c in k)
    except (TypeError,ValueError,AttributeError,KeyError):return False
def labels(listing,sessions,prices,splits,verified_action_sessions,horizons=H):
    """Use the exchange calendar, not just the next available price."""
    if not listing or len(set(sessions))!=len(sessions) or sorted(sessions)!=sessions:raise ValueError('bad listing calendar')
    p=defaultdict(list); impacts=defaultdict(list)
    for r in prices:
        if r['listing_key']==listing:p[r['session']].append(r)
    for s in splits:
        if s['listing_key']==listing:impacts[s['session']].append(s)
    out=[]
    for i,day in enumerate(sessions):
        for h in horizons:
            end=sessions[i+h] if i+h<len(sessions) else None
            row={'listing_key':listing,'start_session':day,'end_session':end,'horizon_sessions':h,'pct_change':None}
            if not end:out.append({**row,'reason':'incomplete_followup'});continue
            needed=sessions[i:i+h+1]
            vals=[p.get(t,[]) for t in needed]
            if any(len(x)!=1 for x in vals):out.append({**row,'reason':'ambiguous_or_missing_price'});continue
            if any(not x[0].get('point_in_time_eligible') or not x[0].get('evidence_id') for x in vals):
                out.append({**row,'reason':'unverified_listing_or_bar_provenance'});continue
            if len({x[0]['currency'] for x in vals})!=1:out.append({**row,'reason':'currency_changed'});continue
            if not set(needed[1:]).issubset(verified_action_sessions):
                out.append({**row,'reason':'corporate_action_coverage_incomplete'});continue
            try:
                b,e=(Decimal(str(x[0]['raw_close'])) for x in (vals[0],vals[-1]))
                if not all(q.is_finite() and q>0 for q in (b,e)):raise ValueError('bad price')
                adjustment=Decimal(1);proof=[]
                seen=set()
                for s in needed[1:]:
                    for a in impacts[s]:
                        ident=a['evidence_id']
                        if not ident or not a['verified'] or ident in seen:raise ValueError('ambiguous split')
                        x=Decimal(str(a['new_shares']))/Decimal(str(a['old_shares']))
                        if not x.is_finite() or x<=0:raise ValueError('bad ratio')
                        adjustment*=x;proof.append(ident);seen.add(ident)
            except (InvalidOperation,ArithmeticError,ValueError,KeyError):
                out.append({**row,'reason':'invalid_price_or_split'});continue
            out.append({**row,'pct_change':str((e*adjustment/b-1)*100), 'reason':None,
                        'start_bar_evidence':vals[0][0]['evidence_id'],'end_bar_evidence':vals[-1][0]['evidence_id'],
                        'corporate_action_evidence':proof})
    return out
def smoke():
    d=['2026-11-09','2026-11-10','2026-11-11']
    p=[{'listing_key':'L','session':j,'raw_close':n,'currency':'USD','evidence_id':'p'+str(i),'point_in_time_eligible':True}
       for i,(j,n) in enumerate(zip(d,[100,51,52]))]
    s=[{'listing_key':'L','session':d[1],'new_shares':2,'old_shares':1,'verified':True,'evidence_id':'split'}]
    v=labels('L',d,p,s,set(d),(1,2))
    tests={'two_for_one_corrected':Decimal(v[0]['pct_change'])==Decimal('2'),
           'second_horizon_uses_same_exchange_calendar':Decimal(v[1]['pct_change'])==Decimal('4'),
           'short_followup_censored':v[-1]['reason']=='incomplete_followup',
           'missing_session_not_silently_skipped':labels('L',d,[p[0],p[2]],s,set(d),(1,))[0]['reason']=='ambiguous_or_missing_price',
           'unqualified_bar_censored':labels('L',d,[dict(p[0],point_in_time_eligible=False)]+p[1:],s,set(d),(1,))[0]['reason']=='unverified_listing_or_bar_provenance',
           'missing_split_coverage_censored':labels('L',d,p,s,{d[2]},(1,))[0]['reason']=='corporate_action_coverage_incomplete'}
    a={'listing_key':'L','evidence_known_at':'2026-11-09T16:30:00Z','identity_known_at':'2026-11-09T16:39:00Z','signal_known_at':'2026-11-09T22:00:00Z'}
    tests['late_signal_not_in_close_features']=not visible_signal(a,'L','2026-11-09T21:00:00Z')
    tests['late_signal_is_available_at_next_cutoff']=visible_signal(a,'L','2026-11-10T21:00:00Z')
    tests['wrong_listing_excluded']=not visible_signal(a,'OTHER','2026-11-10T21:00:00Z')
    assert all(tests.values())
    return tests
if __name__=='__main__':
    if Path('/sys/devices/virtual/dmi/id/board_asset_tag').read_text().strip()!='i-0bc32e0dd5683f801':
        raise SystemExit('not the m7i')
    result={'fixtures':smoke(),'scope':'synthetic outcome/cutoff contract tests only'}
    Path(sys.argv[1]).write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result),flush=True)
