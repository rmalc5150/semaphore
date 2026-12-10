SELECT p.window_id, p.symbol, p.price_rows, p.distinct_dates, p.bad_ohlc,
       p.quarantined_dates_published, c.coverage_rows, c.partial_coverage_rows
FROM (
  SELECT window_id, symbol, count(*) AS price_rows, count(DISTINCT event_date) AS distinct_dates,
         count_if(NOT (CAST(low AS DECIMAL(30,10)) <= least(CAST(open AS DECIMAL(30,10)), CAST(close AS DECIMAL(30,10)))
           AND greatest(CAST(open AS DECIMAL(30,10)), CAST(close AS DECIMAL(30,10))) <= CAST(high AS DECIMAL(30,10)))) AS bad_ohlc,
         count_if((window_id = '16bb50847bb58d5aa48c6256bb1aa413c938949d0512b7980a7fa5bcc411bb3b' AND event_date IN ('2017-05-30', '2017-06-23', '2017-09-12')) OR (window_id = '98ecd73b22d3e501a00acea4c5b093e2780d660310fdb00f331eaced6534c74f' AND event_date IN ('2017-08-09')) OR (window_id = 'cd731340a00e88bde053479c86f54d1cb49d914d8142af65b36a0b79fcc65119' AND event_date IN ('2017-01-02', '2017-01-03', '2017-01-04', '2017-01-05', '2017-01-06', '2017-01-09', '2017-01-10', '2017-01-11', '2017-01-12', '2017-01-13', '2017-01-16', '2017-01-17', '2017-01-18', '2017-01-19', '2017-01-20', '2017-01-23', '2017-01-24', '2017-01-25', '2017-01-26', '2017-01-27', '2017-01-30', '2017-01-31', '2017-02-01', '2017-02-02', '2017-02-03', '2017-02-07', '2017-02-08', '2017-02-09', '2017-02-10'))) AS quarantined_dates_published
  FROM optima_market_research.market_prices_windows
  WHERE window_id IN ('16bb50847bb58d5aa48c6256bb1aa413c938949d0512b7980a7fa5bcc411bb3b', '98ecd73b22d3e501a00acea4c5b093e2780d660310fdb00f331eaced6534c74f', 'cd731340a00e88bde053479c86f54d1cb49d914d8142af65b36a0b79fcc65119')
  GROUP BY window_id, symbol
) p JOIN (
  SELECT window_id, count(*) AS coverage_rows, count_if(coverage_note LIKE 'Reviewed price exclusions.%') AS partial_coverage_rows
  FROM optima_market_research.market_coverage_windows
  WHERE window_id IN ('16bb50847bb58d5aa48c6256bb1aa413c938949d0512b7980a7fa5bcc411bb3b', '98ecd73b22d3e501a00acea4c5b093e2780d660310fdb00f331eaced6534c74f', 'cd731340a00e88bde053479c86f54d1cb49d914d8142af65b36a0b79fcc65119')
  GROUP BY window_id
) c ON p.window_id = c.window_id
ORDER BY p.window_id;
