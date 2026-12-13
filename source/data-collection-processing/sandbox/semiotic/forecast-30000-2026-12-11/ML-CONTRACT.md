# Stock-price forecasting experiment handoff

Target 30,000 newly admitted non-news observations across at least 200 distinct sources, with a stretch goal of 220. Count only fresh batches with both verified Athena readback and an RDS batch release receipt. The archived 300-record canary proves transport and schema behavior and is not part of the target. Fresh and replay rows must be kept separate. The test schema and S3 path are isolated from production graph tables.

The executable forecast workflow is defined in [forecast_workflow.json](../../../forecast_workflow.json) and run on m7i by [forecast_workflow_launch.py](../../../forecast_workflow_launch.py). The sandbox metadata releases feed stage A. Stage B uses their as-of evidence clocks to build a checksum-verified input snapshot. Stage N registers a timestamped observed input or a versioned hypothetical scenario when supplied. Later stages use the dependency graph and receive checksum-addressed artifacts from their predecessors.

The TGN can consume latent edges from an explicitly named earlier execution at a strictly earlier cutoff. The same workflow and scenario are required for that feedback. The optional conditional state branch feeds action timing when an input is supplied. TFT forecasts business outcomes, and the return ensemble combines eligible evidence and validated specialists. The existing price-only and synthetic runs remain calibration references.

A basic m7i execution can be launched from the controller with `python3 forecast_workflow_launch.py --execution my-execution --cutoff 2026-12-12T00:00:00Z`. An adapter file can supply new stages through a `STAGES` mapping from stage ID to a function taking `StageContext`. The function returns named output files and metrics. Stage receipts record the cutoff, state, inputs, and checksums. The dashboard reads the most recent execution.

## Listing-day inputs

- One row per verified listing and exchange session cutoff, anchored by listing key, issuer UUID where supported, venue, and point-in-time universe membership. Preserve currency and listing changes. Do not transfer the issuer UUID to an ISIN or a venue ticker.
- Every factor carries event, evidence, processing and registry-assertion clocks. Explain gaps and distinguish no covariate observation from a measured zero. A newly verified UUID is not a historically known binding. Fields that were not extracted are explicit in the release.
- Historical observed channels include market returns and volume, filing/issuer activity, typed graph-neighbor activity, and macro/sector exposures. Store independently versioned signal heads and activation vectors. Keep inferred network links separate from evidenced relationships. Gating scores are diagnostics, not explanations of what caused the price move.
- Only pre-known calendar inputs can travel in the future-known covariate lane. Model/graph embeddings and scaling are fitted on each training fold. If a supervised specialist emits signals to TFT, produce them by walk-forward out-of-fold inference, not on the examples used to train that specialist.
- EODHD raw closes are the reference prices. A separate label table holds split-adjusted close-to-close price changes in percent over 1, 5 and 20 trading sessions, measured in listing currency. Use dated split evidence and preserve original EODHD closes. Do not substitute dividend-adjusted total returns for price changes. Missing market sessions, ambiguous splits, listing changes, and insufficient future follow-up censor the label. Price authority does not by itself establish past availability of a predictor.

## Comparison grid

1. Zero change, market-only linear/tree baseline and all-signals linear/tree baseline.
2. Market-only TFT and TFT with verified metadata events, then typed graph inputs.
3. Multi-branch neural factor encoder feeding TFT, plus drop-one-factor ablations over market, evidence, graph, and broader context. Compare all challengers on the same calendar splits, with target-horizon purges and locked later evaluation.
4. Score MAE, quantile pinball and interval coverage by horizon with the sample size, per-listing coverage and performance by regime. Do not select models using the final holdout. Report missing market/link coverage separately from prediction accuracy.

The executable model smoke is a small PyTorch prototype with learned factor gates, recurrent history and temporal attention. It is not the full production TFT and its fixture is synthetic. The separate real EODHD price-only diagnostic censors the entire window across unsupported corporate actions and unresolved session gaps. Its scores are exploratory and do not evaluate metadata or graph signals. Full walk-forward evaluation still requires dated security linkage, exchange calendars, and evidence-availability checks for the covariates.

The metadata stage writes isolated versioned assertions to RDS and an immutable Parquet partition to Athena, then commits a receipt only when both stores read back correctly. ML must consume only batches with commit receipts, with evidence-route coverage and the build/snapshot fingerprints carried with each row.
