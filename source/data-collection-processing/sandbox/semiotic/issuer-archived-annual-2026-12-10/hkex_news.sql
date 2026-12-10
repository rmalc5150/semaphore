SELECT lpad(trim(json_extract_scalar(record_json,'$.payload.data.STOCK_CODE')),5,'0') AS issuer_key,
json_extract_scalar(record_json,'$.payload.title') AS title,
json_extract_scalar(record_json,'$.source_record_id') AS filing_id,
json_extract_scalar(record_json,'$.source_url') AS source_url,
substr(coalesce(json_extract_scalar(record_json,'$.payload.filing_date'),json_extract_scalar(record_json,'$.event_at.value')),1,10) AS filing_date,
json_extract_scalar(record_json,'$.observation_id') AS observation_id,
json_extract_scalar(record_json,'$.payload.data.STOCK_NAME') AS issuer_name,
json_format(json_extract(record_json,'$.payload.source_evidence')) AS refs
FROM optima_collected_data.committed_records
WHERE source='hkex_news' AND dataset='filings' AND regexp_like(trim(json_extract_scalar(record_json,'$.payload.data.STOCK_CODE')),'^[0-9]{1,5}$') AND lpad(trim(json_extract_scalar(record_json,'$.payload.data.STOCK_CODE')),5,'0') IN ('00001','00024','00033','00036','00037','00044','00061','00071','00082','00087','00091','00094','00110','00114','00122','00129','00136','00138','00142','00143','00156','00164','00169','00171','00172','00174','00180','00209','00212','00217','00221','00223','00226','00231','00232','00234','00235','00238','00248','00254','00265','00267','00308','00318','00325','00329','00335','00348','00361','00363','00364','00375','00378','00379','00386','00387','00395','00413','00431','00433','00465','00471','00472','00474','00483','00484','00485','00487','00499','00521','00533','00536','00557','00572','00585','00606','00613','00620','00635','00637','00645','00650','00676','00681','00697','01177','01668','01821','01876','02169','02326','02638','02643','03333','06969') AND regexp_like(json_extract_scalar(record_json,'$.payload.title'),'(?i)^\s*(annual report(?: and accounts)?(?:\s*20\d\d)?|20\d\d\s*annual report|年報|20\d\d年年報)\s*$')
