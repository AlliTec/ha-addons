"""Pure forecasting for GET /api/hal/forecast (2026-12-21, Dale: HAL should think and predict from the farm's own data, not only list open tasks).
No database here: main.py feeds rows in, this works out the numbers. Self-check: python3 farm_forecast.py"""
from datetime import date, datetime

LB_TO_KG = 0.45359237
MIN_SPAN_DAYS = 3           # a usage rate from readings closer together than this is noise
MIN_WEIGHT_SPAN_DAYS = 7    # so is a weight trend


def _d(x):
    return x.date() if isinstance(x, datetime) else x


def usage_rate(samples):
    """units per day from [(date|datetime, value)] oldest first (first to last reading). None when too little data or the meter did not move forward."""
    pts = [(_d(t), float(v)) for t, v in samples if v is not None]
    if len(pts) < 2:
        return None
    span = (pts[-1][0] - pts[0][0]).days
    gain = pts[-1][1] - pts[0][1]
    if span < MIN_SPAN_DAYS or gain <= 0:
        return None
    return gain / span


def service_forecast(current, last_service, interval, rate):
    """How far the next service is. remaining < 0 = overdue; days_to_due is None when the rate is unknown, 0 when already due."""
    remaining = float(interval) - (float(current) - float(last_service or 0))
    days = None
    if remaining <= 0:
        days = 0
    elif rate:
        days = round(remaining / rate)
    return {"remaining": round(remaining, 1), "overdue": remaining < 0, "days_to_due": days, "rate_per_day": round(rate, 2) if rate else None}


def weight_trend(points, today=None):
    """points [(date, weight, unit)] oldest first -> kg trend, or None. A drop shows as a negative kg_per_day."""
    today = today or date.today()
    pts = [(_d(t), float(w) * (LB_TO_KG if str(u or "kg").lower().startswith("lb") else 1.0)) for t, w, u in points if w is not None]
    if len(pts) < 2:
        return None
    span = (pts[-1][0] - pts[0][0]).days
    if span < MIN_WEIGHT_SPAN_DAYS:
        return None
    change = pts[-1][1] - pts[0][1]
    return {"last_kg": round(pts[-1][1], 1), "last_date": pts[-1][0].isoformat(), "change_kg": round(change, 1), "span_days": span,
            "kg_per_day": round(change / span, 3), "change_pct": round(100 * change / pts[0][1], 1) if pts[0][1] else None,
            "days_since_last_weigh": (today - pts[-1][0]).days}


if __name__ == "__main__":
    ok = True

    def check(label, got, exp):
        global ok
        good = got == exp
        ok = ok and good
        print(("PASS" if good else "FAIL") + ":", label, "" if good else f"-> {got!r} expected {exp!r}")

    d = lambda m, dd: date(2026, m, dd)
    check("rate: 50 h in 10 days is 5 per day", usage_rate([(d(12, 1), 100), (d(12, 6), 125), (d(12, 11), 150)]), 5.0)
    check("rate: too close together is unknown", usage_rate([(d(12, 1), 100), (d(12, 2), 130)]), None)
    check("rate: a meter that did not move is unknown", usage_rate([(d(12, 1), 100), (d(12, 20), 100)]), None)
    check("rate: one reading is unknown", usage_rate([(d(12, 1), 100)]), None)
    check("rate: datetimes work", usage_rate([(datetime(2026, 12, 1, 8), 0), (datetime(2026, 12, 11, 9), 20)]), 2.0)
    f = service_forecast(current=240, last_service=0, interval=250, rate=2.0)
    check("service in 5 days", (f["remaining"], f["days_to_due"], f["overdue"]), (10.0, 5, False))
    f = service_forecast(current=260, last_service=0, interval=250, rate=2.0)
    check("service overdue", (f["remaining"], f["days_to_due"], f["overdue"]), (-10.0, 0, True))
    f = service_forecast(current=100, last_service=None, interval=250, rate=None)
    check("service with no rate: remaining known, days unknown", (f["remaining"], f["days_to_due"]), (150.0, None))
    f = service_forecast(current=1050, last_service=1000, interval=250, rate=10)
    check("last service offsets the count", (f["remaining"], f["days_to_due"]), (200.0, 20))
    t = weight_trend([(d(11, 1), 300, "kg"), (d(11, 15), 290, "kg"), (d(12, 1), 280, "kg")], today=d(12, 11))
    check("weight loss", (t["change_kg"], t["span_days"], t["kg_per_day"], t["change_pct"], t["days_since_last_weigh"]), (-20.0, 30, -0.667, -6.7, 10))
    check("weight: under a week is unknown", weight_trend([(d(12, 1), 300, "kg"), (d(12, 4), 290, "kg")]), None)
    t = weight_trend([(d(11, 1), 100, "lb"), (d(12, 1), 110, "lb")], today=d(12, 1))
    check("pounds become kilograms", t["last_kg"], 49.9)
    print("ALL PASS" if ok else "SOME FAILED")
    raise SystemExit(0 if ok else 1)
