"""Egg incubation schedules (Farm Assistant tool, 2026-12-21). Pure functions: no database, no web.

Figures are from university extension tables (Mississippi State, Oklahoma State, Utah State) and the MSD Veterinary Manual:
  chicken 21 days, duck 28, guinea fowl 28 (26-28); forced-air temperature 37.5 C (99.5 F); turn at least 3 times a day (5 is better) or hourly by a turner,
  until day 18 (chicken) / day 25 (duck, guinea); humidity raised for the last days ("lockdown"); candle at day 7 and 14 (and just before lockdown).
Guinea fowl and duck humidity figures come from keeper guides more than extension papers: the UI says so and tells the user to follow their incubator's manual first.
"""
from datetime import date, datetime, timedelta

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
        "label": "Chicken", "days": 21, "range": (21, 21), "temp_c": 37.5, "temp_f": 99.5,
        "humidity": "45-55% until day 18", "lockdown_humidity": "65-75%", "stop_turning": 18, "lockdown": 18, "candle": [7, 14],
        "sources": "Mississippi State / Oklahoma State / Utah State extension",
    },
    "duck": {
        "label": "Duck", "days": 28, "range": (28, 28), "temp_c": 37.5, "temp_f": 99.5,
        "humidity": "55-60% until day 25", "lockdown_humidity": "65-75%", "stop_turning": 25, "lockdown": 25, "candle": [7, 14, 25],
        "sources": "Mississippi State extension (period, turning); humidity from keeper guides. Muscovy ducks take 35 days: use Other.",
    },
    "guinea fowl": {
        "label": "Guinea fowl", "days": 28, "range": (26, 28), "temp_c": 37.5, "temp_f": 99.5,
        "humidity": "45-55% until day 24", "lockdown_humidity": "65-70%", "stop_turning": 25, "lockdown": 25, "candle": [7, 14, 24],
        "sources": "Mississippi State extension and MSD Vet Manual (period 27-28 days); humidity and lockdown timing from keeper guides, which vary: follow your incubator's manual first.",
    },
}

TASK_TEXT = {
    "set": "Eggs set. Record the incubator temperature and humidity.",
    "candle": "Candle the eggs: remove clear (infertile) eggs and any with a blood ring or no growth. Be quick, keep the eggs warm.",
    "candle_first": "First candling: look for blood vessels and a dark spot (the embryo). Remove clear eggs and any blood ring.",
    "lockdown": "LOCKDOWN: stop turning, lay the eggs on their sides, raise humidity to {rh}, open the vents, and do not open the incubator again until hatching is done.",
    "hatch": "Hatch day expected. Do not open the incubator. Eggs may start to pip a day early.",
    "finish": "Hatch window over. Wait until the chicks are dry, then record how many hatched and clean the incubator. Candle or open any eggs left to see why.",
}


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
    jobs.append(("finish", sp["days"] + 3, "Hatch finished: record results", TASK_TEXT["finish"]))
    jobs.sort(key=lambda j: j[1])
    return [{"key": k, "day": day, "date": (d0 + timedelta(days=day)).isoformat(), "title": t, "detail": txt} for k, day, t, txt in jobs]


def hatch_date(egg_type, set_at):
    sp = SPECIES[str(egg_type).strip().lower()]
    return (_as_date(set_at) + timedelta(days=sp["days"])).isoformat()


def day_number(set_at, today=None):
    return (_as_date(today or date.today()) - _as_date(set_at)).days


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
                                                  ("hatch", "2027-01-11"), ("finish", "2027-01-14")], c
    d = build_schedule("duck", date(2026, 12, 21))
    assert [j["day"] for j in d] == [0, 7, 14, 25, 25, 28, 31]
    g = build_schedule("Guinea Fowl", date(2026, 12, 21))
    assert hatch_date("guinea fowl", date(2026, 12, 21)) == "2027-01-18" and [j["day"] for j in g][-2:] == [28, 31]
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
    print("ALL PASS")
