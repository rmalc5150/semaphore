"""Narrow evidence checks for the ME-01 calibration candidate, not live publication."""
import re

from news_isic_benchmark import numbered_passages
from news_joint_model import anchor
from news_shared_entity_model import check_company_basis, named_in_text

ISSUER_RESULTS = re.compile(r'\b(?:earnings|revenues?|profits?|net income|financial results|quarterly results)\b'
                            r'|财报|季报|净利润|营收|营业收入',re.I)
FINANCE_ACTION = re.compile(
    r'\b(?:IPO|SPAC|ETF|stock market|shares? (?:rose|fell|plunged|surged|began trading|jumped)|'
    r'initial public offering|go(?:es|ing)? public|(?:stock|securit\w*|exchange) trad\w*|'
    r'listing (?:on|of)|fund holdings|portfolio management|buyback|lending|bank deposits|'
    r'insurance|underwriting|merger agreement|trading (?:on|in)|acquisition)\b'
    r'|\braised\s+[$£€]|涨停|跌停|股指|股价上涨|股价下跌|募集资金|证券交易|保险|贷款|基金持仓|收购',re.I)
EXPLICIT_MAKER = (
    (re.compile(r'\b(?:chipmaker|semiconductor manufacturer)\b|半导体制造商|芯片制造商',re.I),
     'Manufacturing semiconductors'),
    (re.compile(r'\b(?:automaker|carmaker|vehicle manufacturer)\b|汽车制造商',re.I),
     'Manufacturing motor vehicles'),
    (re.compile(r'\bpharmaceutical manufacturer\b|制药生产商',re.I),
     'Manufacturing pharmaceutical products'),
)
DATELINE = re.compile(r"^(?P<town>[A-Z][A-Z .’'\-]{2,}),\s+(?P<region>[A-Za-z. ]{2,})\s+"
                      r"\((?:AP|Reuters|AFP)\)\s*[-–—]")
OWN_EDITORIAL = re.compile(r'\b(?:our (?:\w+\s+){0,5}(?:roundup|radar|report|series)|'
                           r'we (?:showcase|round up|profile|spotlight))\b',re.I)
DIVERSE_TOPICS = re.compile(r'\b(?:a (?:wide )?range of industries|across (?:multiple|different|diverse) industries|'
                            r'from society, business, research and culture|cross-industry|'
                            r'a selection of (?:\w+\s+)?stories)\b',re.I)
EDITORIAL_REASON = re.compile(r'\b(?:publish\w*|roundup|compil\w*|curat\w*|spotlight\w*|'
                              r'track\w*|list of|listing of|report disseminat\w*)\b',re.I)


def repair_dateline_mentions(result, article):
    if not article.get('paragraphs'):
        return result
    dateline=DATELINE.match(article['paragraphs'][0]['text'])
    if not dateline:
        return result
    places={v.strip() for v in dateline.groupdict().values()}
    entities=result.get('entities',{})
    out=[]
    for row in entities.get('accepted',[]):
        if (row['surface_text'] in places and row['evidence']['paragraph']==1
                and row['entity_type']!='place'):
            row={**row,'entity_type':'place','entity_subtype':None,
                 'type_provenance':{'rule':'explicit_wire_dateline','previous_type':row['entity_type'],
                                    'previous_subtype':row['entity_subtype']}}
        out.append(row)
    return {**result,'entities':{**entities,'accepted':out}}


def check_editorial_roundup(result, article):
    primary=result.get('industry',{})
    if primary.get('candidate_section') not in ('J','K'):
        return result
    body=' '.join(x['text'] for x in article['paragraphs'][:6])
    rationale=' '.join((primary['candidate_activity'],primary['model_reason']))
    if not (OWN_EDITORIAL.search(body) and DIVERSE_TOPICS.search(body) and EDITORIAL_REASON.search(rationale)):
        return result
    # Declaring a cross-sector editorial wrapper is not evidence that this
    # particular article is about the operation of its publishing company.
    return {**result,'industry':{'model_status':'abstained',
                                  'model_reason':'The publisher’s roundup spans unrelated activities.'},
            'focal':{'status':'not_needed','basis':'abstention'},'primary_input_rank':None,'secondary':[],
            'economic_guard':{'rule':'cross_industry_editorial_wrapper','outcome':'abstained',
                              'prior_industry':primary,'prior_focal':result.get('focal')}}


def check_issuer_activity(result, article, categories):
    """Hold earnings-only L proposals. Recover an actor only when explicitly evidenced."""
    primary=result.get('industry',{})
    proof=primary.get('evidence',{})
    if primary.get('candidate_section')!='L' or not proof:
        return result
    p=numbered_passages(article)
    headline=article['title']
    lead=' '.join((headline,*(x['text'] for x in list(p.values())[:4]),proof['quote_original']))
    reason=' '.join((primary['candidate_activity'],primary['model_reason']))
    if not ISSUER_RESULTS.search(reason) or not ISSUER_RESULTS.search(lead) or FINANCE_ACTION.search(lead):
        return result
    trace={'rule':'issuer_results_are_not_financial_services',
           'prior_industry':primary,'prior_focal':result.get('focal')}
    inventory=result.get('entities',{}).get('accepted',[])
    companies=[m for m in inventory if m['entity_type']=='organization' and m['entity_subtype']=='company']
    issuer={}
    for m in companies:
        name=m['surface_text']
        stem=re.sub(r'(?:,?\s+(?:Ltd\.?|Inc\.?|PLC|Corporation|Corp\.?))+$','',name,flags=re.I)
        if stem and named_in_text(stem,headline,cjk_boundaries=True):
            issuer.setdefault(name,m)
    matches=[(activity,k) for k,q in p.items() if not q['locator'].get('quoted') and q['paragraph']<=6
             for pattern,activity in EXPLICIT_MAKER if pattern.search(q['text'])]
    if len(issuer)==1 and len({act for act,_ in matches})==1 and len(article['paragraphs'])<=12:
        m,=issuer.values()
        activity,key=matches[0]
        mention_key=m['evidence']['passage_id']
        # A name in the leading disclosure and explicit "the chipmaker" in
        # the same single-company snapshot can jointly supply the two anchors.
        operation=p[key]['text']
        directly_linked=bool(named_in_text(m['surface_text'],operation,cjk_boundaries=True))
        anaphoric=bool(re.match(r'^(?:the (?:chipmaker|automaker|carmaker|manufacturer)\b|该(?:芯片|汽车|半导体)制造商)',operation,re.I))
        if (directly_linked or anaphoric) and m['evidence']['paragraph']<=2 and not any(
                n['surface_text']!=m['surface_text'] and (n['evidence']['paragraph']<=2 or
                    named_in_text(n['surface_text'],operation,cjk_boundaries=True)) for n in companies):
            industry={'model_status':'anchored_candidate','candidate_section':'C','candidate_label':categories['C'],
                      'candidate_scope':'actor','candidate_activity':activity,
                      'model_reason':'The original identifies the earnings issuer as a manufacturer.',
                      'evidence':anchor(article,p,key)}
            focal=check_company_basis({'kind':'named_company_activity','ref':m['mention_ref'],
                                       'company_name':m['surface_text'],'passage_id':mention_key},
                                      article,p,inventory,industry,exact_repair=True)
            if focal.get('status')=='reused':
                return {**result,'industry':industry,'focal':focal,'primary_input_rank':None,
                        'secondary':[x for x in result.get('secondary',[]) if x['industry']['candidate_section']!='C'],
                        'economic_guard':{**trace,'outcome':'recovered_explicit_actor'}}
    return {**result,'industry':{'model_status':'held_for_activity_evidence','model_reason':trace['rule']},
            'focal':{'status':'not_retained'},'held_industry':primary,'primary_input_rank':None,
            'secondary':[],'economic_guard':{**trace,'outcome':'held'}}
