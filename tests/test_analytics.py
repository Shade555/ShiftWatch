import pytest

from app.analytics import cell_series, merge_site, runs, sleep_episodes
from app.ingestion import ist_seconds
from app.store import SLOTS, database


def test_counter_rules_and_gap(tmp_path):
    with database(tmp_path / "x.db") as db:
        db.execute("CREATE TABLE readings(cell_id,slot,counter,prb,users,avail)")
        db.executemany(
            "INSERT INTO readings VALUES('X',?,?,NULL,0,300)",
            [(7, 3), (0, 100), (2, 120), (1, 120), (5, 200)],
        )
        s = cell_series(db, "X", 1)
    assert s["volume"][:8] == [0, 20, 0, None, None, 80, None, 3]
    assert s["reliable"][:8] == [False, True, True, False, False, False, False, False]
    assert s["resets"] == 1


@pytest.mark.parametrize(
    "availability,expected",
    [
        ([0], []),
        ([0, 0], [(0, 2)]),
        ([0, None, 0], []),
        ([0, 20, 0], []),
        ([300, 0, 0, 0, 300, 0, 0], [(1, 4), (5, 7)]),
    ],
)
def test_consecutive_outages(availability, expected):
    assert list(runs([v == 0 for v in availability], 2)) == expected


def test_transitive_overlap_and_adjacency():
    incidents = merge_site([(0, 3, "A"), (2, 5, "B"), (4, 7, "C"), (7, 9, "A")], [(0, 2100, "T")])
    assert [(i["start"], i["end"], i["ticket"]) for i in incidents] == [(0, 7, "T"), (7, 9, None)]
    assert incidents[0]["cells"] == ["A", "B", "C"]


@pytest.mark.parametrize(
    "windows,ticket",
    [([], None), ([(301, 1200, "T")], None), ([(0, 1199, "T")], None), ([(300, 1200, "T")], "T")],
)
def test_complete_maintenance_containment(windows, ticket):
    assert merge_site([(1, 4, "A")], windows)[0]["ticket"] == ticket


def test_ist_crosses_midnight():
    assert ist_seconds("2026-12-08 02:00") == 20 * 3600 + 30 * 60


def sleep_series():
    s = {k: [None] * SLOTS for k in ["volume", "avail", "prb", "users"]}
    s["reliable"] = [False] * SLOTS
    for t in [*range(10, 16), *range(298, 304)]:
        s["avail"][t] = 300
        s["reliable"][t] = True
        s["volume"][t] = 0 if t >= 288 else 100_000_000
        s["users"][t] = 0 if t >= 288 else 20
        s["prb"][t] = 0.5 if t >= 288 else 60
    return s


def test_strong_matched_day_evidence(rules):
    (episode,) = sleep_episodes(sleep_series(), None, [], rules)
    assert (episode["minutes"], episode["baseline"], episode["observed"]) == (30, 600_000_000, 0)
    assert (episode["suppression"], episode["availability"], episode["baseline_users"]) == (
        100,
        300,
        20,
    )


@pytest.mark.parametrize(
    "disqualifier",
    ["quiet", "unavailable", "gap", "reset", "retired", "maintenance", "short", "normal"],
)
def test_insufficient_evidence(rules, disqualifier):
    s = sleep_series()
    if disqualifier == "quiet":
        s["volume"][12] = 1
    if disqualifier == "unavailable":
        s["avail"][300] = 0
    if disqualifier == "gap":
        s["avail"][300] = None
        s["reliable"][300] = False
    if disqualifier == "reset":
        s["reliable"][300] = False
    if disqualifier == "short":
        s["reliable"][303] = False
    if disqualifier == "normal":
        s["volume"][300] = 90_000_000
    retired = 302 if disqualifier == "retired" else None
    maintenance = [(300 * 300, 301 * 300, "T")] if disqualifier == "maintenance" else []
    assert sleep_episodes(s, retired, maintenance, rules) == []
