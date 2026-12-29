#!/usr/bin/env python3
"""SurvivorBench: repeatable benchmarks for Star Wars Jedi: Survivor.

Standard library only. `run` and `install` need Windows; `report` works anywhere.
"""
import argparse, csv, ctypes, hashlib, html, json, os, re, shutil, statistics
import subprocess, sys, time, uuid
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
GAME_EXE = "JediSurvivor.exe"
SESSION = "SurvivorBench"
CONFIG = HERE / "config.json"
MAX_CONFIGS = 8


class BenchError(Exception):
    pass


# ---------------------------------------------------------------- statistics

def read_presentmon(path):
    """Return [(start time in QPC ms, frame ms, GPU busy ms or None)] for the busiest swap chain."""
    chains = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        cols = reader.fieldnames or []
        start = next((c for c in ("CPUStartQPCTimeInMs", "CPUStartQPCTime") if c in cols), None)
        frame = next((c for c in ("MsBetweenPresents", "FrameTime") if c in cols), None)
        gpu = next((c for c in ("MsGPUBusy", "GPUBusy") if c in cols), None)
        if not start or not frame:
            raise BenchError(f"{path}: unexpected PresentMon columns; use PresentMon 2.x")
        for row in reader:
            try:
                item = (float(row[start]), float(row[frame]))
            except (TypeError, ValueError):
                continue  # NA, or a last line cut off when capture stopped
            try:
                item += (float(row[gpu]),) if gpu else (None,)
            except (TypeError, ValueError):
                item += (None,)
            if item[1] > 0:
                chains.setdefault(row.get("SwapChainAddress"), []).append(item)
    if not chains:
        raise BenchError(f"{path}: PresentMon captured no frames")
    return max(chains.values(), key=len)


def percentile(ordered, q):
    pos = (len(ordered) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def slowest_avg_fps(ordered, share):
    worst = ordered[-max(1, round(len(ordered) * share)):]
    return 1000 / statistics.fmean(worst)


def find_hitches(frames):
    """Frames over twice the median of their neighbours, and at least 8 ms slower."""
    ms = [f[1] for f in frames]
    out = []
    for i, v in enumerate(ms):
        if v < 16:
            continue
        med = statistics.median(ms[max(0, i - 15):i + 16])
        if v > 2 * med and v - med > 8:
            out.append([round(frames[i][0], 3), round(v, 2)])
    return out


def split_sections(frames, sections):
    """sections: [(start seconds, name)]. Whole-route averages hide a slow town behind a fast canyon."""
    out = []
    for i, (t0, name) in enumerate(sections):
        t1 = sections[i + 1][0] if i + 1 < len(sections) else float("inf")
        part = [f for f in frames if t0 <= f[0] < t1]
        if len(part) < 20:
            continue
        ms = sorted(f[1] for f in part)
        out.append({"name": name, "start": t0, "avg_fps": 1000 / statistics.fmean(ms),
                    "low1_fps": slowest_avg_fps(ms, 0.01), "worst_ms": ms[-1],
                    "hitches": len(find_hitches(part)), "gpu_idle_pct": gpu_idle_pct(part)})
    return out


def gpu_idle_pct(frames):
    """Share of frames where the GPU was busy for under 85% of the frame, so something else held it up."""
    known = [f for f in frames if f[2] is not None]
    if len(known) < 0.5 * len(frames):
        return None
    return 100 * sum(f[2] < 0.85 * f[1] for f in known) / len(known)


def analyse(frames, ticks, duration, sections=()):
    """frames: [(seconds since flight start, ms, GPU busy ms or None)]"""
    ms = sorted(f[1] for f in frames)
    hitches = find_hitches(frames)
    buckets = {}
    for t, v, _ in frames:
        b = int(t / 0.5)
        buckets[b] = max(buckets.get(b, 0), v)
    return {
        "frames": len(ms),
        "avg_fps": 1000 / statistics.fmean(ms),
        "p99_fps": 1000 / percentile(ms, 0.99),
        "low1_fps": slowest_avg_fps(ms, 0.01),
        "low01_fps": slowest_avg_fps(ms, 0.001),
        "median_ms": percentile(ms, 0.5),
        "worst_ms": ms[-1],
        "hitches": hitches,
        "gpu_idle_pct": gpu_idle_pct(frames),
        "sections": split_sections(frames, sections),
        "engine_fps": ticks / duration,
        "presents_per_tick": len(ms) / max(1, ticks),
        "timeline": [[b * 0.5, round(v, 2)] for b, v in sorted(buckets.items())],
    }


METRICS = ("avg_fps", "p99_fps", "low1_fps", "low01_fps", "engine_fps", "worst_ms")


def summarise(runs):
    good = [r for r in runs if r["valid"]]
    out = {"valid_runs": len(good), "total_runs": len(runs)}
    if not good:
        return out
    for m in METRICS:
        vals = [r["stats"][m] for r in good]
        med = statistics.median(vals)
        out[m] = {"median": med, "min": min(vals), "max": max(vals),
                  "spread_pct": 100 * (max(vals) - min(vals)) / med}
    out["hitches"] = statistics.median(len(r["stats"]["hitches"]) for r in good)
    out["gpu_idle_pct"] = median_known(r["stats"]["gpu_idle_pct"] for r in good)
    out["sections"] = []
    for sec in good[0]["stats"]["sections"]:
        same = [x for r in good for x in r["stats"]["sections"] if x["start"] == sec["start"]]
        out["sections"].append({"name": sec["name"], **{
            k: median_known(x[k] for x in same) for k in ("avg_fps", "low1_fps", "worst_ms", "hitches", "gpu_idle_pct")}})
    out["frame_generation"] = statistics.median(r["stats"]["presents_per_tick"] for r in good) > 1.5
    # Hitches at the same spot in most runs belong to the game, not to background noise.
    out["repeat_hitches"] = repeat_hitches([r["stats"]["hitches"] for r in good])
    grid = {}
    for r in good:
        for t, v in r["stats"]["timeline"]:
            grid.setdefault(t, []).append(v)
    out["timeline"] = [[t, statistics.median(v)] for t, v in sorted(grid.items())]
    return out


def median_known(values):
    known = [v for v in values if v is not None]
    return statistics.median(known) if known else None


def repeat_hitches(per_run, window=0.5):
    if len(per_run) < 2:
        return []
    events = sorted((t, ms, i) for i, run in enumerate(per_run) for t, ms in run)
    out, i = [], 0
    while i < len(events):
        group = [e for e in events[i:] if e[0] - events[i][0] <= window]
        seen = {e[2] for e in group}
        if len(seen) >= 2 and len(seen) * 3 >= len(per_run) * 2:
            out.append({"t": round(statistics.median(e[0] for e in group), 2),
                        "ms": round(max(e[1] for e in group), 1), "runs": len(seen)})
        i += len(group)
    return out


# ---------------------------------------------------------------- game side

def need_windows():
    if os.name != "nt":
        raise BenchError("this command only works on Windows")


def qpc_ms():
    c, f = ctypes.c_int64(), ctypes.c_int64()
    ctypes.windll.kernel32.QueryPerformanceCounter(ctypes.byref(c))
    ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(f))
    return c.value * 1000 / f.value


def mod_dir():
    try:
        path = Path(json.loads(CONFIG.read_text("utf-8"))["mod_dir"])
    except (OSError, ValueError, KeyError):
        raise BenchError("not installed yet: run `install` first") from None
    if not (path / "Scripts" / "main.lua").exists():
        raise BenchError(f"mod is missing from {path}: run `install` again")
    return path


def install(game):
    game = Path(game)
    win64 = next((p for p in (game, game / "SwGame/Binaries/Win64") if (p / GAME_EXE).exists()), None)
    # The Steam/EA root holds a launcher with a similar name, so prefer the real one.
    if (game / "SwGame/Binaries/Win64").is_dir():
        win64 = game / "SwGame/Binaries/Win64"
    if not win64:
        raise BenchError(f"{GAME_EXE} not found in {game}")
    mods = next((p for p in (win64 / "ue4ss/Mods", win64 / "Mods") if p.is_dir()), None)
    if not mods:
        raise BenchError(f"UE4SS is not installed in {win64} (see README, step 1)")
    target = mods / "SurvivorBench"
    keep_config = target / "Scripts/config.lua"
    saved = keep_config.read_bytes() if keep_config.exists() else None
    shutil.copytree(HERE / "mod/SurvivorBench", target, dirs_exist_ok=True)
    if saved is not None:
        keep_config.write_bytes(saved)
    for sub in ("routes", "ipc"):
        (target / sub).mkdir(exist_ok=True)
    exe = next(iter(sorted(win64.glob("*.exe"), key=lambda p: -p.stat().st_size)))
    CONFIG.write_text(json.dumps({"mod_dir": str(target), "game_exe": str(exe)}, indent=2), "utf-8")
    print(f"Installed to {target}\nGame executable: {exe.name}")


def find_presentmon(given):
    if given:
        if not Path(given).is_file():
            raise BenchError(f"{given} does not exist")
        return Path(given)
    found = sorted(HERE.glob("PresentMon*.exe"))
    if not found:
        raise BenchError(f"put PresentMon-2.x-x64.exe in {HERE} (see README)")
    return found[-1]


class Events:
    """Follows the mod's event log from its current end."""

    def __init__(self, path):
        self.path, self.buf = path, ""
        self.pos = path.stat().st_size if path.exists() else 0

    def poll(self):
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                data = f.read()
        except OSError:
            return []
        self.pos += len(data)
        self.buf += data.decode("utf-8", "replace")
        *lines, self.buf = self.buf.split("\n")
        return [tuple(x.rstrip("\r").split("\t", 2)) for x in lines if x.count("\t") >= 2]


def wait_event(events, run_id, names, timeout, clock=qpc_ms):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for eid, name, fields in events.poll():
            now = clock()
            if eid != run_id:
                continue
            data = {"msg": fields[4:]} if name == "error" else (
                {"settings": fields[9:]} if name == "accepted" else dict(p.split("=", 1) for p in fields.split(";")))
            if name == "error":
                raise BenchError(f"game reported: {data['msg']}")
            if name in names:
                return data, now
        time.sleep(0.004)
    raise BenchError(f"no '{names[0]}' from the game within {timeout:.0f} s. Is the level loaded and the mod active?")


def one_flight(mod, route, settle, duration):
    run_id = uuid.uuid4().hex[:12]
    events = Events(mod / "ipc/events.log")
    (mod / "ipc/cancel.txt").unlink(missing_ok=True)
    tmp = mod / "ipc/request.tmp"
    tmp.write_text(f"{run_id}\t{route}\t{settle}\n", "utf-8")
    os.replace(tmp, mod / "ipc/request.txt")
    try:
        accepted, _ = wait_event(events, run_id, ["accepted"], 20)
        _, began = wait_event(events, run_id, ["begin"], settle + 30)
        end, _ = wait_event(events, run_id, ["end"], duration + 60)
    except BaseException:
        (mod / "ipc/request.txt").unlink(missing_ok=True)
        (mod / "ipc/cancel.txt").write_text("x")
        raise
    return began, float(end["elapsed"]), int(end["ticks"]), int(end["paused"]), accepted["settings"]


def start_capture(presentmon, exe_name, out):
    proc = subprocess.Popen(
        [str(presentmon), "--process_name", exe_name, "--output_file", str(out), "--qpc_time_ms",
         "--session_name", SESSION, "--stop_existing_session", "--no_console_stats", "--no_track_input"],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    time.sleep(1.5)
    if proc.poll() is not None:
        raise BenchError("PresentMon did not start. Open the terminal as administrator.\n" + proc.stderr.read().strip())
    return proc


def stop_capture(presentmon, proc):
    if proc.poll() is None:
        subprocess.run([str(presentmon), "--session_name", SESSION, "--terminate_existing_session"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        proc.wait(15)
    except subprocess.TimeoutExpired:
        proc.kill()


def system_info():
    ps = ("$g=(Get-CimInstance Win32_VideoController|%{$_.Name+' ('+$_.DriverVersion+')'}) -join ', ';"
          "$c=(Get-CimInstance Win32_Processor).Name;$o=Get-CimInstance Win32_OperatingSystem;"
          "@{gpu=$g;cpu=\"$c\".Trim();ram_gb=[math]::Round($o.TotalVisibleMemorySize/1MB);os=$o.Caption+' '+$o.BuildNumber}|ConvertTo-Json")
    try:
        done = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30)
        return json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}


def read_route(path):
    """Return (duration, [(start seconds, section name)])."""
    sections = []
    for line in path.read_text("utf-8").splitlines():
        if line.startswith("# section,"):
            _, t, name = line.split(",", 2)
            sections.append((float(t), name.strip()))
    rows = [l for l in path.read_text("utf-8").splitlines() if l and not l.startswith("#")]
    if len(rows) < 2:
        raise BenchError(f"{path.name} has no route points")
    return float(rows[-1].split(",")[0]) - float(rows[0].split(",")[0]), sections


def run(args):
    need_windows()
    mod, presentmon = mod_dir(), find_presentmon(args.presentmon)
    exe = Path(json.loads(CONFIG.read_text("utf-8"))["game_exe"])
    route = args.route
    if not route:
        try:
            route = (mod / "routes/latest.txt").read_text("utf-8").strip()
        except OSError:
            raise BenchError("no route yet: press F7 in the game to record one") from None
    if not re.fullmatch(r"[\w-]+", route, re.ASCII):
        raise BenchError("route names may only use letters, digits, _ and -")
    route_file = mod / f"routes/{route}.csv"
    if not route_file.exists():
        raise BenchError(f"route {route} does not exist")
    duration, sections = read_route(route_file)

    label = re.sub(r"[^\w.-]+", "_", args.label)
    out = HERE / "results" / f"{datetime.now():%Y%m%d-%H%M%S}_{label}"
    out.mkdir(parents=True)
    st = exe.stat()
    doc = {"schema": 1, "label": args.label, "created": datetime.now().isoformat(timespec="seconds"),
           "route": route, "route_sha": hashlib.sha256(route_file.read_bytes()).hexdigest()[:12],
           "duration": duration, "settle": args.settle, "game_build": f"{st.st_size}-{int(st.st_mtime)}", "system": system_info(), "runs": []}

    print(f"Route {route}, {duration:.0f} s, a first pass + {args.runs} measured runs.")
    print("Switch to the game now and leave mouse and keyboard alone.")
    for s in range(args.countdown, 0, -1):
        print(f"\r  starting in {s:2d} s ", end="", flush=True)
        time.sleep(1)
    print()
    # Pass 0 meets cold shaders and unloaded areas. It is kept apart from the averages, not thrown away.
    for n in range(args.runs + 1):
        raw = out / f"run_{n:02d}.csv"
        proc = start_capture(presentmon, exe.name, raw)
        try:
            began, elapsed, ticks, paused, settings = one_flight(mod, route, args.settle, duration)
            time.sleep(0.5)
        finally:
            stop_capture(presentmon, proc)
        frames = [((t - began) / 1000, ms, gpu) for t, ms, gpu in read_presentmon(raw) if 0 <= t - began <= elapsed * 1000]
        problems = []
        if paused:
            problems.append("game was paused")
        if len(frames) < 0.8 * ticks or len(frames) < 100:
            problems.append("PresentMon missed frames")
        stats = analyse(frames, ticks, elapsed, sections) if frames else None
        shown = f"{stats['avg_fps']:.1f} fps, 1% low {stats['low1_fps']:.1f}, {len(stats['hitches'])} hitches" if stats else "no frames"
        if n == 0:
            doc["first_pass"] = {"problems": problems, "stats": stats}
            print(f"  first pass: {shown}" + (f"  ({', '.join(problems)})" if problems else ""))
            continue
        doc["runs"].append({"valid": not problems, "problems": problems, "settings": settings, "stats": stats})
        if len({r["settings"] for r in doc["runs"]}) > 1:
            doc["runs"][-1]["valid"] = False
            doc["runs"][-1]["problems"].append("settings changed between runs")
        doc["summary"] = summarise(doc["runs"])
        (out / "result.json").write_text(json.dumps(doc, indent=1), "utf-8")
        problems = doc["runs"][-1]["problems"]
        print(f"  run {n}: {shown}" + (f"  INVALID: {', '.join(problems)}" if problems else ""))
    write_report([doc], out / "report.html")
    print(f"Report: {out / 'report.html'}")


# ---------------------------------------------------------------- report

def parse_settings(text):
    return dict(p.split("=", 1) for p in text.split(";") if "=" in p)


def differences(docs):
    """Everything that makes these results not directly comparable."""
    out = []
    first = docs[0]
    for d in docs[1:]:
        pair = f"{first['label']} vs {d['label']}"
        if d["route_sha"] != first["route_sha"]:
            out.append((pair, "Route", first["route"], d["route"]))
        if d["settle"] != first["settle"]:
            out.append((pair, "Settle time", first["settle"], d["settle"]))
        if d["game_build"] != first["game_build"]:
            out.append((pair, "Game build", first["game_build"], d["game_build"]))
        for k in ("gpu", "cpu", "ram_gb", "os"):
            a, b = first["system"].get(k), d["system"].get(k)
            if a != b:
                out.append((pair, k, a, b))
        a, b = (parse_settings(x["runs"][0]["settings"]) for x in (first, d))
        if not a or not b:
            out.append((pair, "Game settings", "could not be read" if not a else "read", "could not be read" if not b else "read"))
        else:
            out += [(pair, k, a.get(k, "-"), b.get(k, "-")) for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)]
    return out


def write_report(docs, path):
    e = lambda x: html.escape(str(x))
    shown = [d for d in docs if d["summary"]["valid_runs"]]
    rows = []
    for d in docs:
        s = d["summary"]
        if not s["valid_runs"]:
            rows.append(f"<tr><th>{e(d['label'])}</th><td colspan=8>No valid runs</td></tr>")
            continue
        cell = lambda m: f"<td>{s[m]['median']:.1f}<small>±{s[m]['spread_pct'] / 2:.1f}%</small></td>"
        rows.append(f"<tr><th>{e(d['label'])}</th>" + "".join(cell(m) for m in ("avg_fps", "p99_fps", "low1_fps", "low01_fps", "engine_fps"))
                    + f"<td>{s['worst_ms']['median']:.0f} ms</td><td>{s['hitches']:g}</td><td>{s['valid_runs']}/{s['total_runs']}</td></tr>")
    notes = [f"{d['label']}: frame generation is on. Average FPS includes generated frames; Engine FPS does not."
             for d in shown if d["summary"]["frame_generation"]]
    notes += [f"{d['label']}: run {i} not counted ({', '.join(r['problems'])})."
              for d in docs for i, r in enumerate(d["runs"], 1) if not r["valid"]]
    diffs = differences(docs) if len(docs) > 1 else []
    if len(docs) > 1:
        diff_html = "<h2>What differs between these results</h2>" + (
            "<div class=scroll><table><tr><th>Pair<th class=l>Item<th class=l>First<th class=l>Second</tr>" + "".join(
                "<tr>" + "".join(f"<td class=l>{e(c)}</td>" for c in row) + "</tr>" for row in diffs) + "</table></div>"
            if diffs else "<p>Nothing: same route, game build, system and readable game settings.</p>")
    else:
        diff_html = ""
    hitch = "".join(f"<tr><td class=l>{e(d['label'])}</td><td>{h['t']:.1f} s</td><td>{h['ms']:.0f} ms</td><td>{h['runs']}/{d['summary']['valid_runs']}</td></tr>"
                    for d in shown for h in d["summary"]["repeat_hitches"])
    hitch_html = ("<div class=scroll><table><tr><th>Result<th>Time on route<th>Worst<th>Seen in runs</tr>" + hitch + "</table></div>"
                  if hitch else "<p>None found.</p>")
    num = lambda v, f: "-" if v is None else format(v, f)
    sec_rows = "".join(
        f"<tr><td class=l>{e(x['name'])}</td><td class=l>{e(d['label'])}</td><td>{x['avg_fps']:.1f}</td><td>{x['low1_fps']:.1f}</td>"
        f"<td>{x['worst_ms']:.0f} ms</td><td>{x['hitches']:g}</td><td>{num(None if d['summary']['frame_generation'] else x['gpu_idle_pct'], '.0f')}%</td></tr>".replace("-%", "-")
        for i in range(max((len(d["summary"]["sections"]) for d in shown), default=0))
        for d in shown for x in d["summary"]["sections"][i:i + 1])
    sec_html = ("<h2>By section</h2><div class=scroll><table><tr><th>Section<th class=l>Result<th>Average FPS<th>1% low<th>Worst frame<th>Hitches<th>GPU waiting</tr>"
                + sec_rows + "</table></div><p class=dim>GPU waiting: share of frames where the GPU was busy under 85% of the time. "
                "High means the CPU, or a frame cap or VSync, is the limit. Not shown with frame generation.</p>") if sec_rows else ""
    cold = "".join(
        f"<tr><td class=l>{e(d['label'])}</td><td>{f['low1_fps']:.1f}</td><td>{d['summary']['low1_fps']['median']:.1f}</td>"
        f"<td>{f['worst_ms']:.0f} ms</td><td>{d['summary']['worst_ms']['median']:.0f} ms</td><td>{len(f['hitches'])}</td><td>{d['summary']['hitches']:g}</td></tr>"
        for d in shown if (f := (d.get("first_pass") or {}).get("stats")) and not d["first_pass"]["problems"])
    cold_html = ("<h2>First pass against later runs</h2><div class=scroll><table><tr><th>Result<th>1% low, first<th>later<th>Worst frame, first<th>later<th>Hitches, first<th>later</tr>"
                 + cold + "</table></div><p class=dim>A much worse first pass points to shader compilation or first-time loading. "
                 "It only counts as cold if the game was freshly started and the route not yet visited.</p>") if cold else ""
    d0 = docs[0]
    data = json.dumps([{"label": d["label"], "line": d["summary"]["timeline"]} for d in shown]).replace("<", "\\u003c")
    path.write_text(TEMPLATE.replace("@@TITLE@@", e(" vs ".join(d["label"] for d in docs)))
                    .replace("@@META@@", e(" · ".join(str(x) for x in (d0["system"].get("gpu"), d0["system"].get("cpu"), f"route {d0['route']} ({d0['duration']:.0f} s)") if x)))
                    .replace("@@ROWS@@", "".join(rows)).replace("@@NOTES@@", "".join(f"<p class=note>⚠ {e(n)}</p>" for n in notes))
                    .replace("@@HITCHES@@", hitch_html).replace("@@DIFF@@", diff_html).replace("@@SECTIONS@@", sec_html).replace("@@COLD@@", cold_html).replace("@@DATA@@", data), "utf-8")


TEMPLATE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>@@TITLE@@ - SurvivorBench</title><style>
:root{color-scheme:light dark;--bg:#fff;--ink:#191919;--dim:#666;--line:#e4e4e4;
--s1:#257de0;--s2:#f47230;--s3:#00b894;--s4:#f2a600;--s5:#ee7fac;--s6:#008a17;--s7:#6a4ce2;--s8:#ec4647}
@media(prefers-color-scheme:dark){:root{--bg:#191919;--ink:#efefef;--dim:#9c9c9c;--line:#333;
--s1:#338ced;--s2:#e76624;--s3:#00a888;--s4:#d28e05;--s5:#e24d8b;--s6:#0aac23;--s7:#9887ef;--s8:#eb6263}}
body{background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,sans-serif;max-width:1040px;margin:32px auto;padding:0 20px}
h1{font-size:24px;margin:0}h2{font-size:17px;margin:32px 0 8px}p{margin:6px 0}.dim,small{color:var(--dim)}small{margin-left:5px}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}th{font-weight:600}
th:first-child,.l{text-align:left}#legend span{margin-right:16px}#legend i{display:inline-block;width:14px;height:3px;margin-right:6px;vertical-align:middle}
#plot{position:relative}svg{display:block;width:100%}svg text{fill:var(--dim);font-size:12px}
#tip{position:absolute;pointer-events:none;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:6px 10px;font-size:13px;display:none;white-space:nowrap}
</style></head><body><h1>@@TITLE@@</h1><p class="dim">@@META@@</p>
<h2>Results</h2><div class="scroll"><table><tr><th>Result<th>Average FPS<th>P99 FPS<th>1% low<th>0.1% low<th>Engine FPS<th>Worst frame<th>Hitches<th>Valid runs</tr>@@ROWS@@</table></div>
<p class="dim">Median of the valid runs; ± is half the gap between best and worst run. Treat differences smaller than that as noise.</p>@@NOTES@@
@@SECTIONS@@
<h2>Slowest frame along the route (ms, lower is better)</h2><div id="legend"></div><div id="plot"></div>
<h2>Hitches that repeat at the same spot</h2><p class="dim">Seen in at least two thirds of the runs, so the game is the likely cause, not background activity.</p>@@HITCHES@@
@@COLD@@
@@DIFF@@
<script>
const data=@@DATA@@,plot=document.getElementById('plot'),W=1000,H=300,L=44,B=26,T=10;
const esc=s=>s.replace(/[&<]/g,c=>c=='&'?'&amp;':'&lt;');
if(data.length){
 const xs=data.flatMap(d=>d.line.map(p=>p[0])),mx=Math.max(...xs,1),top=Math.max(...data.flatMap(d=>d.line.map(p=>p[1])));
 const st=[5,10,20,25,50,100,200,500,1000].find(s=>top/s<=5)||2000,my=Math.ceil(top/st)*st;
 const X=t=>L+t/mx*(W-L-10),Y=v=>T+(1-v/my)*(H-T-B);
 let g='';for(let v=0;v<=my;v+=st)g+=`<line x1="${L}" x2="${W-10}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--line)"/><text x="${L-8}" y="${Y(v)+4}" text-anchor="end">${v}</text>`;
 const xt=[1,2,5,10,30,60].find(s=>mx/s<=10)||120;for(let t=0;t<=mx;t+=xt)g+=`<text x="${X(t)}" y="${H-6}" text-anchor="middle">${t} s</text>`;
 data.forEach((d,i)=>g+=`<polyline fill="none" stroke="var(--s${i+1})" stroke-width="2" stroke-linejoin="round" points="${d.line.map(p=>X(p[0])+','+Y(p[1])).join(' ')}"/>`);
 plot.innerHTML=`<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Slowest frame per half second along the route">${g}<line id="cur" y1="${T}" y2="${H-B}" stroke="var(--dim)" visibility="hidden"/></svg><div id="tip"></div>`;
 if(data.length>1)document.getElementById('legend').innerHTML=data.map((d,i)=>`<span><i style="background:var(--s${i+1})"></i>${esc(d.label)}</span>`).join('');
 const tip=document.getElementById('tip'),cur=document.getElementById('cur');
 plot.onpointermove=ev=>{const r=plot.getBoundingClientRect(),t=Math.max(0,Math.min(mx,Math.round(((ev.clientX-r.left)/r.width*W-L)/(W-L-10)*mx*2)/2));
  cur.setAttribute('x1',X(t));cur.setAttribute('x2',X(t));cur.setAttribute('visibility','visible');
  tip.innerHTML=t.toFixed(1)+' s'+data.map(d=>{const p=d.line.find(p=>p[0]==t);return '<br>'+esc(d.label)+': '+(p?p[1].toFixed(1)+' ms':'-')}).join('');
  tip.style.display='block';const x=ev.clientX-r.left;tip.style.top='10px';tip.style.left=(x>r.width/2?x-tip.offsetWidth-14:x+14)+'px'};
 plot.onpointerleave=()=>{tip.style.display='none';cur.setAttribute('visibility','hidden')};
}</script></body></html>"""


def report(folders, out):
    if len(folders) > MAX_CONFIGS:
        raise BenchError(f"compare at most {MAX_CONFIGS} results at once")
    docs = []
    for f in folders:
        try:
            docs.append(json.loads((Path(f) / "result.json").read_text("utf-8")))
        except (OSError, ValueError) as err:
            raise BenchError(f"cannot read a result in {f}: {err}") from None
    out = Path(out)
    write_report(docs, out)
    print(f"Report: {out.resolve()}")


def main():
    p = argparse.ArgumentParser(description="Repeatable benchmarks for Star Wars Jedi: Survivor")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("install", help="copy the mod into the game's UE4SS folder")
    a.add_argument("game", help="the game's install folder")
    a = sub.add_parser("run", help="fly a route and measure it")
    a.add_argument("--label", required=True, help="name for this result, e.g. 'RT off'")
    a.add_argument("--route", help="route name (default: the last one recorded)")
    a.add_argument("--runs", type=int, default=3)
    a.add_argument("--settle", type=float, default=8, help="seconds to wait at the start of the route")
    a.add_argument("--countdown", type=int, default=10)
    a.add_argument("--presentmon", help="path to the PresentMon console exe")
    a = sub.add_parser("report", help="compare result folders")
    a.add_argument("folders", nargs="+")
    a.add_argument("--out", default="comparison.html")
    args = p.parse_args()
    try:
        if args.cmd == "install":
            install(args.game)
        elif args.cmd == "run":
            if args.runs < 1:
                raise BenchError("--runs must be at least 1")
            run(args)
        else:
            report(args.folders, args.out)
    except BenchError as err:
        sys.exit(f"error: {err}")
    except KeyboardInterrupt:
        sys.exit("cancelled")


if __name__ == "__main__":
    main()
