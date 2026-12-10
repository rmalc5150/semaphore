SELECT coalesce(json_extract_scalar(record_json,'$.payload.data.filing.stock_code'),json_extract_scalar(record_json,'$.payload.data.stock_code')) AS issuer_key,
coalesce(json_extract_scalar(record_json,'$.payload.data.filing.report_nm'),json_extract_scalar(record_json,'$.payload.data.report_nm')) AS title,
json_extract_scalar(record_json,'$.source_record_id') AS filing_id,
json_extract_scalar(record_json,'$.source_url') AS source_url,
substr(coalesce(json_extract_scalar(record_json,'$.payload.filing_date'),json_extract_scalar(record_json,'$.event_at.value')),1,10) AS filing_date,
json_extract_scalar(record_json,'$.observation_id') AS observation_id,
coalesce(json_extract_scalar(record_json,'$.payload.data.filing.corp_name'),json_extract_scalar(record_json,'$.payload.data.corp_name')) AS issuer_name,
coalesce(json_extract_scalar(record_json,'$.payload.data.filing.corp_code'),json_extract_scalar(record_json,'$.payload.data.corp_code')) AS native_id,
json_format(json_extract(record_json,'$.payload.data.primary_document')) AS primary_document,
json_format(json_extract(record_json,'$.payload.source_evidence')) AS refs,
json_format(json_extract(record_json,'$.payload.data.document_error')) AS document_error
FROM optima_collected_data.committed_records
WHERE source='south_korea_fss_opendart' AND dataset='specialist_inputs' AND coalesce(json_extract_scalar(record_json,'$.payload.data.filing.stock_code'),json_extract_scalar(record_json,'$.payload.data.stock_code')) IN ('000075','000150','000157','000210','000240','000670','000880','001040','002000','003190','003230','004130','005380','005930','005980','006050','006400','006730','010620','011810','016170','023460','024660','026260','031390','031860','032040','033430','041590','043580','047440','048460','052290','053590','060240') AND regexp_like(coalesce(json_extract_scalar(record_json,'$.payload.data.filing.report_nm'),json_extract_scalar(record_json,'$.payload.data.report_nm')),'^\s*(?:\[[^\]]+\]\s*)?사업보고서\s*\(')
