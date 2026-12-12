# Private forecast operations dashboard

The dashboard runs on the m7i worker `i-0bc32e0dd5683f801`. Its HTTP listener is `127.0.0.1:8796` only. The t3 controller `i-070bab0b09f794629` exposes the same loopback port through the existing authenticated SSH connection to the worker. There is no public URL, proxy, new security-group rule, or browser access to AWS credentials. The dashboard is read-only and does not display originals or change a job.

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
| Data sources | Search by name, source key, profile, or blocker. Expand a row to see receipt sampling, more detail on the blocker, and verified batch IDs |
| Batches | Candidates versus admitted and committed records, versioned producer, publication query ID, and the most common admission failures |
| ML experiments | The real EODHD price-only benchmark and the synthetic factor-fusion test. Choose a horizon to compare MAE against zero change. The evidence and graph model is shown as not evaluated until it has a real result |

Committed counts use only fresh, verified Athena and RDS publication receipts. The worker can be live while the run is blocked, complete, or between batches. A partial intake or a failed sample does not establish that every original for that source is missing. Model results appear after the experiment writes them. The dashboard does not estimate training progress if no producer reports it.

The controller mirrors a bounded snapshot roughly every eight seconds. The browser refreshes every four seconds and shows when the feed is delayed or disconnected. The controller mirrors summaries only, not the raw data, and the UI never submits RDS or Athena queries.

## Operations

On the controller, `systemctl status optima-forecast-dashboard-mirror.service` checks the snapshot mirror and private SSH hop. On m7i, `systemctl status optima-forecast-dashboard.service` checks the web server. Stopping m7i takes the dashboard offline. Both services run as `ec2-user`, survive a remote login disconnect, and are enabled for instance startup. The mirror retries when it can no longer reach the worker.

To redeploy both services from the controller, run `python3 forecast_dashboard/deploy.py` from the project directory. The current run is selected by `DEFAULT` in `bridge.py`, or pass `--run` when starting a separate mirror manually. Deploying the dashboard does not restart the metadata or ML jobs.

Run `python3 forecast_dashboard/verify.py` on the controller to check both listeners, validate fresh heartbeat broadcasts, and exercise the views in a headless browser.
