SELECT coalesce(json_extract_scalar(record_json,'$.payload.data.filing.secCode'),json_extract_scalar(record_json,'$.payload.data.secCode')) AS issuer_key,
coalesce(json_extract_scalar(record_json,'$.payload.data.filing.announcementTitle'),json_extract_scalar(record_json,'$.payload.data.announcementTitle')) AS title,
json_extract_scalar(record_json,'$.source_record_id') AS filing_id,
json_extract_scalar(record_json,'$.source_url') AS source_url,
substr(coalesce(json_extract_scalar(record_json,'$.payload.filing_date'),json_extract_scalar(record_json,'$.event_at.value')),1,10) AS filing_date,
json_extract_scalar(record_json,'$.observation_id') AS observation_id,
coalesce(json_extract_scalar(record_json,'$.payload.data.filing.secName'),json_extract_scalar(record_json,'$.payload.data.secName')) AS issuer_name,
coalesce(json_extract_scalar(record_json,'$.payload.data.filing.orgId'),json_extract_scalar(record_json,'$.payload.data.orgId')) AS native_id,
json_format(json_extract(record_json,'$.payload.data.primary_document')) AS primary_document,
json_format(json_extract(record_json,'$.payload.source_evidence')) AS refs,
json_format(json_extract(record_json,'$.payload.data.document_error')) AS document_error
FROM optima_collected_data.committed_records
WHERE source='cninfo_mainland_china_company_disclosures' AND dataset='specialist_inputs' AND coalesce(json_extract_scalar(record_json,'$.payload.data.filing.secCode'),json_extract_scalar(record_json,'$.payload.data.secCode')) IN ('000004','000009','000017','000022','000032','000038','000046','000062','000069','000403','000415','000416','000511','000522','000787','000835','000916','000976','000979','002113','002447','002464','002502','002504','002505','508000','508006','508008','508009','508019','508021','508026','508027','508028','508056','508058','508068','508078','508087','508088','508096','508098','508099','600005','600028','600058','600072','600074','600076','600083','600090','600095','600122','600139','600193','600200','600253','600270','600290','600421','600432','600532','600565','600599','600614','600656','600806','600832','600856','600898') AND regexp_like(coalesce(json_extract_scalar(record_json,'$.payload.data.filing.announcementTitle'),json_extract_scalar(record_json,'$.payload.data.announcementTitle')),'^(?:.*?[:：])?\s*(19|20)\d\d\s*年?\s*年度报告(?:[（(][^）)]*(?:修订|更新|更正)[^）)]*[）)])?\s*$')
