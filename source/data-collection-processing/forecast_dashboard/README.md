# Semaphore forecast operations dashboard

The dashboard runs on the m7i worker `i-0bc32e0dd5683f801`. Its HTTP listener is `127.0.0.1:8796` only. The t3 controller `i-070bab0b09f794629` exposes the same loopback port through the existing authenticated SSH connection to the worker. There is no public URL, proxy, new security-group rule, or browser access to AWS credentials. The dashboard runs staged workflow and calibration jobs and archived-source replays on m7i. The operator queue and replay receipts live in the worker’s private dashboard directory.

## Open it from your existing remote session

- In VS Code Remote SSH, open the **Ports** view. Choose **Forward a Port**, enter `8796`, and open the forwarded address. Keep the port private. This works if your session is on the controller or directly on m7i.
- With a regular SSH client, run the following on your computer using the same host alias and login options you already use for your remote instance. Open `http://127.0.0.1:8796` in your local browser while the tunnel is open.

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8796:127.0.0.1:8796 YOUR_EXISTING_SSH_HOST
```

If your computer already uses port `8796`, substitute another port such as `8797` on the left side of `-L` and open that local port. The SSH destination remains `8796`.

## What the dashboard shows

| View | What to look for |
| --- | --- |
| Overview | The 30,000-row goal and the independent 200-source floor, verified assertions, the current phase when measurable, and what is or isn’t ready for ML |
| Data sources | Browse verified stored datapoints, run versioned metadata batches, inspect batch results and publication receipts, and review each source's collection and tag coverage |
| ML workflow | Select a configuration and click any Mermaid node to open its model settings, prerequisites, and job controls |
| Worker jobs | Inspect and cancel queued or running cockpit jobs and review saved calibration plans and source repair notes |
| ML experiments | Assign source-weighted random samples, launch a test, and follow its live stage receipts. Compare recorded results by configuration, test, execution and horizon |

Committed counts use only fresh, verified Athena and RDS publication receipts. The worker can be live while the run is blocked, complete, or between batches. A partial intake or a failed sample does not establish that every original for that source is missing. Model results appear after the experiment writes them. The dashboard does not estimate training progress if no producer reports it.

The controller mirrors a bounded snapshot roughly every eight seconds. The browser refreshes every four seconds and shows when the feed is delayed or disconnected. Production counts come from the checksum-verified committed dataset report and the metadata publication receipt ledger. The two totals describe different pipeline stages and can overlap.

**Stored datapoints** reads records from those committed S3 datasets in batches. The worker forwards the read-only requests through the private tunnel to a loopback reader on the controller. The reader checks the requested dataset against its verified manifest and opens bounded pages of the selected S3 batch. The browser and worker receive no AWS credentials, and record browsing submits no Athena queries. Individual previews cover the committed dataset manifests, while production metadata counts cover the separate publication ledger.

Under **Metadata → Metadata batches**, browse a registered source and select datapoints across pages or sources. Each selection pins the dataset manifest and exact record checksum. Choose the approved metadata profile for each datapoint. A batch can contain up to 24 datapoint and engine combinations. The controller stages checksum-verified archive bytes, and Semaphore checks and processes the originals using the selected v1.1 profiles. **Batch results** shows progress, engine versions, tag previews, and any skips or failures. Download the JSONL for all field values, evidence locators, and processing notes. These are sandbox runs. The **Publication batch ledger** shows the existing RDS and Athena publication receipts.

Metadata processing badges derive their version from the contract recorded on verified production releases or from a profile actually run in the sandbox audit. Expand a source to see all recorded versions and observed label counts. Configured profiles are shown separately, and source-wide publication totals cover all routes sharing that source key.

## Operations

On the controller, `systemctl status optima-forecast-dashboard-mirror.service` checks the snapshot mirror and private SSH hop. On m7i, `systemctl status optima-forecast-dashboard.service` checks the web server. Stopping m7i takes the dashboard offline. Both services run as `ec2-user`, survive a remote login disconnect, and are enabled for instance startup. The mirror retries when it can no longer reach the worker.

To redeploy both services from the controller, run `python3 forecast_dashboard/deploy.py` from the project directory. The current run is selected by `DEFAULT` in `bridge.py`, or pass `--run` when starting a separate mirror manually. Deploying the dashboard does not restart the metadata or ML jobs.

Run `python3 forecast_dashboard/verify.py` on the controller to check both listeners, validate fresh heartbeat broadcasts, and exercise the views in a headless browser.

### Historical collection checks

`semaphore-historical-status.timer` runs on the t3 controller at **06:00 UTC daily**. The checker reads the historical RDS ledger, S3 scheduler checkpoints, controller jobs, and Arm service status, and snapshots the EC2 state of all three collection instances. It reads saved records for a stopped worker. The dashboard mirrors the saved result and shows its check time, including a warning when a check fails or is overdue.

The two collection status timers use the controller’s EC2 instance profile. The dashboard mirror uses the controller’s AWS CLI login to open the EC2 Instance Connect tunnel to m7i.

Use `systemctl status semaphore-historical-status.timer` on the controller to see its next check and `journalctl -u semaphore-historical-status.service` for the check results. Historical job and window statuses describe the recorded collection scope. Athena publication and complete source coverage have their own evidence.

`semaphore-daily-status.timer` refreshes daily collection badges at **06:25 UTC** using existing public, native API, raw API, and news and market checkpoints. The badges prioritize failures and other items that need attention. Sources that share a source key share their collection status. A source with collection records and no metadata route appears as a collection-only row. Athena audit counts refer to the audited route, while capture counts refer to the indicated source window or checkpoint.

## Workflow configurations and tests

The configuration registry is [forecast_configurations.json](../forecast_configurations.json). Configuration 1 holds the full evidence-to-return workflow. Configuration 2 holds the EODHD price benchmark. Configuration 3 holds the synthetic factor-fusion smoke test. The archived Test A scores for configurations 2 and 3 are pinned by checksum. Configuration 1 Test A displays the first workflow's job receipts and its blocked evaluation stage.

Each configuration revision defines a graph and stage-level model plan. Add a revision to keep earlier tests attached to the graph and model plan that produced them. The workflow launcher records the configuration revision, configuration checksum, test ID, execution ID and cutoff for new runs.

On **ML workflow**, **Add configuration** copies a selected workflow as a new configuration. **Edit node** saves the selected implementation and model plan as a new immutable revision. **Delete configuration** removes its revisions from the active workflow selector. Its results remain in **ML experiments**, and **Restore configuration** brings it back.

Mermaid renders the graph and its stable stage IDs. Execution uses the approved, versioned implementations in `configuration_store.py`. To make a new model runnable, install its adapter and register the model plan it supports. A saved plan without a compatible implementation can still be reviewed and calibrated once its adapter is registered. Dashboard revisions are stored in the private worker control directory.

```sh
python3 forecast_workflow_launch.py --configuration 1@1 --test B --execution config-1-test-b --cutoff 2026-12-12T00:00:00Z
```

Stage adapters receive their configured model choices through `StageContext.model_plan`. Stage R can publish a named `evaluation` artifact at `R/evaluation.json`. It carries `schema_version` 1, `scope`, `version`, `horizons`, `holdout_rows` and `methods` with `mae_by_horizon`. The launcher mirrors that artifact after verifying its checksum.

Run `python3 forecast_dashboard/render_diagrams.py PATH_TO_MERMAID_BUNDLE` to render new revisions before deployment. The builder uses the pinned `mermaid@11.12.2/dist/mermaid.min.js` bundle and generates the SVG and Mermaid source from the configuration. The private dashboard serves the generated assets locally. [Mermaid flowchart syntax](https://mermaid.js.org/syntax/flowchart.html)

## Cockpit controls

On **ML experiments**, choose the evidence workflow and enter the sample size and UTC cutoff. Under **Source exclusions and weights**, exclude sources or increase their weight. **Assign random sample** covers as many eligible sources as possible, then allocates the remaining rows by weight and available capacity. Samples use verified committed Parquet and require a qualified availability timestamp at or before the cutoff. The saved assignment records the seed, source counts, selected observation IDs and release checksums. The same seed and source settings reproduce the assignment against the same eligible corpus.

Choose a saved sample, give the test an ID and click **Run test**. **Point-in-time evidence** runs stages A and B against the exact sample. **Full workflow** also shows downstream stage status, including where a sample-aware adapter is missing. Job and stage status refresh every three seconds. EODHD and synthetic benchmarks use their established holdouts.

Click a Mermaid node to open its status and controls. The full workflow can run source admission, point-in-time evidence, conditional-input registration, and a Gaussian HMM diagnostic on an audited CAISO day-ahead price series. The regime control selects the hub, number of regimes, iterations, and cutoff. Its holdout reports conditional log density against a single-Gaussian baseline. The EODHD and synthetic configurations can run holdout calibrations with a test ID, epoch count, learning rate, and ridge penalty. Current runs appear under the same configuration in **ML experiments**. A stage awaiting an adapter accepts a calibration plan with its dependencies visible in the same view.

Open a source row to use **Engine controls**, **Tag controls**, or **Problems and repairs**. An engine replay uses an approved profile on up to ten retained originals and reports the parser and field coverage. A native field button opens a recheck for that field. The repair view records follow-up work for the route.

The worker runs one cockpit job at a time. The dashboard records the request, progress and result, with a cancellation control for active jobs. Write requests are checked against the active localhost origin and session token. The cockpit uses the existing private tunnel and its own sandbox output directory.
