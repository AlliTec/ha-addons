"""Egg incubation schedules (Farm Assistant tool, 2026-12-21). Pure functions: no database, no web.

Figures are from university extension tables (Mississippi State, Oklahoma State, Utah State) and the MSD Veterinary Manual:
  chicken 21 days, duck 28, guinea fowl 28 (26-28); forced-air temperature 37.5 C (99.5 F); turn at least 3 times a day (5 is better) or hourly by a turner,
  until day 18 (chicken) / day 25 (duck, guinea); humidity raised for the last days ("lockdown"); candle at day 7 and 14 (and just before lockdown).
Guinea fowl and duck humidity figures come from keeper guides more than extension papers: the UI says so and tells the user to follow their incubator's manual first.
"""
from datetime import date, datetime, timedelta

FINISH_FROM = 4          # days after the due date before a batch can be finished (Dale, 2026-12-28)
HATCH_DAYS = 14          # days after the due date that chicks can be recorded; the batch finishes by itself after that

COMMON_TIPS = [
    "Set eggs no more than 7 days after laying, stored at about 13-16 C, pointy end down; let them reach room temperature before setting.",
    "Run the incubator empty for 24 h first and check its thermometer against a second one: a 1 C error ruins a hatch.",
    "Mark each egg (X on one side, O on the other) so you can see they have all been turned.",
    "Turn at least 3 times a day, 5 is better, an odd number so the longest gap is overnight; or use an automatic turner (hourly).",
    "Wash your hands before handling eggs. Never wash the eggs; wipe off dirt with a dry cloth.",
    "Do not help a chick out of its shell. Leave hatched chicks in the incubator for 12-24 h until dry and fluffy.",
    "Hot is worse than cold: above 39 C for a few hours can kill embryos; a power cut of an hour or two is usually survived.",
]

SPECIES = {
    "chicken": {
        "label": "Chicken", "code": "CH", "days": 21, "range": (21, 21), "temp_c": 37.5, "temp_f": 99.5,
        "humidity": "45-55% until day 18", "lockdown_humidity": "65-75%", "stop_turning": 18, "lockdown": 18, "candle": [7, 14],
        "sources": "Mississippi State / Oklahoma State / Utah State extension",
    },
    "duck": {
        "label": "Duck", "code": "DU", "days": 28, "range": (28, 28), "temp_c": 37.5, "temp_f": 99.5,
        "humidity": "55-60% until day 25", "lockdown_humidity": "65-75%", "stop_turning": 25, "lockdown": 25, "candle": [7, 14, 25],
        "sources": "Mississippi State extension (period, turning); humidity from keeper guides. Muscovy ducks take 35 days: use Other.",
    },
    "guinea fowl": {
        "label": "Guinea fowl", "code": "GF", "days": 28, "range": (26, 28), "temp_c": 37.5, "temp_f": 99.5,
        "humidity": "45-55% until day 24", "lockdown_humidity": "65-70%", "stop_turning": 25, "lockdown": 25, "candle": [7, 14, 24],
        "sources": "Mississippi State extension and MSD Vet Manual (period 27-28 days); humidity and lockdown timing from keeper guides, which vary: follow your incubator's manual first.",
    },
}

TASK_TEXT = {
    "set": "Eggs set. Record the incubator temperature and humidity.",
    "candle": "Candle the eggs: remove clear (infertile) eggs and any with a blood ring or no growth. Be quick, keep the eggs warm.",
    "candle_first": "First candling: look for blood vessels and a dark spot (the embryo). Remove clear eggs and any blood ring.",
    "lockdown": "LOCKDOWN: stop turning, lay the eggs on their sides, raise humidity to {rh}, open the vents, and do not open the incubator again until hatching is done.",
    "hatch": "Hatch day expected. Do not open the incubator. Eggs may start to pip a day early. Record the chicks each day; count any early ones on this day.",
    "finish": "If no more eggs are hatching, press Batch finished and clean the incubator. Candle or open any eggs left to see why. The batch finishes by itself 14 days after the due date.",
}


def serial(egg_type, n):
    """GF001: two letters for the breed, then the batch number within that breed."""
    return f"{SPECIES[egg_type.strip().lower()]['code']}{n:03d}"


def _as_date(x):
    return x.date() if isinstance(x, datetime) else x


def build_schedule(egg_type, set_at):
    """The dated list of jobs for one batch. set_at: datetime or date the eggs went in (day 0). Each job: key, day, date, title, detail."""
    sp = SPECIES.get(str(egg_type).strip().lower())
    if sp is None:
        raise ValueError(f"unknown egg type {egg_type!r}: use one of {sorted(SPECIES)}")
    d0 = _as_date(set_at)
    jobs = [("set", 0, "Eggs set", TASK_TEXT["set"])]
    for i, day in enumerate(sp["candle"]):
        jobs.append((f"candle{day}", day, f"Candle eggs (day {day})", TASK_TEXT["candle_first" if i == 0 else "candle"]))
    jobs.append(("lockdown", sp["lockdown"], f"Lockdown (day {sp['lockdown']})", TASK_TEXT["lockdown"].format(rh=sp["lockdown_humidity"])))
    jobs.append(("hatch", sp["days"], f"{sp['label']} hatch day (day {sp['days']})", TASK_TEXT["hatch"]))
    jobs.append(("finish", sp["days"] + FINISH_FROM, "Batch can be finished", TASK_TEXT["finish"]))
    jobs.sort(key=lambda j: j[1])
    return [{"key": k, "day": day, "date": (d0 + timedelta(days=day)).isoformat(), "title": t, "detail": txt} for k, day, t, txt in jobs]


def hatch_date(egg_type, set_at):
    sp = SPECIES[str(egg_type).strip().lower()]
    return (_as_date(set_at) + timedelta(days=sp["days"])).isoformat()


def day_number(set_at, today=None):
    return (_as_date(today or date.today()) - _as_date(set_at)).days


def is_closed(batch, today=None):
    """Finished by the user, or 14 days past the due date."""
    return bool(batch.get("closed")) or day_number(batch["set_at"], today) > SPECIES[batch["egg_type"].strip().lower()]["days"] + HATCH_DAYS


def results(batch, today=None):
    """What came of the eggs. batch: status() fields plus eggs_set, hatches {iso date: chicks}, discards {candling key: eggs}, hatched (total typed in before daily records existed), finished_at."""
    today = _as_date(today or date.today())
    due = date.fromisoformat(hatch_date(batch["egg_type"], batch["set_at"]))
    hatches, discards = batch.get("hatches") or {}, batch.get("discards") or {}
    closed = is_closed(batch, today)
    old = bool(batch.get("closed")) and not batch.get("finished_at")          # finished before 2026-12-28: only a total was kept
    end = due + timedelta(days=HATCH_DAYS)
    last = min(end, today, _as_date(batch["finished_at"]) if batch.get("finished_at") else end)
    days = [{"day": n, "date": (due + timedelta(days=n)).isoformat(), "hatched": hatches.get((due + timedelta(days=n)).isoformat())} for n in range((last - due).days + 1)]
    total = batch.get("hatched") if old else sum(hatches.values())
    eggs, failed = batch["eggs_set"], sum(discards.values())
    failed_by = {c["day"]: discards.get(c["key"], 0) for c in build_schedule(batch["egg_type"], batch["set_at"]) if c["key"].startswith("candle")}
    hatch_by = {SPECIES[batch["egg_type"].strip().lower()]["days"] + d["day"]: d["hatched"] or 0 for d in days}
    span = [] if old or not eggs else range(day_number(batch["set_at"], last) + 1)          # day 0 (eggs in) to today, or to the day the batch finished
    progress = {"good": [round(100 * (eggs - sum(n for d, n in failed_by.items() if d <= x)) / eggs, 1) for x in span],
                "hatched": [round(100 * sum(n for d, n in hatch_by.items() if d <= x) / eggs, 1) for x in span]}
    return {"hatch_days": [] if old else days, "hatched": total, "daily_records": not old, "progress": progress,
            "candlings": [{"key": j["key"], "day": j["day"], "date": j["date"], "failed": discards.get(j["key"])} for j in build_schedule(batch["egg_type"], batch["set_at"]) if j["key"].startswith("candle")],
            "failed": failed, "not_hatched": None if total is None or not eggs else eggs - total, "eggs_left": None if total is None or not eggs else eggs - failed - total, "hatch_rate": None if total is None or not eggs else round(100 * total / eggs),
            "finish_from": (due + timedelta(days=FINISH_FROM)).isoformat(), "finish_by": end.isoformat(), "can_finish": not closed and today >= due + timedelta(days=FINISH_FROM)}


def hatch_key(n):
    """The tick-off key of the nth day after the due date; the due date itself is the "hatch" job."""
    return f"hatch{n}" if n else "hatch"


def move_start(batch, set_at, today=None):
    """A corrected start moves the due date. Chicks stay on the calendar day they were recorded, and those days' ticks move with them. Returns (hatches, done); ValueError if a recorded chick
    or the batch itself would fall outside the 14 days."""
    old, new = (date.fromisoformat(hatch_date(batch["egg_type"], x)) for x in (batch["set_at"], set_at))
    if is_closed({**batch, "set_at": set_at}, today):
        raise ValueError(f"with that start the eggs were due on {new.isoformat()}, more than {HATCH_DAYS} days ago, so the batch would be finished")
    window = {(new + timedelta(days=n)).isoformat(): n for n in range(HATCH_DAYS + 1)}
    lost = sorted(d for d, n in batch["hatches"].items() if n and d not in window)
    if lost:
        raise ValueError(f"chicks are recorded on {', '.join(lost)}, outside the {HATCH_DAYS} days after the new due date {new.isoformat()}: correct those first")
    days = {hatch_key(n): (old + timedelta(days=n)).isoformat() for n in range(HATCH_DAYS + 1)}
    done = {k: v for k, v in batch["done"].items() if k not in days}
    done.update({hatch_key(window[days[k]]): v for k, v in batch["done"].items() if days.get(k) in window})
    return {d: n for d, n in batch["hatches"].items() if d in window}, done


def with_daily_checks(schedule, hatch_days, done, first_day, today=None):
    """The schedule with one row a day under hatch day, up to today, and the finish job last. The rows are not in "due": HAL does not remind about each one."""
    today = _as_date(today or date.today()).isoformat()
    rows = [{"key": hatch_key(d["day"]), "day": first_day + d["day"], "date": d["date"], "title": f"Check for hatchlings (day {first_day + d['day']})",
             "detail": "Record how many hatched this day, 0 if none.", "done": hatch_key(d["day"]) in done, "overdue": hatch_key(d["day"]) not in done and d["date"] < today} for d in hatch_days if d["day"]]
    return [j for j in schedule if j["key"] != "finish"] + rows + [j for j in schedule if j["key"] == "finish"]


def average(batches):
    """Means over every finished batch with daily records: {"batches": n, "days": [15 numbers, chicks per day after the due date], "candlings": {day: failed eggs}, "eggs_set": ...}.
    A day without a record counts as 0; a number nobody recorded is left out of its own mean."""
    done = [b for b in batches if b["closed"] and b["daily_records"]]

    def mean(values, places=1):
        v = [x for x in values if x is not None]
        return round(sum(v) / len(v), places) if v else None
    out = {"batches": len(done), "days": [], "candlings": {}, **{k: mean(b[k] for b in done) for k in ("eggs_set", "failed", "hatched", "not_hatched", "hatch_rate")}}
    if done:
        out["days"] = [mean(((b["hatch_days"][n]["hatched"] or 0) if n < len(b["hatch_days"]) else 0 for b in done), 2) for n in range(HATCH_DAYS + 1)]
        out["candlings"] = {d: mean(c["failed"] for b in done for c in b["candlings"] if c["day"] == d) for d in sorted({c["day"] for b in done for c in b["candlings"]})}
    return out


def progress_average(batches):
    """{egg type: {"batches": n, "good": [%], "hatched": [%]}} from day 0, over every batch of that breed, in the incubator or finished: day numbers only line up within a breed.
    A batch counts for the days it has reached; a finished one stays at its last figures."""
    out = {}
    for kind in {b["egg_type"] for b in batches}:
        own = [b for b in batches if b["egg_type"] == kind and b["progress"]["good"]]
        length = max((len(b["progress"]["good"]) for b in own), default=0)

        def line(key):
            rows = [[b["progress"][key][min(x, len(b["progress"][key]) - 1)] for b in own if x < len(b["progress"][key]) or b["closed"]] for x in range(length)]
            return [round(sum(r) / len(r), 1) for r in rows]
        out[kind] = {"batches": len(own), "good": line("good"), "hatched": line("hatched")}
    return out


def status(batch, today=None):
    """batch: {egg_type, set_at, done: {key: iso}, closed}. Adds day, hatch date, schedule with done flags, due (not done, date <= today), next job, stage."""
    today = _as_date(today or date.today())
    sched = build_schedule(batch["egg_type"], batch["set_at"])
    done = batch.get("done") or {}
    for j in sched:
        j["done"] = j["key"] in done
        j["overdue"] = (not j["done"]) and j["date"] < today.isoformat()
    due = [j for j in sched if not j["done"] and j["date"] <= today.isoformat() and j["key"] != "set"]
    nxt = next((j for j in sched if not j["done"] and j["date"] > today.isoformat()), None)
    sp = SPECIES[str(batch["egg_type"]).strip().lower()]
    day = day_number(batch["set_at"], today)
    stage = "closed" if batch.get("closed") else "not started" if day < 0 else "lockdown" if day >= sp["lockdown"] and day < sp["days"] else "hatching" if day >= sp["days"] else "incubating"
    return {"day": day, "of_days": sp["days"], "hatch_date": hatch_date(batch["egg_type"], batch["set_at"]), "stage": stage,
            "temp": f"{sp['temp_c']} C ({sp['temp_f']} F) forced air", "humidity_now": sp["lockdown_humidity"] if stage in ("lockdown", "hatching") else sp["humidity"],
            "turning": "stopped" if day >= sp["stop_turning"] else "at least 3 times a day (5 is better) or hourly by a turner",
            "schedule": sched, "due": [] if batch.get("closed") else due, "next": None if batch.get("closed") else nxt}


if __name__ == "__main__":
    c = build_schedule("Chicken", datetime(2026, 12, 21, 18, 30))
    assert [(j["key"], j["date"]) for j in c] == [("set", "2026-12-21"), ("candle7", "2026-12-28"), ("candle14", "2027-01-04"), ("lockdown", "2027-01-08"),
                                                  ("hatch", "2027-01-11"), ("finish", "2027-01-15")], c
    d = build_schedule("duck", date(2026, 12, 21))
    assert [j["day"] for j in d] == [0, 7, 14, 25, 25, 28, 32]
    g = build_schedule("Guinea Fowl", date(2026, 12, 21))
    assert hatch_date("guinea fowl", date(2026, 12, 21)) == "2027-01-18" and [j["day"] for j in g][-2:] == [28, 32]
    assert "65-75%" in c[3]["detail"] and "65-70%" in next(j["detail"] for j in g if j["key"] == "lockdown")
    try:
        build_schedule("emu", date.today()); raise SystemExit("FAIL unknown type accepted")
    except ValueError:
        pass
    b = {"egg_type": "chicken", "set_at": date(2026, 12, 21), "done": {"candle7": "x"}}
    s = status(b, today=date(2027, 1, 5))
    assert s["day"] == 15 and s["stage"] == "incubating" and [j["key"] for j in s["due"]] == ["candle14"] and s["next"]["key"] == "lockdown", s
    assert status(b, today=date(2027, 1, 9))["stage"] == "lockdown" and status(b, today=date(2027, 1, 11))["stage"] == "hatching"
    assert status(dict(b, closed=True), today=date(2027, 1, 20))["due"] == [] and status(b, today=date(2026, 12, 20))["stage"] == "not started"
    assert serial("guinea fowl", 1) == "GF001" and serial("Duck", 42) == "DU042" and len({s["code"] for s in SPECIES.values()}) == len(SPECIES)
    r = {"egg_type": "chicken", "set_at": date(2026, 12, 21), "eggs_set": 12, "hatches": {"2027-01-11": 4, "2027-01-13": 3}, "discards": {"candle7": 2, "candle14": 1}}      # due 11 Jan
    x = results(r, today=date(2027, 1, 14))
    assert [d["hatched"] for d in x["hatch_days"]] == [4, None, 3, None] and x["hatched"] == 7 and x["failed"] == 3 and x["not_hatched"] == 5 and x["eggs_left"] == 2 and x["hatch_rate"] == 58 and not x["can_finish"], x
    assert results(r, today=date(2027, 1, 15))["can_finish"] and results(r, today=date(2027, 1, 10))["hatch_days"] == []
    assert not is_closed(r, date(2027, 1, 25)) and is_closed(r, date(2027, 1, 26)) and len(results(r, today=date(2027, 3, 1))["hatch_days"]) == 15
    w = with_daily_checks(status(r, date(2027, 1, 13))["schedule"], results(r, date(2027, 1, 13))["hatch_days"], {"hatch1": "x"}, 21, date(2027, 1, 13))
    assert [(j["key"], j["day"], j["done"], j["overdue"]) for j in w[-4:]] == [("hatch", 21, False, True), ("hatch1", 22, True, False), ("hatch2", 23, False, False), ("finish", 25, False, False)], w
    m = dict(r, done={"set": "a", "candle7": "b", "hatch": "c", "hatch2": "d"})
    assert move_start(m, date(2026, 12, 20), date(2027, 1, 14)) == (r["hatches"], {"set": "a", "candle7": "b", "hatch1": "c", "hatch3": "d"})
    for bad in (date(2026, 12, 22), date(2026, 12, 1)):          # chicks before the new due date; already over
        try:
            move_start(m, bad, date(2027, 1, 14)); raise SystemExit("FAIL bad start accepted")
        except ValueError:
            pass
    old = dict(r, closed=True, hatched=9, hatches={})
    assert results(old, today=date(2027, 3, 1))["hatched"] == 9
    two = [dict(b, closed=True, **results(b, today=date(2027, 3, 1))) for b in (r, dict(r, hatches={"2027-01-11": 1}), old)]
    a = average(two)
    assert a["batches"] == 2 and a["days"][:4] == [2.5, 0, 1.5, 0] and len(a["days"]) == 15, a
    assert (a["eggs_set"], a["failed"], a["hatched"], a["not_hatched"], a["hatch_rate"], a["candlings"]) == (12, 3, 4, 8, 33, {7: 2, 14: 1}), a
    p = x["progress"]
    assert len(p["good"]) == 25 and [p["good"][n] for n in (0, 6, 7, 14, 24)] == [100, 100, 83.3, 75, 75] and [p["hatched"][n] for n in (20, 21, 22, 23)] == [0, 33.3, 33.3, 58.3], p
    young = dict(r, set_at=date(2027, 1, 4), hatches={}, discards={"candle7": 6}, closed=False)          # day 10 on 14 Jan
    young.update(results(young, today=date(2027, 1, 14)))
    pa = progress_average([dict(r, closed=False, **{k: x[k] for k in ("progress",)}), young])["chicken"]
    assert pa["batches"] == 2 and len(pa["good"]) == 25 and [pa["good"][n] for n in (0, 7, 10, 11)] == [100, 66.7, 66.7, 83.3] and pa["hatched"][24] == 58.3, pa
    assert results(young, today=date(2027, 1, 3))["progress"]["good"] == [], "not started"
    assert two[2]["progress"]["good"] == []
    assert average([])["batches"] == 0 and average([])["days"] == [] and average([])["hatched"] is None
    print("ALL PASS")
