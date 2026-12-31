"""Export allow-listed benchmark fields and render charts without external packages."""

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / ".pg/full"
PUBLIC = ROOT / "results"
REPORT = PUBLIC / "measurements.json"


def load(name):
    return json.loads((RAW / (name + ".json")).read_text())


def fields(data, keys):
    return {k: data[k] for k in keys.split()}


def collect():
    image = (ROOT / "build-fast/dwsespp4.bin").read_bytes()
    digest = hashlib.sha256(image).hexdigest()
    out = {
        "version": load("A")["after"]["version"],
        "image_bytes": len(image),
        "image_sha256": digest,
        "deployment": {},
    }
    for n in "AB":
        report = load(n)
        if report["sha256"] != digest or report["after"]["version"] != out["version"]:
            raise ValueError(f"{n} does not match the tested image")
        status = report["tested"]
        out["deployment"][n] = {
            "cases": len(report["results"]),
            "internal_min_bytes": status["internal_heap"]["min_free"],
            "psram_min_bytes": status["psram_heap"]["min_free"],
            **fields(status["pg"], "boot_us disk_bytes stack_bytes stack_min_free"),
        }
    out["replay"] = {
        n: fields(row, "transactions changes seconds auto_checkpoints sampled_peak_pages")
        for n, row in load("replay").items()
    }
    out["battery"] = {
        n: [fields(r, "mode batch tps ops_s tx us") for r in load(n + "-battery")["runs"]]
        for n in "AB"
    }
    out["worker_us"] = {n: [r["median"] for r in load(n + "-timing")["times"]] for n in "AB"}
    out["independent"] = [fields(r, "mode seconds wall_tps") for r in load("pair")]
    for name in ["traffic", "traffic-long", "sweep"]:
        out[name] = [
            fields(r, "type queries rows_per_query seconds tx tps rows_s") for r in load(name)
        ]
    for name in ["select-only", "tpcb-like"]:
        data = load(f"sustain-{name}-120")
        elapsed = max(r["end"] for r in data.values()) - min(r["start"] for r in data.values())
        out[name] = {n: fields(r, "tx wall_tps local_tps epochs series") for n, r in data.items()}
        out[name]["elapsed"] = elapsed
        out[name]["tps"] = sum(r["tx"] for r in data.values()) / elapsed
    for name in ["stream-4", "stream-120"]:
        out[name] = [fields(r, "rows tx seconds tps rows_s series") for r in load(name)]
    out["managed"] = [fields(r, "rows seconds tps rows_s") for r in load("replicated")]
    out["native"] = [fields(r, "fsync clients workload seconds tx tps") for r in load("reference")]
    flight = fields(load("flights"), "source sha256 queries rows nodes split")
    (PUBLIC / "flights.json").write_text(json.dumps(flight, indent=2) + "\n")
    REPORT.write_text(json.dumps(out, indent=2) + "\n")
    return out


def panel(title, sub, x, y, high, labels):
    pieces = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="920" height="478" viewBox="0 0 920 478" role="img"><title>{title}</title><desc>{sub}</desc>',
        '<rect width="920" height="478" rx="15" fill="#f7f9fd"/><g font-family="Helvetica,Arial,sans-serif" fill="#142338">',
        f'<text x="42" y="49" font-size="29" font-weight="700">{title}</text>',
        f'<text x="42" y="83" font-size="19">{sub}</text>',
    ]

    def xy(i, val):
        return 92 + 774 * i / (len(x) - 1), 386 - 268 * val / high

    for i in range(5):
        val = i * high / 4
        a, b = xy(0, val)
        pieces.extend(
            [
                f'<path d="M92 {b} H866" stroke="#ccd5e5"/>',
                f'<text font-size="17" text-anchor="end" x="80" y="{b + 6}">{val:,.0f}</text>',
            ]
        )
    for i, v in enumerate(x):
        a, b = xy(i, 0)
        pieces.append(f'<text font-size="17" text-anchor="middle" x="{a}" y="415">{v}</text>')
    for j, values in enumerate(y):
        color = ["#125aca", "#a63e1b"][j]
        dash = ' stroke-dasharray="10,8"' if j else ""
        points = " ".join("{:.1f},{:.1f}".format(*xy(i, v)) for i, v in enumerate(values))
        pieces.append(
            f'<polyline points="{points}" stroke="{color}"{dash} stroke-width="4" fill="none"/>'
        )
        for i, v in enumerate(values):
            a, b = xy(i, v)
            if j:
                pieces.append(
                    f'<rect x="{a - 4}" y="{b - 4}" width="8" height="8" fill="{color}"><title>{v:,.2f}</title></rect>'
                )
            else:
                pieces.append(
                    f'<circle cx="{a}" cy="{b}" r="7" fill="{color}"><title>{v:,.2f}</title></circle>'
                )
        pieces.append(
            f'<text x="{92 + j * 410}" y="454" fill="{color}" font-size="18" font-weight="bold">{labels[j]}</text>'
        )
    return "\n".join(pieces + ["</g></svg>"]) + "\n"


def flight_chart(data):
    queries = {
        "lookup": "Primary key",
        "totals": "Flight totals",
        "route": "JFK to LAX",
        "airlines": "Airline join",
        "delays": "Late by origin/day",
        "top": "Longest delays",
    }
    series = [
        [sum(data["nodes"][n]["times"][k]["wall_ms"] for n in "AB") / 2 for k in queries],
        [data["split"]["wall_ms"][k] for k in queries],
    ]
    scale = 555 / max(map(max, series))
    elements = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="920" height="478" viewBox="0 0 920 478" role="img">',
        "<title>January 2013 NYC flight queries</title>",
        "<desc>Signed round-trip latency in milliseconds. Shorter is faster.</desc>",
        '<rect width="920" height="478" rx="15" fill="#f7f9fd"/>',
        '<g font-family="Helvetica,Arial,sans-serif" font-size="18" fill="#142338">',
        '<text x="36" y="47" font-size="29" font-weight="700">27,004 flights on one or two boards</text>',
        '<text x="36" y="80">Signed round trips in milliseconds, including the host merge for split queries.</text>',
    ]
    for j, (label, color) in enumerate(
        [
            ("One board · mean of A and B medians", "#125aca"),
            ("Split · 13,502 flights per board", "#a63e1b"),
        ]
    ):
        elements.append(
            f'<text x="{36 + 458 * j}" y="451" fill="{color}" font-weight="bold">{label}</text>'
        )
        for i, name in enumerate(queries.values()):
            y = 105 + 54 * i + 21 * j
            if not j:
                elements.append(f'<text x="36" y="{y + 25}">{name}</text>')
            value = series[j][i]
            width = value * scale
            elements.append(
                f'<rect x="220" y="{y}" width="{width:.2f}" height="16" rx="3" fill="{color}"/>'
            )
            elements.append(
                f'<text x="{231 + width:.2f}" y="{y + 14}" fill="{color}">{value:.2f}</text>'
            )
    return "\n".join(elements + ["</g></svg>"]) + "\n"


def queue_chart(rows):
    pieces = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="920" height="478" viewBox="0 0 920 478" role="img">',
        '<title>Throughput and wait time for two ESP32-P4 queues</title>',
        '<desc>Each reader submits one indexed lookup and waits for the result. Both boards return up to 128 answers per signed request.</desc>',
        '<rect width="920" height="478" rx="15" fill="#f7f9fd"/>',
        '<g font-family="Helvetica,Arial,sans-serif" font-size="18" fill="#142338">',
        '<text x="36" y="48" font-size="28" font-weight="bold">Longer queues, little extra throughput</text>',
        '<text x="36" y="85">Host readers</text><text x="36" y="107">per board</text>',
        '<text x="175" y="97" fill="#125aca" font-weight="bold">Verified reads/s · both boards</text>',
        '<text x="556" y="97" fill="#a63e1b" font-weight="bold">95th percentile latency · ms</text>',
    ]
    for i, row in enumerate(rows):
        y = 140 + i * 39
        pieces.append(f'<text x="123" y="{y}" text-anchor="end">{row["tasks_per_board"]:,}</text>')
        for key, x, color in [("reads_s", 175, "#125aca"), ("p95_ms", 556, "#a63e1b")]:
            value = row[key]
            width = 246 * value / max(r[key] for r in rows)
            pieces.append(f'<rect x="{x}" y="{y-16}" width="{width:.1f}" height="19" rx="3" fill="{color}"/>')
            label = f"{value:,.0f}" if key == "reads_s" else f"{value:.1f}"
            pieces.append(f'<text x="{x+315}" y="{y}" text-anchor="end">{label}</text>')
    pieces.append('<text x="36" y="454" font-size="17">One connection per board. Each reader waits for its answer before requesting another.</text>')
    return "\n".join(pieces + ["</g></svg>"]) + "\n"


def render(data):
    flights = json.loads((PUBLIC / "flights.json").read_text())
    (PUBLIC / "flights.svg").write_text(flight_chart(flights))
    queue = json.loads((PUBLIC / "capacity/queue.json").read_text())
    (PUBLIC / "queue.svg").write_text(queue_chart(queue["results"]))
    sweep = data["sweep"]

    def draw(name, *args):
        (PUBLIC / (name + ".svg")).write_text(panel(*args))

    draw(
        "sweep",
        "Prepared reads over signed HTTP",
        "Both boards combined. Three seconds per setting. Horizontal spacing is categorical.",
        [r["queries"] for r in sweep],
        [[r["tps"] for r in sweep]],
        (1 + int(max(row["tps"] for row in sweep) / 1000)) * 1000,
        ["Point reads/s by statements per request"],
    )
    writes = data["stream-4"]
    top = max(r["rows_s"] for r in writes)
    draw(
        "replication",
        "Two-phase updates across both boards",
        "One set update per transaction. Both copies checked. Four seconds per setting.",
        [r["rows"] for r in writes],
        [[r["rows_s"] for r in writes]],
        (1 + int(top / 2000)) * 2000,
        ["Replicated rows/s by rows per commit"],
    )
    mixed = data["tpcb-like"]
    lines = [mixed[n]["series"] for n in "AB"]
    # Use overlapping nominal ten-second windows only. Exact endpoints are in the JSON.
    count = min(len(line) for line in lines)
    draw(
        "mixed",
        "Two minutes of independent mixed transactions",
        "Wall TPS by ten-second interval, including signing, checkpoints and vacuum.",
        [i * 10 for i in range(1, count)],
        [[r["wall_tps"] for r in line[1:count]] for line in lines],
        800,
        ["A · TPS by elapsed seconds", "B · TPS by elapsed seconds"],
    )
    draw(
        "thermal",
        "Die temperature under mixed load",
        "On-chip readings in °C at roughly ten-second intervals, one worker per board.",
        [i * 10 for i in range(count)],
        [[r["die_c"] for r in line[:count]] for line in lines],
        60,
        ["A · °C by elapsed seconds", "B · °C by elapsed seconds"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--collect",
        action="store_true",
        help="replace published data using this worktree's raw logs",
    )
    PUBLIC.mkdir(exist_ok=True)
    render(collect() if parser.parse_args().collect else json.loads(REPORT.read_text()))
