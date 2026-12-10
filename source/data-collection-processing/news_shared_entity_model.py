"""Build one typed news-mention inventory, then reuse it in an ISIC-only call."""
import json
import re
from time import monotonic
from unicodedata import normalize

from news_isic_benchmark import MAX_INPUT_TOKENS, TASK, local_request, numbered_passages, passage_schema, validate_passage
from news_joint_model import MAX_MODEL_SECONDS, anchor, checked_entities, inspect, obj

VERSION='news-shared-entity-passes@1.3.1'
FOCAL_INSTRUCTIONS="""Fill basis before industry. Decide what evidence your industry justification will rely on.
If the label depends on a named company's own activity, set basis.kind to named_company_activity. This applies
to both object and actor scope. Do this even if that company is absent from shared_mentions.
If the same company already has an organization ref and its exact name is in the activity passage, return just that
ref, leaving company_name and basis.passage_id blank. Otherwise return the exact original-language company name
and the body passage_id containing it. Include a known matching organization ref if available, or leave ref empty
so the runner can flag the missing mention. Never use a translation or invent a registry ID.
If the classification follows from the activity itself, without depending on a named company's own activity, use
activity_only, leave all other basis fields blank, and explain the activity without naming a company in your reason or
activity. A company mentioned only as an incidental example, venue, or publisher does not require a focal reference.
If your reason will say that a specific firm does, provides, or manufactures something, do not use activity_only.
For a non-English article use the original written company name in basis, even if you explain its activity in English.
If you abstain from ISIC classification, use abstention and leave the other basis fields blank."""
MULTI_INSTRUCTIONS="""Return one primary label and a possibly empty secondary array of at most two labels.
Classify the central activity as the primary. Classify the actor as primary only if no central object activity
supports a label. A secondary can be another independently supported substantive activity or a named actor's
own documented operating activity when that is distinct. For each label, return its own industry and basis
and cite evidence that supports that particular activity, not just the name of a firm, product or industry.
Do not repeat an ISIC section. Do not add an industry just because it is mentioned, finances an activity,
uses a product, hosts an event, publishes the article, or participates in a broad roundup.
For example, an article focused on a clinical trial can use N as primary and C as secondary if it independently
describes a material manufacturing operation. Do not add C just because the article names a drugmaker.
The secondary array is optional in substance: use [] rather than padding it. If nothing supports a primary
content label, abstain in primary and return secondary []. Never emit a source fallback. A report of the
earnings of a nonfinancial firm is not itself trading securities."""
LABEL_INSTRUCTIONS=TASK.replace(
    "Only when no primary object can be classified, use scope actor if the text explicitly describes the main actor's actual activity.",
    "Use scope actor only if the text explicitly describes that actor's actual activity."
)+"""For each label select one section and one numbered BODY passage supporting the activity. Do not copy the text.
To abstain in primary set scope abstain, section "", activity "", and passage_id "". Give a short reason.
Do not return a division, translated evidence, or a source fallback."""


def occurrence(m):
    p=m['evidence']
    loc=p['locator']
    return (p['artifact_sha256'],loc.get('path'),loc['extracted_char_start'],loc['extracted_char_end'])


def resolve_focal(focal, article, passages, inventory, industry):
    if (not isinstance(focal,dict) or set(focal)!={'match','ref','name','kind','passage_id'}
            or any(not isinstance(v,str) for v in focal.values())):
        return {'status':'rejected','reason':'invalid_focal_shape'}
    mode,ref,name,kind,key=(focal[k] for k in ('match','ref','name','kind','passage_id'))
    if mode=='none' and not any((ref,name,kind,key)):
        return {'status':'not_needed'}
    if industry.get('model_status')!='anchored_candidate':
        return {'status':'rejected','reason':'focal_requires_anchored_industry'}
    by_ref={r['mention_ref']:r for r in inventory}
    if mode=='existing' and ref in by_ref and not any((name,kind,key)):
        return {'status':'reused','reference':ref}
    if mode!='missing' or ref:
        return {'status':'rejected','reason':'unknown_or_malformed_mention_reference'}
    result=checked_entities([{'name':name,'kind':kind,'passage_id':key}],article,passages,check_tickers=True)
    if not result['accepted']:
        return {'status':'rejected','reason':'missing_focal_name_not_supported_at_passage'}
    match,=result['accepted']
    same=[r for r in inventory if occurrence(r)==occurrence(match)]
    if same:
        typed=[r for r in same if (r['entity_type'],r['entity_subtype'])==(match['entity_type'],match['entity_subtype'])]
        if len(typed)==1:
            return {'status':'reused','reference':typed[0]['mention_ref']}
        return {'status':'rejected','reason':'focal_type_conflicts_at_existing_source_span'}
    ref=f'M{len(inventory)+1}'
    inventory.append({**match,'mention_ref':ref,'mention_source':'isic_focal_gap'})
    return {'status':'staged_missing','reference':ref}


def name_key(value):
    return ' '.join(normalize('NFKC',value).casefold().split())


def named_in_text(name, text, *, cjk_boundaries=False):
    # Explicit original-script matches with Latin word boundaries, but no
    # artificial whitespace boundary around Chinese names.
    word=r'[^\W\u3400-\u9fff]' if cjk_boundaries else r'\w'
    left=rf'(?<!{word})' if name and name[0].isascii() and name[0].isalnum() else ''
    right=rf'(?!{word})' if name and name[-1].isascii() and name[-1].isalnum() else ''
    return list(re.finditer(left+re.escape(name)+right,text,re.I))


def check_company_basis(basis, article, passages, inventory, industry, *, exact_repair=False):
    def failed(reason):
        return {'status':'unresolved_required','basis':basis.get('kind') if isinstance(basis,dict) else None,
                'reason':reason}

    if (not isinstance(basis,dict) or set(basis)!={'kind','ref','company_name','passage_id'}
            or any(not isinstance(x,str) for x in basis.values())):
        return failed('invalid_company_basis_shape')
    mode,ref,name,key=(basis[k] for k in ('kind','ref','company_name','passage_id'))
    proposed_passage=key
    def matches(name, text):
        return named_in_text(name,text,cjk_boundaries=exact_repair)
    if industry.get('model_status')=='abstained':
        return ({'status':'not_needed','basis':'abstention'} if mode=='abstention' and not any((ref,name,key))
                else failed('abstention_has_unexpected_company_basis'))
    companies=[m for m in inventory if m['entity_type']=='organization' and m['entity_subtype'] in (None,'company')]
    if mode=='activity_only' and not any((ref,name,key)):
        rationale=' '.join(industry[k] for k in ('candidate_activity','model_reason'))
        if any(matches(m['surface_text'],rationale) for m in companies):
            return failed('activity_only_rationale_names_inventory_organization')
        # A likely named actor may be transliterated in the model's reason.
        # This is grounds to hold the proposal, not to infer the original
        # identity or manufacture an entity mention from the English text.
        lead=industry['evidence']['quote_original']
        candidates=re.findall(r"\b([A-Z0-9][\w-]*(?:\s+[A-Z][\w-]*){0,4})['’]s?\s+(?:"
                              r"business|operations|earnings|manufactur\w*|research|production|engineering|"
                              r"provision|development|activity|activities)\b",rationale)
        if any(matches(label,lead) for label in candidates):
            return failed('activity_only_rationale_contains_named_company_cue')
        if candidates:
            return failed('activity_only_rationale_requires_original_company_evidence')
        return {'status':'not_needed','basis':'activity_only'}
    if mode=='named_company_activity' and ref and not any((name,key)):
        match=next((m for m in companies if m['mention_ref']==ref),None)
        proof=industry['evidence']
        if match and any(m.group()==match['surface_text']
                         for m in matches(match['surface_text'],proof['quote_original'])):
            return {'status':'reused','reference':ref,'basis':mode,'company_name':match['surface_text'],
                    'company_passage_id':proof['passage_id'],'company_evidence':proof}
        return failed('company_reference_not_in_activity_passage')
    if mode=='named_company_activity' and exact_repair and 2<=len(name)<=180 and name==name.strip():
        # The model named the company explicitly. Repair its locator only when
        # the original name occurs in the already selected activity passage.
        given = passages.get(key, {}).get('text','')
        activity_evidence = industry['evidence']
        if not any(m.group()==name for m in matches(name,given)) and any(
                m.group()==name for m in matches(name,activity_evidence['quote_original'])):
            key=activity_evidence['passage_id']
    if mode!='named_company_activity' or name!=name.strip() or not 2<=len(name)<=180 or key not in passages:
        return failed('company_activity_requires_original_name_and_passage')
    src=passages[key]
    # Exact, original-case surface is required for the nominated name. The
    # first exact site is recorded when a company repeats within one passage.
    sites=[m.span() for m in matches(name,src['text']) if m.group()==name]
    if not sites:
        return failed('company_name_not_in_nominated_passage')
    same_name=[m for m in companies if name_key(m['surface_text'])==name_key(name)]
    proof={'basis':mode,'company_name':name,'company_passage_id':key,
           'company_evidence':anchor(article,passages,key)}
    if key!=proposed_passage:
        proof['company_locator_repair']={'status':'exact_activity_passage_match',
                                         'model_passage_id':proposed_passage}
    if ref:
        match=next((m for m in same_name if m['mention_ref']==ref),None)
        if match:
            return {'status':'reused','reference':ref,**proof}
        # A wrong pointer must never become an identity link. The named
        # original span itself is already proven above, so resolve that span
        # against the inventory instead of losing an actionable missing name.
        proof['ignored_reference']=ref
    loc=src['locator']
    offset=loc['extracted_char_start']
    sites={(offset+a,offset+b) for a,b in sites}
    matching_sites=[m for m in same_name if (o:=occurrence(m))[1]==loc.get('path') and (o[2],o[3]) in sites]
    if len(matching_sites)==1:
        return {'status':'reused','reference':matching_sites[0]['mention_ref'],**proof}
    if len(same_name)==1:
        # Reuse the unique mention of this exact original name in the same
        # article. This does not resolve or merge a registry identity.
        return {'status':'reused','reference':same_name[0]['mention_ref'],**proof}
    if same_name:
        return failed('company_reference_ambiguous')
    first,last=min(sites)
    place=(article['artifact_sha256'],loc.get('path'),first,last)
    if any(occurrence(m)==place for m in inventory):
        return failed('company_focal_type_conflicts_at_existing_source_span')
    ref=f'M{len(inventory)+1}'
    inventory.append({'surface_text':name,'entity_type':'organization','entity_subtype':'company',
                      'mention_ref':ref,'mention_source':'isic_focal_gap',
                      'evidence':{'artifact_sha256':article['artifact_sha256'],'passage_id':key,
                                  'paragraph':src['paragraph'],'quote_original':name,
                                  'locator':{**loc,'extracted_char_start':first,'extracted_char_end':last}}})
    return {'status':'staged_missing','reference':ref,**proof}


def check_labels(answer, article, passages, inventory, categories, *, exact_repair=False):
    """Validate up to three distinct section candidates before adding any focal gaps."""
    if (not isinstance(answer,dict) or set(answer)!={'primary','secondary'}
            or not isinstance(answer['secondary'],list) or len(answer['secondary'])>2):
        raise ValueError('invalid_primary_or_secondary_shape')
    proposed=[]
    rejected=[]
    primary_failure=None
    for index, item in enumerate([answer['primary'],*answer['secondary']]):
        try:
            if not isinstance(item,dict) or set(item)!={'basis','industry'}:
                raise ValueError('invalid_label_shape')
            p=validate_passage(item['industry'],article,categories,passages)
            if p['model_status']=='abstained':
                if index:
                    raise ValueError('secondary_cannot_abstain')
                focal=check_company_basis(item['basis'],article,passages,inventory,p,exact_repair=exact_repair)
                if focal['status']=='unresolved_required':
                    raise ValueError(focal['reason'])
                return {'industry':p,'focal':focal,'secondary':[],
                        'rejected_labels':[{'input_rank':i+1,'reason':'secondary_on_abstention'}
                                           for i,_ in enumerate(answer['secondary'],1)]}
            proposed.append((index,p,item['basis']))
        except ValueError as err:
            rejected.append({'input_rank':index+1,'reason':str(err)})
            if not index:
                primary_failure={'industry':{'model_status':'rejected_or_failed','model_reason':str(err)}}
    # Object support outranks actor context, but a rejected object does not
    # prevent retaining a better-evidenced actor candidate.
    proposed.sort(key=lambda x:(x[1]['candidate_scope']!='object',x[0]))
    accepted=[]
    codes=set()
    activities=set()
    for index,p,basis in proposed:
        code=p['candidate_section']
        activity=name_key(p['candidate_activity']).strip(' .')
        if code in codes or activity in activities:
            rejected.append({'input_rank':index+1,'section':code,'reason':'duplicate_section_or_activity'})
            continue
        focal=check_company_basis(basis,article,passages,inventory,p,exact_repair=exact_repair)
        if focal['status']=='unresolved_required':
            rejected.append({'input_rank':index+1,'section':code,'reason':focal['reason']})
            if not index or primary_failure is None:
                primary_failure={'industry':{'model_status':'held_for_focal_basis','model_reason':focal['reason']},
                                 'held_industry':p,'focal':focal}
            continue
        accepted.append({'industry':p,'focal':focal,'input_rank':index+1})
        codes.add(code)
        activities.add(activity)
    if not accepted:
        return {**(primary_failure or {'industry':{'model_status':'rejected_or_failed'}}),
                'secondary':[],'rejected_labels':rejected}
    return {**accepted[0],'secondary':accepted[1:],'rejected_labels':rejected}


def isic_with_mentions(article, passages, inventory, model, port, categories, guide, *, calibration_note='',
                       activity_first=False, exact_repair=False, compact_prompt=False):
    started=monotonic()
    result={'status':'not_run','completion_calls':0}
    if not passages:
        return {**result,'reason':'no_numbered_body_passages','seconds':0}
    prompt=f'{LABEL_INSTRUCTIONS}\n\n{MULTI_INSTRUCTIONS}\n\nAllowed sections and decision notes\n{guide}\n\n{FOCAL_INSTRUCTIONS}'
    if calibration_note:
        prompt = (calibration_note+'\n\nISIC Rev. 5 section guide\n'+guide if compact_prompt
                  else prompt+'\n\n'+calibration_note)
    catalog=[{'ref':m['mention_ref'],'name':m['surface_text'],'type':m['entity_type'],
              'subtype':m['entity_subtype'],'passage_id':m['evidence']['passage_id']} for m in inventory]
    inputs={'headline':article['title'],'body':{p:d['text'] for p,d in passages.items()},'shared_mentions':catalog}
    data=json.dumps(inputs,ensure_ascii=False,separators=(',',':'))
    candidate=obj({'basis':obj({
        'kind':{'type':'string','enum':['activity_only','named_company_activity','abstention']},
        'ref':{'type':'string','enum':['', *(r['ref'] for r in catalog)]},
        'company_name':{'type':'string'},
        'passage_id':{'type':'string','enum':['',*passages]}}),'industry':passage_schema(passages)})
    if activity_first:
        industry=candidate['properties']['industry']['properties']
        candidate=obj({'industry':obj({k:industry[k] for k in ('activity','passage_id','scope','section','reason')}),
                       'basis':candidate['properties']['basis']})
    schema=obj({'primary':candidate,'secondary':{'type':'array','maxItems':2,'items':candidate}})
    try:
        count=len(local_request('/tokenize',{'content':prompt+'\n'+data},port,timeout=MAX_MODEL_SECONDS)['tokens'])
        if count>MAX_INPUT_TOKENS:
            return {**result,'status':'not_run_article_exceeds_context','seconds':round(monotonic()-started,3)}
        request={'model':model,'temperature':0,'max_tokens':850,'seed':20261207,
                 'chat_template_kwargs':{'enable_thinking':False},
                 'messages':[{'role':'system','content':prompt},{'role':'user','content':data}],
                 'response_format':{'type':'json_object','schema':schema}}
        result['completion_calls']=1
        response=local_request('/v1/chat/completions',request,port,timeout=MAX_MODEL_SECONDS)['choices'][0]
        if response.get('finish_reason')!='stop':
            raise ValueError('incomplete_model_response')
        answer=json.loads(response['message']['content'])
        result.update(status='validated_fields',**check_labels(answer,article,passages,inventory,categories,
                                                               exact_repair=exact_repair))
    except (OSError,KeyError,IndexError,ValueError,TypeError) as exc:
        result.update(status='rejected_or_failed',reason=str(exc)[:240])
    result['seconds']=round(monotonic()-started,3)
    return result


def inspect_shared(article, model, port, categories, guide, language_score, *, semiotic_note='', isic_note='',
                   activity_first=False, passage_policy=None, author_framing_only=False, earliest_exact_span=False,
                   exact_repair=False, compact_prompt=False):
    started=monotonic()
    result={'method':VERSION,'completion_calls':0}
    if article['admission']!='admitted':
        return {**result,'status':'not_run_original_not_admitted'}
    passages=numbered_passages(article)
    if passage_policy:
        passages=passage_policy(passages)
    sem=inspect(article,model,port,categories,guide,language_score,variant='semiotics',include_entities=True,
                passages=passages,calibration_note=semiotic_note,author_framing_only=author_framing_only,
                earliest_exact_span=earliest_exact_span,compact_prompt=compact_prompt)
    found=sem.get('entities') or {}
    inventory=[{**m,'mention_ref':f'M{i}','mention_source':'semiotic_inventory'}
               for i,m in enumerate(found.get('accepted',[]),1)]
    before=len(inventory)
    isic=isic_with_mentions(article,passages,inventory,model,port,categories,guide,calibration_note=isic_note,
                            activity_first=activity_first,exact_repair=exact_repair,compact_prompt=compact_prompt)
    return {**result,'status':'validated_fields' if 'validated_fields' in (sem['status'],isic['status'])
             else 'no_validated_model_fields','paragraphs':len(article['paragraphs']),'passages':len(passages),
            'completion_calls':sem['completion_calls']+isic['completion_calls'],'seconds':round(monotonic()-started,3),
            'semiotic_completion_calls':sem['completion_calls'],'isic_completion_calls':isic['completion_calls'],
            'semiotic_call_status':sem['status'],'isic_call_status':isic['status'],
            'semiotic_inventory_count':before,
            'industry':isic.get('industry') or {'model_status':isic['status'],'model_reason':isic.get('reason')},
            'held_industry':isic.get('held_industry'),
            'secondary':isic.get('secondary',[]),'primary_input_rank':isic.get('input_rank'),
            'rejected_labels':isic.get('rejected_labels',[]),
            'focal':isic.get('focal') or {'status':'not_returned'},'semiotics':sem.get('semiotics',{}),
            'entities':{**found,'accepted':inventory}}
