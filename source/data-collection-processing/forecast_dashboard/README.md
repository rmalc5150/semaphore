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
| Data sources | See all matching sources on one page and click a column header to sort. Expand a row for jobs, checkpoints, Athena audit results, profiles, tag coverage, and verified batch IDs |
| Batches | Candidates versus admitted and committed records, versioned producer, publication query ID, and the most common admission failures |
| ML workflow | Select a configuration and click any Mermaid node to open its model settings, prerequisites, and job controls |
| Worker jobs | Inspect and cancel queued or running cockpit jobs and review saved calibration plans and source repair notes |
| ML experiments | Select a configuration, test and execution to see the recorded outcome. Evaluation results include the holdout scope, sample size, and forecast metrics by horizon |

Committed counts use only fresh, verified Athena and RDS publication receipts. The worker can be live while the run is blocked, complete, or between batches. A partial intake or a failed sample does not establish that every original for that source is missing. Model results appear after the experiment writes them. The dashboard does not estimate training progress if no producer reports it.

The controller mirrors a bounded snapshot roughly every eight seconds. The browser refreshes every four seconds and shows when the feed is delayed or disconnected. The controller mirrors summaries only, not the raw data, and the UI never submits RDS or Athena queries.

## Operations

On the controller, `systemctl status optima-forecast-dashboard-mirror.service` checks the snapshot mirror and private SSH hop. On m7i, `systemctl status optima-forecast-dashboard.service` checks the web server. Stopping m7i takes the dashboard offline. Both services run as `ec2-user`, survive a remote login disconnect, and are enabled for instance startup. The mirror retries when it can no longer reach the worker.

To redeploy both services from the controller, run `python3 forecast_dashboard/deploy.py` from the project directory. The current run is selected by `DEFAULT` in `bridge.py`, or pass `--run` when starting a separate mirror manually. Deploying the dashboard does not restart the metadata or ML jobs.

Run `python3 forecast_dashboard/verify.py` on the controller to check both listeners, validate fresh heartbeat broadcasts, and exercise the views in a headless browser.

### Historical collection checks

`semaphore-historical-status.timer` runs on the t3 controller at **06:00 UTC daily**. The checker reads the historical RDS ledger, S3 scheduler checkpoints, controller jobs, and Arm service status, and snapshots the EC2 state of all three collection instances. It reads saved records for a stopped worker. The dashboard mirrors the saved result and shows its check time, including a warning when a check fails or is overdue.

Use `systemctl status semaphore-historical-status.timer` on the controller to see its next check and `journalctl -u semaphore-historical-status.service` for the check results. Historical job and window statuses describe the recorded collection scope. Athena publication and complete source coverage have their own evidence.

`semaphore-daily-status.timer` refreshes daily collection badges at **06:25 UTC** using existing public, native API, raw API, and news and market checkpoints. The badges prioritize failures and other items that need attention. Sources that share a source key share their collection status. A source with collection records and no metadata route appears as a collection-only row. Athena audit counts refer to the audited route, while capture counts refer to the indicated source window or checkpoint.

## Workflow configurations and tests

The configuration registry is [forecast_configurations.json](../forecast_configurations.json). Configuration 1 holds the full evidence-to-return workflow. Configuration 2 holds the EODHD price benchmark. Configuration 3 holds the synthetic factor-fusion smoke test. The archived Test A scores for configurations 2 and 3 are pinned by checksum. Configuration 1 Test A displays the first workflow's job receipts and its blocked evaluation stage.

Each configuration revision defines a graph and stage-level model plan. Add a revision to keep earlier tests attached to the graph and model plan that produced them. The workflow launcher records the configuration revision, configuration checksum, test ID, execution ID and cutoff for new runs.

```sh
python3 forecast_workflow_launch.py --configuration 1@1 --test B --execution config-1-test-b --cutoff 2026-12-12T00:00:00Z
```

Stage adapters receive their configured model choices through `StageContext.model_plan`. Stage R can publish a named `evaluation` artifact at `R/evaluation.json`. It carries `schema_version` 1, `scope`, `version`, `horizons`, `holdout_rows` and `methods` with `mae_by_horizon`. The launcher mirrors that artifact after verifying its checksum.

Run `python3 forecast_dashboard/render_diagrams.py PATH_TO_MERMAID_BUNDLE` to render new revisions before deployment. The builder uses the pinned `mermaid@11.12.2/dist/mermaid.min.js` bundle and generates the SVG and Mermaid source from the configuration. The private dashboard serves the generated assets locally. [Mermaid flowchart syntax](https://mermaid.js.org/syntax/flowchart.html)

## Cockpit controls

Click a Mermaid node to open its status and controls. The full workflow can run source admission, point-in-time evidence, conditional-input registration, and a Gaussian HMM diagnostic on an audited CAISO day-ahead price series. The regime control selects the hub, number of regimes, iterations, and cutoff. Its holdout reports conditional log density against a single-Gaussian baseline. The EODHD and synthetic configurations can run holdout calibrations with a test ID, epoch count, learning rate, and ridge penalty. Current runs appear under the same configuration in **ML experiments**. A stage awaiting an adapter accepts a calibration plan with its dependencies visible in the same view.

Open a source row to use **Engine controls**, **Tag controls**, or **Problems and repairs**. An engine replay uses an approved profile on up to ten retained originals and reports the parser and field coverage. A native field button opens a recheck for that field. The repair view records follow-up work for the route.

The worker runs one cockpit job at a time. The dashboard records the request, progress and result, with a cancellation control for active jobs. Write requests are checked against the active localhost origin and session token. The cockpit uses the existing private tunnel and its own sandbox output directory.
