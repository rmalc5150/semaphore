SELECT json_extract_scalar(record_json,'$.payload.data.company_number') AS issuer_key,
json_extract_scalar(record_json,'$.payload.data.filing_description') AS title,
json_extract_scalar(record_json,'$.source_record_id') AS filing_id,
json_extract_scalar(record_json,'$.source_url') AS source_url,
substr(coalesce(json_extract_scalar(record_json,'$.payload.filing_date'),json_extract_scalar(record_json,'$.event_at.value')),1,10) AS filing_date,
json_extract_scalar(record_json,'$.observation_id') AS observation_id,
json_format(json_extract(record_json,'$.payload.source_evidence')) AS refs
FROM optima_collected_data.committed_records
WHERE source='market_source_174' AND dataset='filing_documents' AND json_extract_scalar(record_json,'$.payload.data.company_number') IN ('00102498') AND (json_extract_scalar(record_json,'$.payload.data.form')='AA' OR regexp_like(json_extract_scalar(record_json,'$.payload.data.filing_description'),'(?i)accounts'))
