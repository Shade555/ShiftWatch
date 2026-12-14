"""Event-time analytics. At most one cell's raw history is materialized at once."""

from collections import defaultdict
from statistics import fmean

from .store import DAY, SLOTS, START, STEP, database

# Eight characters keep a complete two-day state map small on the wire.
STATES = [
    "Missing",
    "Healthy",
    "Down",
    "Planned outage",
    "Sleeping suspect",
    "Decommissioned",
    "Partial",
]
MISSING, HEALTHY, DOWN, PLANNED, SLEEP, RETIRED, PARTIAL = map(str, range(7))


def runs(mask, minimum):
    start = None
    for i, active in enumerate([*mask, False]):
        if active and start is None:
            start = i
        if not active and start is not None:
            if i - start >= minimum:
                yield start, i
            start = None


def cell_series(db, cid, multiplier):
    volume, users, prb, avail = ([None] * SLOTS for _ in range(4))
    reliable = [False] * SLOTS
    prev = prev_slot = None
    resets = 0
    for t, counter, raw, connected, seconds in db.execute(
        "SELECT slot,counter,prb,users,avail FROM readings WHERE cell_id=? ORDER BY slot", (cid,)
    ):
        reset = prev is not None and counter < prev
        delta = 0 if prev is None else counter if reset else counter - prev
        resets += reset
        volume[t], users[t], avail[t] = delta, connected, seconds
        prb[t] = None if raw is None else raw * multiplier
        reliable[t] = prev_slot == t - 1 and not reset
        prev, prev_slot = counter, t
    return dict(volume=volume, users=users, prb=prb, avail=avail, reliable=reliable, resets=resets)


def mean(values):
    present = [x for x in values if x is not None]
    return round(fmean(present), 3) if present else None


def sleep_episodes(series, retired, maintenance, rules):
    volume, avail, reliable = (series[k] for k in ("volume", "avail", "reliable"))
    mask = [False] * SLOTS
    for t in range(DAY, SLOTS):
        b = t - DAY
        if retired is not None and t >= retired:
            continue
        if not (reliable[t] and reliable[b] and avail[t] == avail[b] == STEP):
            continue
        if any(a < (k + 1) * STEP and k * STEP < z for a, z, _ in maintenance for k in (t, b)):
            continue
        mask[t] = (
            volume[b] >= rules.sleep_min_baseline_bytes
            and volume[t] <= rules.sleep_max_ratio * volume[b]
        )
    episodes = []
    for a, z in runs(mask, rules.sleep_min_intervals):
        start, end = a - DAY, z - DAY
        base, observed = sum(volume[start:end]), sum(volume[a:z])
        episodes.append(
            dict(
                start=a,
                end=z,
                minutes=(z - a) * 5,
                baseline=base,
                observed=observed,
                suppression=round(100 * (1 - observed / base), 2),
                availability=mean(avail[a:z]),
                users=mean(series["users"][a:z]),
                baseline_users=mean(series["users"][start:end]),
                prb=mean(series["prb"][a:z]),
                baseline_prb=mean(series["prb"][start:end]),
            )
        )
    return episodes


def merge_site(spans, windows):
    merged = []
    for a, z, cid in sorted(spans):
        if not merged or a >= merged[-1]["end"]:
            merged.append(dict(start=a, end=z, evidence=[]))
        incident = merged[-1]
        incident["end"] = max(z, incident["end"])
        incident["evidence"].append(dict(cell=cid, start=a, end=z))
    for inc in merged:
        ticket = next(
            (
                ticket
                for a, z, ticket in windows
                if a <= inc["start"] * STEP and inc["end"] * STEP <= z
            ),
            None,
        )
        inc.update(
            ticket=ticket,
            classification="Planned" if ticket else "Unplanned",
            minutes=(inc["end"] - inc["start"]) * 5,
            cells=sorted({e["cell"] for e in inc["evidence"]}),
        )
    return merged


def analyze(path, metrics, rules):
    windows, spans = defaultdict(list), defaultdict(list)
    cells, suspects, incidents = [], [], []
    timelines = {}
    volume = [0] * SLOTS
    prb_sum = 0
    prb_n = resets = 0
    with database(path, readonly=True) as db:
        for ticket, site, a, z in db.execute(
            "SELECT ticket,site,start_sec,end_sec FROM maintenance ORDER BY ticket"
        ):
            windows[site].append((a, z, ticket))
        inventory = db.execute(
            "SELECT cell_id,site,cluster,vendor,band,retired FROM cells ORDER BY cluster,site,cell_id"
        )
        for cid, site, cluster, vendor, band, retired in inventory:
            meta = dict(
                cell=cid, site=site, cluster=cluster, vendor=vendor, band=band, retired=retired
            )
            cells.append(meta)
            s = cell_series(db, cid, rules.prb_multipliers[vendor])
            resets += s["resets"]
            states = []
            for t, sec in enumerate(s["avail"]):
                if retired is not None and t >= retired:
                    state = RETIRED
                elif sec is None:
                    state = MISSING
                elif sec == 0:
                    state = DOWN
                else:
                    state = HEALTHY if sec == STEP else PARTIAL
                states.append(state)
                volume[t] += s["volume"][t] or 0
                if s["prb"][t] is not None:
                    prb_sum += s["prb"][t]
                    prb_n += 1
            spans[site].extend(
                (a, z, cid)
                for a, z in runs([v == DOWN for v in states], rules.incident_min_intervals)
            )
            episodes = sleep_episodes(s, retired, windows[site], rules)
            if episodes:
                strongest = max(episodes, key=lambda e: (e["minutes"], e["baseline"]))
                suspects.append(
                    {
                        **meta,
                        **strongest,
                        "episodes": episodes,
                        "rationale": "Full availability with sustained traffic suppression against the same busy intervals on day one.",
                    }
                )
                for e in episodes:
                    states[e["start"] : e["end"]] = [SLEEP] * (e["end"] - e["start"])
            timelines[cid] = states
    for site, site_spans in spans.items():
        for inc in merge_site(site_spans, windows[site]):
            inc["site"] = site
            if inc["ticket"]:
                for e in inc["evidence"]:
                    timelines[e["cell"]][e["start"] : e["end"]] = [PLANNED] * (
                        e["end"] - e["start"]
                    )
            incidents.append(inc)
    incidents.sort(key=lambda e: (e["start"], e["site"]))
    for i, e in enumerate(incidents, 1):
        e["id"] = f"INC-{i:03d}"
    suspects.sort(key=lambda e: (-e["minutes"], -e["baseline"], e["cell"]))
    unplanned = sum(e["classification"] == "Unplanned" for e in incidents)
    answers = dict(
        A1=metrics["clean"],
        A2=f"{sum(volume) / 1e9:.2f}",
        A3=unplanned,
        A4=f"{prb_sum / prb_n:.2f}" if prb_n else None,
        A5=sorted(e["cell"] for e in suspects),
        A6=None,
        A7=None,
    )
    return dict(
        answers=answers,
        traffic=volume,
        resets=resets,
        prb_count=prb_n,
        metrics=metrics,
        cells=cells,
        timeline={k: "".join(v) for k, v in timelines.items()},
        incidents=incidents,
        sleeping=suspects,
        states=STATES,
        start=START.isoformat(),
        step=STEP,
        slots=SLOTS,
        day=DAY,
        multipliers=rules.prb_multipliers,
    )
