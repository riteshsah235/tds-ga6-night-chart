# GA6 Q2 - the chart without a CSV

A watcher that polls the TDS GA6 chart question every 30 seconds and, when a chart window opens, reads the exact revenue off the chart and publishes it here as `report.json`.

## How it works

1. **Poll.** `GET /night-chart-status` every 30 seconds with the email and `quizSign` from the "Open your chart" link. That is the same endpoint the question page polls, at the same 30 second cadence, so the watcher adds no traffic the page would not have added itself.
2. **Detect.** `active: true` in that response means a window is open. The same response carries the deadline and the best score recorded so far, so the watcher knows when to stop retrying.
3. **Extract.** `GET /questionData` first. If that JSON already carries the full set of date codes, it is used as is. Otherwise the chart URL is opened in headless Chromium and everything on the page is dumped: Chart.js, Plotly, ECharts and Highcharts option data, SVG and DOM attributes, every JSON response the page receives, and tooltips collected by moving the mouse over every shape and across two rows of each canvas. Values come from the chart data first, from page and tooltip text second, and from a vision model third (the key already on the box, `gemini-3.5-flash`). Where two sources disagree, the direct parse wins.
4. **Verify.** Nothing is published if any expected date code is missing or the assignment id cannot be found. A partial report scores zero, so stopping is better than guessing. Before submission the commit permalink is fetched back from `raw.githubusercontent.com` and compared with what was written, so a push that did not land is caught locally instead of being graded.
5. **Submit.** `POST /night-chart-submit` with the permalink, then read the graded reply. Up to eight attempts inside one window, and the best recorded score is what counts.

## Files

| File | What it is |
| --- | --- |
| `watcher.py` | The whole watcher. systemd runs a copy at `/opt/ga6-watcher/watcher.py` on the box; this file is the source of that copy. |
| `report.json` | Written at publish time: `{"assignment": "<id shown on the chart>", "values": {"D01": 12345, ...}}` |
| `extract.txt` | Written at publish time: the extraction script plus the steps it takes. |
| `README.md` | This file. |

## Checking that it is alive

On the box:

```bash
systemctl is-active ga6-watcher          # -> active
cat /opt/ga6-watcher/state/state.json    # last_poll advances every 30s, polls counts up
tail -f /opt/ga6-watcher/logs/watcher.log
```

What the log lines mean:

| Line | Meaning |
| --- | --- |
| `watcher starting; polling every 30s` | The service started or restarted. |
| `no chart open (best score 0)` | Heartbeat. Written at most once every 10 minutes so the log stays readable. |
| `chart OPEN (window <deadline>, best score 0, attempt 1/8)` | A window opened and an attempt started. |
| `opening chart in headless Chromium: ...` | The JSON did not have the full answer, so the page was rendered. |
| `extraction incomplete (...); asking vision model` | The direct parsers fell short of the expected date codes. |
| `only N of M date codes read; refusing to submit a partial answer` | It stopped instead of publishing a guess. |
| `published report.json: https://github.com/...` | Commit made and pushed. |
| `permalink verified at commit abc1234: ...` | The file resolves at that commit. |
| `graded: 8/8 exact values, best mark 1` | What the grader said about the submission. |
| `chart window closed (best score 0)` | The window closed without a full mark. |
| `AUTH FAILURE: GA6 rejected the stored token` | The `quizSign` needs refreshing. Also written to `/opt/ga6-watcher/ALERT`. |

## Safety

- The token and the student email live in `/opt/ga6-watcher/.env`, mode `0600`, owned by the service user. They are not in this repository, not in the log, and not in any message. Every log line passes a redaction filter that replaces the token and any email address before it is written.
- Nothing is published unless every date code and the assignment id were read.
- The permalink is verified before submission.
- The only hosts contacted: `exam.sanand.workers.dev`, `github.com` (git over SSH with a deploy key that has write access to this repository only), `raw.githubusercontent.com`, and the model API.
- No student emails, tokens or sign-in links are published here.

## Limitations

- **The window path is untested.** No chart has opened since this was built. Status polling, authentication, extraction plumbing, the git push, permalink verification and the submit call have all been exercised; the chart reading itself has not. The first real window is its first real test, and the log will show exactly what it read.
- The `quizSign` is a snapshot of the session from the "Open your chart" link. If GA6 rotates or expires it, the watcher logs `AUTH FAILURE` and writes `/opt/ga6-watcher/ALERT`; refreshing means putting a fresh token in `.env` on the box.
- Extraction assumes the chart is one of Chart.js, Plotly, ECharts or Highcharts, or a canvas with tooltips. A chart library it does not know still gets read by the vision model, but that path is less exact than reading the underlying data.
- It runs on one t3.micro with 1 GB of RAM. Chromium is the heaviest part of an attempt; the JSON parsing works without it if memory gets tight.
