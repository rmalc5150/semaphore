SELECT lpad(json_extract_scalar(issuer,'$.cik'),10,'0') AS issuer_key,
json_extract_scalar(record_json,'$.payload.form') AS title,
json_extract_scalar(record_json,'$.source_record_id') AS filing_id,
json_extract_scalar(record_json,'$.source_url') AS source_url,
substr(coalesce(json_extract_scalar(record_json,'$.payload.filing_date'),json_extract_scalar(record_json,'$.event_at.value')),1,10) AS filing_date,
json_extract_scalar(record_json,'$.observation_id') AS observation_id,
json_extract_scalar(issuer,'$.company_name') AS issuer_name,
json_extract_scalar(record_json,'$.payload.accession_number') AS accession
FROM optima_collected_data.committed_records CROSS JOIN UNNEST(CAST(json_extract(record_json,'$.payload.issuer_rows') AS ARRAY(JSON))) AS u(issuer)
WHERE source='sec_edgar' AND dataset='filings' AND lpad(json_extract_scalar(issuer,'$.cik'),10,'0') IN ('0000310876','0000356809','0000706688','0000823556','0000849116','0000879674','0000914601','0000928966','0000930245','0000949982','0001024015','0001040482','0001066808','0001070758','0001182802','0001281729','0001422142','0001452157','0001469014','0001478535','0001499593','0001576873','0001611787','0001630940','0001672571','0001742550','0001957489') AND json_extract_scalar(record_json,'$.payload.form') IN ('10-K','10-K405','10-KSB','20-F','40-F')
