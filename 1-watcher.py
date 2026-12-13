#!/usr/bin/env python3
"""GA6 "The chart without a CSV" watcher.

Polls the GA6 status endpoint every 30 s (the same cadence the question page
uses). When a chart window opens it reads the chart, extracts the exact
revenue per date code, publishes report.json + README.md + extract.txt to a
public GitHub repo, verifies the permalink resolves, and submits it to the
grader. Every step is logged with a timestamp.

Credentials live in .env next to this file (mode 0600) and are never written
to the repo or to the log.
"""

from __future__ import annotations

import base64
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path(__file__).resolve().parent
REPO = HOME / "repo"
STATE_DIR = HOME / "state"
LOG_DIR = HOME / "logs"
STATE_FILE = STATE_DIR / "state.json"
LOG_FILE = LOG_DIR / "watcher.log"

CHECK_SECONDS = 30
MAX_ATTEMPTS = 8
HEARTBEAT_SECONDS = 600
CODE = re.compile(r"^D\d{1,3}$")


# ------------------------------------------------------------------ plumbing
def load_env() -> None:
    path = HOME / ".env"
    if not path.exists():
        sys.exit(f"missing {path}")
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def secret_values() -> list[str]:
    out = []
    for key in ("QUIZ_SIGN", "STUDENT_EMAIL", "LLM_API_KEY"):
        value = os.environ.get(key, "")
        if value:
            out.append(value)
    return out


def redact(text: str) -> str:
    for secret in secret_values():
        text = text.replace(secret, "<redacted>")
    return re.sub(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "<email>", text)


def log(message: str, *, echo: bool = True) -> None:
    line = redact(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()) + " " + message)
    if echo:
        print(line, flush=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with LOG_FILE.open("a") as handle:
            handle.write(line + "\n")
        if LOG_FILE.stat().st_size > 5_000_000:
            LOG_FILE.replace(LOG_DIR / "watcher.log.1")
    except OSError:
        pass


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True))
    tmp.replace(STATE_FILE)


def query_string() -> str:
    email = os.environ["STUDENT_EMAIL"]
    return urllib.parse.urlencode(
        {
            "email": email,
            "quizSign": os.environ["QUIZ_SIGN"],
            "questionId": "q-night-chart-server",
        }
    )


def http(method: str, url: str, body=None, headers=None, timeout=45):
    data = None
    if body is not None:
        data = json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("User-Agent", "ga6-night-chart-watcher")
    if body is not None:
        request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.headers.get("content-type", ""), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("content-type", ""), exc.read()
    except Exception as exc:  # network hiccup
        return 0, "", str(exc).encode()


BASE = lambda: os.environ.get("GA6_BASE", "https://exam.sanand.workers.dev").rstrip("/")


def status() -> dict:
    code, _, body = http("GET", f"{BASE()}/night-chart-status?{query_string()}")
    if code != 200:
        raise RuntimeError(f"status HTTP {code}: {body[:200]!r}")
    return json.loads(body)


# ---------------------------------------------------------------- extraction
JS_DUMP = r"""
() => {
  const out = {title: document.title, text: (document.body ? document.body.innerText : '').slice(0, 20000), libs: {}, nodes: []};
  try { if (window.Chart && Chart.instances) out.libs.chartjs = Object.values(Chart.instances).map(c => ({type: c.config.type, labels: c.data.labels, datasets: c.data.datasets.map(d => ({label: d.label, data: d.data}))})); } catch (e) {}
  try { const l = []; document.querySelectorAll('.js-plotly-plot').forEach(el => l.push((el.data || []).map(({x, y, name, text, customdata}) => ({x, y, name, text, customdata})))); if (l.length) out.libs.plotly = l; } catch (e) {}
  try { if (window.echarts) out.libs.echarts = [...document.querySelectorAll('div')].map(d => echarts.getInstanceByDom(d)).filter(Boolean).map(c => c.getOption()); } catch (e) {}
  try { if (window.Highcharts) out.libs.highcharts = Highcharts.charts.filter(Boolean).map(c => c.series.map(s => ({name: s.name, data: s.options.data}))); } catch (e) {}
  const els = [...document.querySelectorAll('svg *, [data-value], [data-date], [data-code], [aria-label], canvas, table td, table th')].slice(0, 4000);
  out.nodes = els.map(e => {
    const o = {tag: e.tagName};
    for (const a of e.attributes) if (/^(data-|aria-|id$|class$|x$|y$|width$|height$|cx$|cy$|r$)/.test(a.name) && a.value.length < 200) o[a.name] = a.value;
    if (e.__data__ !== undefined) { try { o.bound = JSON.parse(JSON.stringify(e.__data__)); } catch (_) {} }
    if (['title', 'text', 'tspan', 'TD', 'TH'].includes(e.tagName)) o.t = (e.textContent || '').trim().slice(0, 120);
    return o;
  }).filter(o => Object.keys(o).length > 1);
  return out;
}
"""

JS_TARGETS = r"""
() => {
  const sel = 'svg rect, svg circle, svg path, [data-date], [data-value], [data-code]';
  const t = [];
  for (const e of document.querySelectorAll(sel)) {
    const r = e.getBoundingClientRect();
    if (r.width >= 2 && r.height >= 2 && r.width < 500 && r.height < 700 && r.top >= 0 && r.top < innerHeight)
      t.push([r.left + r.width / 2, r.top + Math.min(r.height / 2, 6)]);
    if (t.length >= 90) break;
  }
  const c = [...document.querySelectorAll('canvas')].map(e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; });
  return {t, c};
}
"""

JS_TIP = r"""
() => [...document.querySelectorAll('[role=tooltip], [class*=tooltip i], [class*=Tooltip], .tippy-box, .hovertext')]
  .filter(e => e.offsetParent !== null || e.getBBox).map(e => (e.innerText || e.textContent || '').trim()).filter(Boolean).join(' | ').slice(0, 300)
"""


SCALES = {"k": 1_000.0, "m": 1_000_000.0, "b": 1_000_000_000.0}


def num(value):
    """Parse a number the way a chart label or tooltip shows it.

    Handles currency symbols, thousands separators, and K/M/B suffixes, so
    "$12.3K" becomes 12300 rather than 12.3.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = re.sub(r"[\s,$₹€£]", "", value)
        match = re.fullmatch(r"(-?\d+(?:\.\d+)?)([KkMmBb])?", cleaned)
        if not match:
            return None
        scale = SCALES.get((match.group(2) or "").lower(), 1.0)
        return float(match.group(1)) * scale
    return None


def whole(value: float) -> int:
    """Round to the nearest whole dollar, half away from zero (never truncate)."""
    return int(math.floor(value + 0.5)) if value >= 0 else -int(math.floor(-value + 0.5))


def walk(obj):
    yield obj
    if isinstance(obj, dict):
        for value in obj.values():
            yield from walk(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from walk(value)


def direct_values(objs) -> dict:
    best: dict = {}
    for root in objs:
        for obj in walk(root):
            if isinstance(obj, dict):
                vals = {k: num(v) for k, v in obj.items() if CODE.match(str(k)) and num(v) is not None}
                if len(vals) > len(best):
                    best = vals
            elif isinstance(obj, list) and len(obj) >= 3 and all(isinstance(r, dict) for r in obj):
                vals = {}
                for row in obj:
                    code = next((v for v in row.values() if isinstance(v, str) and CODE.match(v)), None)
                    nums = [(k, num(v)) for k, v in row.items() if num(v) is not None and not CODE.match(str(k))]
                    pref = [n for k, n in nums if re.search(r"rev|sales|amount|value|total|usd|dollar", k, re.I)]
                    if code and (pref or nums):
                        vals[code] = (pref or [n for _, n in nums])[-1]
                if len(vals) > len(best):
                    best = vals
    # Parallel arrays: a list of date codes plus one or more numeric lists of the
    # same length (Chart.js labels + dataset, Plotly x + y, ECharts axis + series).
    # A chart may carry several series (forecast, target), so a series whose name
    # says revenue wins over whichever list happens to come first.
    for root in objs:
        for obj in walk(root):
            if not isinstance(obj, dict):
                continue
            for labels in obj.values():
                if not (isinstance(labels, list) and len(labels) >= 3
                        and all(isinstance(c, str) and CODE.match(c) for c in labels)):
                    continue
                candidates = []
                for holder in walk(obj):
                    if not isinstance(holder, dict):
                        continue
                    label = " ".join(str(holder.get(k, "")) for k in ("label", "name", "title", "id", "series"))
                    for key, series in holder.items():
                        if (isinstance(series, list) and series is not labels and len(series) == len(labels)
                                and all(num(n) is not None for n in series)):
                            candidates.append((f"{label} {key}", series))
                if not candidates:
                    continue
                preferred = [c for c in candidates if re.search(r"rev|sales|income|amount|turnover", c[0], re.I)]
                chosen = (preferred or candidates)[0][1]
                vals = {c: num(n) for c, n in zip(labels, chosen)}
                if len(vals) > len(best):
                    best = vals
    return best


TEXT_PAIR = re.compile(r"\b(D\d{1,3})\b[^0-9A-Za-z\-]{0,25}?([$₹€£]?\s*-?\d[\d,]*(?:\.\d+)?\s*[KkMmBb]?)")


def text_values(strings) -> dict:
    vals = {}
    for text in strings:
        for code, raw in TEXT_PAIR.findall(text):
            value = num(raw)
            if value is not None:
                vals[code] = value
    return vals


def expected_codes(objs) -> set:
    """Every date code that appears in any label or x-axis list, so a code that
    only shows up in one structure still counts as required."""
    codes: set = set()
    for root in objs:
        for obj in walk(root):
            if isinstance(obj, list) and len(obj) >= 3 and all(isinstance(c, str) and CODE.match(c) for c in obj):
                codes |= set(obj)
    return codes


def find_assignment(objs, text: str):
    for root in objs:
        for obj in walk(root):
            if isinstance(obj, dict):
                for key, value in obj.items():
                    if re.fullmatch(r"assignment(_?id)?", str(key), re.I) and isinstance(value, str) and value.strip():
                        return value.strip()
    match = re.search(r"assignment\s*(?:id)?\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9_-]{3,40})", text, re.I)
    return match.group(1) if match else None


def parse_json(raw):
    try:
        return json.loads(raw.decode("utf8", "ignore") if isinstance(raw, bytes) else raw)
    except Exception:
        return None


def gemini_extract(payload: dict, image: bytes | None, partial: dict, hint):
    """Last-resort vision read of the chart page. Never raises."""
    key = os.environ.get("LLM_API_KEY", "").strip()
    model = os.environ.get("LLM_MODEL", "gemini-3.5-flash").strip()
    base = os.environ.get("LLM_BASE_URL", "").strip().rstrip("/")
    if not key or not base:
        log("vision fallback skipped: no LLM credentials configured")
        return None
    prompt = (
        "You extract exact data from a web page that shows a chart of revenue by date code, with no CSV. "
        "Date codes look like D01, D02, ... (D followed by digits).\n"
        "Return ONLY minified JSON: {\"assignment\":\"<id shown on the chart, else null>\",\"values\":{\"D01\":123}}\n"
        "Values are whole-dollar amounts exactly as displayed. Include EVERY date code you can read. "
        "Never invent a date or a number. No prose, no markdown.\n"
        f"Assignment hint: {hint!r}\n"
        f"Partial extraction so far: {json.dumps(partial)[:1500]}\n"
        f"Page text: {payload.get('text', '')[:6000]}\n"
        f"Tooltips: {' | '.join(payload.get('tooltips', []))[:3000]}\n"
        f"Chart data: {json.dumps(payload.get('libs', {}))[:12000]}"
    )
    content = [{"type": "text", "text": prompt}]
    if image:
        content.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(image).decode()}})
    body = {"model": model, "temperature": 0, "messages": [{"role": "user", "content": content}]}
    code, _, raw = http("POST", base + "/chat/completions", body, {"Authorization": f"Bearer {key}"}, timeout=180)
    if code != 200:
        log(f"vision fallback HTTP {code}: {raw[:200]!r}")
        return None
    reply = parse_json(raw) or {}
    try:
        text = reply["choices"][0]["message"]["content"]
    except Exception:
        log("vision fallback: unexpected reply shape")
        return None
    obj = parse_json(text)
    if obj is None:
        match = re.search(r"\{.*\}", text, re.S)
        obj = parse_json(match.group(0)) if match else None
    if not isinstance(obj, dict):
        log("vision fallback: no JSON in reply")
        return None
    vals = {k: num(v) for k, v in (obj.get("values") or {}).items() if CODE.match(str(k)) and num(v) is not None}
    if not vals:
        log("vision fallback: no usable values")
        return None
    assignment = obj.get("assignment") if isinstance(obj.get("assignment"), str) else None
    log(f"vision fallback: {len(vals)} dates")
    return {"assignment": assignment, "values": vals}


def browser_dump(chart_url: str):
    from playwright.sync_api import sync_playwright

    dump = {"responses": [], "tooltips": []}
    shots = []
    with sync_playwright() as play:
        browser = play.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = browser.new_page(viewport={"width": 1400, "height": 900})

        def on_response(response):
            try:
                ctype = response.headers.get("content-type", "")
                if response.status == 200 and ("json" in ctype or "text/plain" in ctype):
                    body = response.text()
                    if 0 < len(body) < 400_000 and "cdn." not in response.url.split("?")[0]:
                        dump["responses"].append({"url": response.url.split("?")[0], "body": body})
            except Exception:
                pass

        page.on("response", on_response)
        page.goto(chart_url, wait_until="networkidle", timeout=90_000)
        page.wait_for_timeout(2500)
        dump["page"] = page.evaluate(JS_DUMP)
        try:
            shots.append(page.screenshot(full_page=True, type="png"))
        except Exception:
            pass
        targets = page.evaluate(JS_TARGETS)
        seen = set()
        for x, y in targets.get("t", []):
            try:
                page.mouse.move(x, y)
                page.wait_for_timeout(60)
                tip = page.evaluate(JS_TIP)
            except Exception:
                continue
            if tip and tip not in seen:
                seen.add(tip)
                dump["tooltips"].append(tip)
        for left, top, width, height in targets.get("c", []):
            for fy in (0.35, 0.7):
                for step in range(0, 101, 2):
                    try:
                        page.mouse.move(left + width * (step / 100), top + height * fy)
                        page.wait_for_timeout(35)
                        tip = page.evaluate(JS_TIP)
                    except Exception:
                        break
                    if tip and tip not in seen:
                        seen.add(tip)
                        dump["tooltips"].append(tip)
        browser.close()
    return dump, shots


def extract() -> dict:
    qs = query_string()
    code, _, body = http("GET", f"{BASE()}/questionData?{qs}")
    raw = parse_json(body) if code == 200 else None
    if code != 200:
        raise RuntimeError(f"questionData HTTP {code}: {body[:200]!r}")

    objs = [raw] if raw is not None else []
    values = direct_values(objs)
    assignment = find_assignment(objs, "")
    expected = expected_codes(objs)

    chart_url = f"{BASE()}/questionData?{qs}"
    if isinstance(raw, dict):
        for key in ("chart_url", "launch_url", "url"):
            candidate = raw.get(key)
            if isinstance(candidate, str) and candidate.startswith("http"):
                chart_url = candidate
                break

    # A chart is only worth rendering when the JSON did not already give a full answer.
    if not (values and assignment and (not expected or len(values) >= len(expected))):
        log(f"opening chart in headless Chromium: {chart_url.split('?')[0]}")
        dump, shots = browser_dump(chart_url)
        page = dump.get("page", {})
        objs += [page.get("libs", {}), page.get("nodes", [])]
        for response in dump["responses"]:
            parsed = parse_json(response["body"])
            if parsed is not None:
                objs.append(parsed)
        rendered = direct_values(objs)
        if len(rendered) > len(values):
            values = rendered
        if not values:
            values = text_values(
                [page.get("text", "")] + dump.get("tooltips", [])
                + [s for root in objs for s in walk(root) if isinstance(s, str)]
            )
        if not assignment:
            assignment = find_assignment(objs, page.get("text", ""))
        expected = expected_codes(objs) or expected
        need_llm = not values or not assignment or (expected and len(values) < len(expected))
        if need_llm:
            log(f"extraction incomplete (assignment={assignment!r}, {len(values)}/{len(expected) if expected else '?'} dates); asking vision model")
            fallback = gemini_extract({"text": page.get("text", ""), "tooltips": dump.get("tooltips", []), "libs": page.get("libs", {})},
                                      shots[0] if shots else None, values, assignment)
            if fallback:
                merged = dict(fallback["values"])
                merged.update(values)
                if len(merged) >= len(values):
                    values = merged
                assignment = assignment or fallback.get("assignment")
        if expected and len(values) < len(expected):
            raise RuntimeError(f"only {len(values)} of {len(expected)} date codes read; refusing to submit a partial answer")
    if not values or not assignment:
        raise RuntimeError(f"could not extract assignment/values (assignment={assignment!r}, dates={len(values)})")
    return {"assignment": assignment, "values": {k: whole(v) for k, v in sorted(values.items())}}


# ------------------------------------------------------------------ publish
def git(*args, **kwargs):
    return subprocess.run(["git", "-C", str(REPO), *args], check=True, text=True, capture_output=True, **kwargs)


def publish(result: dict) -> str:
    slug = os.environ["REPO_SLUG"]
    (REPO / "report.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    source = Path(__file__).read_text()
    (REPO / "extract.txt").write_text(
        "Reproducible extraction for GA6 'The chart without a CSV'.\n"
        "Run by a systemd service on a private server that polls the GA6 status endpoint every 30 seconds.\n"
        "Steps: poll /night-chart-status -> when a chart is open, GET /questionData -> open the chart URL in\n"
        "headless Chromium and dump chart-library data (Chart.js/Plotly/ECharts/Highcharts), SVG/DOM\n"
        "attributes, network JSON and hover tooltips -> reconcile direct parsing with a vision model ->\n"
        "refuse to publish a partial set -> write report.json -> commit -> verify the permalink -> submit.\n"
        "The account token is supplied through the service environment and is not in this repository.\n\n"
        "----- watcher.py -----\n" + source
    )
    git("add", "report.json", "README.md", "extract.txt")
    if subprocess.run(["git", "-C", str(REPO), "diff", "--cached", "--quiet"]).returncode == 0:
        log("no change to publish; reusing HEAD commit")
    else:
        git("commit", "-q", "-m", f"Publish chart values for {result['assignment']}")
        for _ in range(4):
            if subprocess.run(["git", "-C", str(REPO), "push", "-q"], capture_output=True).returncode == 0:
                break
            subprocess.run(["git", "-C", str(REPO), "pull", "--rebase", "--autostash"], capture_output=True)
        else:
            raise RuntimeError("git push failed")
    sha = git("rev-parse", "HEAD").stdout.strip()
    permalink = f"https://github.com/{slug}/blob/{sha}/report.json"
    raw_url = f"https://raw.githubusercontent.com/{slug}/{sha}/report.json"
    for _ in range(6):
        code, _, body = http("GET", raw_url, timeout=30)
        if code == 200 and parse_json(body) == result:
            log(f"permalink verified at commit {sha[:10]}: {permalink}")
            return permalink
        time.sleep(10)
    raise RuntimeError("published file did not verify at the commit permalink")


def submit(permalink: str) -> dict:
    payload = {
        "email": os.environ["STUDENT_EMAIL"],
        "quizSign": os.environ["QUIZ_SIGN"],
        "url": permalink,
    }
    for attempt in range(5):
        code, _, body = http("POST", f"{BASE()}/night-chart-submit", payload, timeout=90)
        parsed = parse_json(body) or {}
        if code == 200:
            return parsed
        log(f"submit HTTP {code}: {str(parsed.get('error') or body[:200])}")
        time.sleep(10)
    raise RuntimeError("submit failed")


# --------------------------------------------------------------------- main
def attempt(state: dict, window: str, score: int) -> None:
    attempts = state.get("attempts", {}).get(window, 0)
    if attempts >= MAX_ATTEMPTS:
        log(f"attempt cap ({MAX_ATTEMPTS}) reached for window {window}; still watching status")
        return
    state.setdefault("attempts", {})[window] = attempts + 1
    save_state(state)
    log(f"chart OPEN (window {window}, best score {score}, attempt {attempts + 1}/{MAX_ATTEMPTS})")
    result = extract()
    log(f"values read for {result['assignment']}: {len(result['values'])} dates")
    last = state.get("last_published")
    if result == last:
        permalink = state.get("permalink")
        log("identical to the previous extraction; resubmitting the same permalink")
    else:
        permalink = publish(result)
        state["last_published"] = result
        state["permalink"] = permalink
        save_state(state)
        log(f"published report.json: {permalink}")
    graded = submit(permalink)
    log(f"graded: {graded.get('correct')}/{graded.get('total')} exact values, best mark {graded.get('score')}")
    state["score"] = graded.get("score", score)
    save_state(state)
    if graded.get("score", 0) >= 1:
        log("full mark recorded")


def main() -> None:
    load_env()
    if "--once" in sys.argv:
        state = load_state()
        current = status()
        log(f"status: active={current.get('active')} score={current.get('score')} deadline={current.get('deadline')}")
        return
    log("watcher starting; polling every %ds" % CHECK_SECONDS)
    state = load_state()
    last_heartbeat = 0.0
    auth_failures = 0
    was_active = bool(state.get("last_status", {}).get("active"))
    while True:
        started = time.time()
        try:
            current = status()
            auth_failures = 0
            active = bool(current.get("active"))
            score = int(current.get("score") or 0)
            state["last_poll"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            state["last_status"] = {"active": active, "score": score, "deadline": current.get("deadline")}
            state["polls"] = int(state.get("polls") or 0) + 1
            save_state(state)
            if was_active and not active:
                log(f"chart window closed (best score {score})")
            was_active = active
            if score >= 1 and state.get("score", 0) >= 1 and not active:
                if started - last_heartbeat > HEARTBEAT_SECONDS:
                    log("full mark already recorded; idle")
                    last_heartbeat = started
            elif not active:
                if started - last_heartbeat > HEARTBEAT_SECONDS:
                    log(f"no chart open (best score {score})")
                    last_heartbeat = started
            else:
                window = str(current.get("deadline") or "open")
                if score >= 1:
                    log("chart open but a full mark is already recorded; leaving it alone")
                else:
                    attempt(state, window, score)
        except Exception as exc:  # keep the loop alive; systemd restarts on hard failures
            state["last_error"] = time.strftime("%Y-%m-%dT%H:%M:%S") + " " + str(exc)[:200]
            save_state(state)
            message = f"{type(exc).__name__}: {exc}"
            log(f"error: {message}")
            if re.search(r"HTTP (401|403)", message):
                auth_failures += 1
                if auth_failures >= 3:
                    log("AUTH FAILURE: GA6 rejected the stored token; the quizSign needs refreshing")
                    (HOME / "ALERT").write_text(time.strftime("%Y-%m-%d %H:%M:%S") + " auth failure: refresh QUIZ_SIGN\n")
                    time.sleep(60)
        elapsed = time.time() - started
        time.sleep(max(1.0, CHECK_SECONDS - elapsed))


if __name__ == "__main__":
    main()
