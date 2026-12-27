"""API test for the incubator with an in-memory stand-in for Postgres (never touches the real database)."""
import asyncio
import contextlib
import json
import os
import sys
from datetime import datetime, date, timedelta

import asyncpg
from fastapi import FastAPI
from fastapi.testclient import TestClient

import incubation

ROWS = {}
_n = [0]


class FakeConn:
    async def execute(self, sql, *a):
        if sql.lstrip().startswith(("CREATE", "ALTER", "UPDATE", "LOCK")):
            return "OK"
        if sql.startswith("DELETE"):
            return "DELETE 1" if ROWS.pop(a[0], None) else "DELETE 0"

    async def close(self):
        pass

    def transaction(self):
        return contextlib.nullcontext()

    async def fetch(self, sql, *a):
        rows = list(ROWS.values())
        return [r for r in rows if not r["closed"]] if "WHERE NOT closed" in sql else rows

    async def fetchrow(self, sql, *a):
        if sql.startswith("INSERT"):
            _n[0] += 1
            r = dict(id=_n[0], egg_type=a[0], eggs_set=a[1], set_at=a[2], incubator=a[3], notes=a[4], done=a[5], hatched=None, closed=False, hatches="{}", discards="{}", finished_at=None,
                     breed_no=max([x["breed_no"] for x in ROWS.values() if x["egg_type"] == a[0]], default=0) + 1)
            ROWS[r["id"]] = r
            return r
        r = ROWS.get(a[0])
        if r and sql.startswith("UPDATE"):
            r.update(zip(("done", "hatches", "discards", "hatched", "closed", "finished_at", "eggs_set", "set_at"), a[1:]))
        return r


async def fake_connect(*a, **k):
    return FakeConn()


DB = os.environ.get("INCUBATION_TEST_DB") or "fake"          # a throwaway Postgres runs the real SQL; never point this at the farm's database
if DB == "fake":
    asyncpg.connect = fake_connect
app = FastAPI()
router = incubation.make_router(DB)
app.include_router(router)
asyncio.run(router.ensure_table())
asyncio.run(router.ensure_table())          # every start runs it again
c = TestClient(app)
ok = True


def check(name, cond):
    global ok
    print(("PASS " if cond else "FAIL ") + name)
    ok = ok and bool(cond)


g = c.get("/api/incubation/guide").json()
check("guide lists chicken, duck, guinea fowl", sorted(g["species"]) == ["chicken", "duck", "guinea fowl"] and g["tips"])
check("unknown egg type refused", c.post("/api/incubation", json={"egg_type": "emu", "eggs_set": 3, "set_at": "2026-12-21T18:30"}).status_code == 422)
check("bad date refused", c.post("/api/incubation", json={"egg_type": "duck", "eggs_set": 3, "set_at": "yesterday"}).status_code == 422)
today = datetime.now().replace(second=0, microsecond=0)
b = c.post("/api/incubation", json={"egg_type": "Chicken", "eggs_set": 12, "set_at": (today - timedelta(days=7)).isoformat(timespec="minutes"), "incubator": "Brinsea"}).json()
check("batch created, hatch date = set + 21", b["hatch_date"] == (today.date() + timedelta(days=14)).isoformat() and b["day"] == 7 and b["stage"] == "incubating")
check("day-7 candling is due, 'eggs set' is already ticked", [j["key"] for j in b["due"]] == ["candle7"] and b["schedule"][0]["done"])
b2 = c.put(f"/api/incubation/{b['id']}/task/candle7", json={"done": True}).json()
check("ticking candle7 clears it", b2["due"] == [] and b2["next"]["key"] == "candle14")
check("untick brings it back", [j["key"] for j in c.put(f"/api/incubation/{b['id']}/task/candle7", json={"done": False}).json()["due"]] == ["candle7"])
check("unknown job 404", c.put(f"/api/incubation/{b['id']}/task/nonsense", json={"done": True}).status_code == 404)
out = asyncio.run(incubation.open_due(DB, 14))
check("HAL summary lists the due job and upcoming ones", [d["key"] for d in out["incubation_due"]] == ["candle7"] and {"candle14", "lockdown", "hatch"} <= {d["key"] for d in out["incubation_upcoming"]})

# 2026-12-28: failed eggs per candling, chicks per day, finishing, history
def put(b, path, count=None):
    return c.put(f"/api/incubation/{b['id']}/{path}", json=None if count is None else {"count": count})


def batch(days_ago, eggs=12, egg_type="chicken"):
    return c.post("/api/incubation", json={"egg_type": egg_type, "eggs_set": eggs, "set_at": (today - timedelta(days=days_ago)).isoformat(timespec="minutes")}).json()


def day(n):
    return (today.date() + timedelta(days=n)).isoformat()


x = put(b, "candling/candle7", 2).json()
check("failed eggs are stored and tick the candling", x["failed"] == 2 and x["candlings"][0]["failed"] == 2 and x["due"] == [])
check("lockdown is not a candling", put(b, "candling/lockdown", 1).status_code == 404)
check("no chicks before the due date", put(b, f"hatch/{day(0)}", 1).status_code == 422)
check("no finishing before the due date", put(b, "finish").status_code == 409)
check("an open batch can be deleted, second delete 404", c.delete(f"/api/incubation/{b['id']}").status_code == 200 and c.delete(f"/api/incubation/{b['id']}").status_code == 404)

d0 = batch(21)
check("chicks can be recorded on the due date itself", put(d0, f"hatch/{day(0)}", 3).json()["hatched"] == 3)
check("not for tomorrow", put(d0, f"hatch/{day(1)}", 1).status_code == 422)
check("negative refused", put(d0, f"hatch/{day(0)}", -1).status_code == 422)
check("a day can be corrected", put(d0, f"hatch/{day(0)}", 2).json()["hatched"] == 2)
check("more chicks than eggs refused", put(d0, f"hatch/{day(0)}", 13).status_code == 422)

d3, d4 = batch(24), batch(25)
check("a row for each day under hatch day, finish last", [j["key"] for j in d3["schedule"]][-5:] == ["hatch", "hatch1", "hatch2", "hatch3", "finish"])
check("recording a day ticks its row", [j["key"] for j in put(d3, f"hatch/{day(-1)}", 0).json()["schedule"] if j["done"]] == ["set", "hatch2"])
check("a day can be ticked without a number", any(j["key"] == "hatch1" and j["done"] for j in c.put(f"/api/incubation/{d3['id']}/task/hatch1", json={"done": True}).json()["schedule"]))
check("a day that has not come cannot be ticked", c.put(f"/api/incubation/{d3['id']}/task/hatch4", json={"done": True}).status_code == 404)
check("3 days after due: cannot finish", not d3["can_finish"] and put(d3, "finish").status_code == 409)
put(d4, f"hatch/{day(-4)}", 5), put(d4, f"hatch/{day(-2)}", 3), put(d4, "candling/candle7", 1), put(d4, "candling/candle14", 2)
check("the finish job is not a tick box", c.put(f"/api/incubation/{d4['id']}/task/finish", json={"done": True}).status_code == 409)
f = put(d4, "finish")
f = f.json() if f.status_code == 200 else {}
check("4 days after due: finished, totals kept", f.get("closed") and f["hatched"] == 8 and f["failed"] == 3 and f["not_hatched"] == 4 and [d["hatched"] for d in f["hatch_days"]] == [5, None, 3, None, None])
check("a finished batch cannot be changed or finished again", put(d4, f"hatch/{day(-4)}", 1).status_code == 409 and put(d4, "finish").status_code == 409)
check("a finished batch cannot be deleted", c.delete(f"/api/incubation/{d4['id']}").status_code == 409)

def edit(b, eggs, days_ago):
    return c.put(f"/api/incubation/{b['id']}", json={"eggs_set": eggs, "set_at": (today - timedelta(days=days_ago)).isoformat(timespec="minutes")})


e = batch(23)
put(e, f"hatch/{day(-1)}", 4), put(e, "candling/candle7", 2)
x = edit(e, 10, 24).json()
check("egg count and start corrected, due date moves, numbers kept", x["eggs_set"] == 10 and x["hatch_date"] == day(-3) and x["hatched"] == 4 and x["failed"] == 2 and x["not_hatched"] == 6)
check("the tick stays on its calendar day", [j["key"] for j in x["schedule"] if j["done"]] == ["set", "candle7", "hatch2"])
check("fewer eggs than already counted refused", edit(e, 5, 24).status_code == 422)
check("a start that leaves chicks before the due date refused", edit(e, 10, 21).status_code == 422)
check("a start that would finish the batch refused", edit(e, 10, 40).status_code == 422)
check("0 eggs and a bad date refused", edit(e, 0, 24).status_code == 422 and c.put(f"/api/incubation/{e['id']}", json={"eggs_set": 5, "set_at": "x"}).status_code == 422)
check("refused edits changed nothing", [(b["eggs_set"], b["hatch_date"]) for b in c.get("/api/incubation").json()["batches"] if b["id"] == e["id"]] == [(10, day(-3))])
check("a finished batch cannot be edited", edit(d4, 20, 25).status_code == 409)
c.delete(f"/api/incubation/{e['id']}")

g1, k, g2 = batch(1, egg_type="guinea fowl"), batch(1, egg_type="duck"), batch(1, egg_type="Guinea Fowl")
check("serial numbers count per breed", (g1["serial"], k["serial"], g2["serial"]) == ("GF001", "DU001", "GF002"))
c.delete(f"/api/incubation/{g1['id']}")
check("deleting an earlier batch renumbers nothing", batch(1, egg_type="guinea fowl")["serial"] == "GF003" and [b["serial"] for b in c.get("/api/incubation").json()["batches"] if b["id"] == g2["id"]] == ["GF002"])
for b in c.get("/api/incubation").json()["batches"]:
    if b["egg_type"] != "chicken":
        c.delete(f"/api/incubation/{b['id']}")

d14, d15 = batch(35), batch(36)
check("14 days after due: still open", not d14["closed"] and len(d14["hatch_days"]) == 15 and put(d14, f"hatch/{day(0)}", 1).status_code == 200)
check("15 days after due: finished by itself", d15["closed"] and len(d15["hatch_days"]) == 15 and put(d15, "finish").status_code == 409)
out = asyncio.run(incubation.open_due(DB, 14))
check("HAL hears about open batches only", {j["batch_id"] for j in out["incubation_due"] + out["incubation_upcoming"]} == {d0["id"], d3["id"], d14["id"]})
check("HAL is not told about the daily rows", not [j for j in out["incubation_due"] + out["incubation_upcoming"] if j["key"].startswith("hatch") and j["key"] != "hatch"])
all_ = c.get("/api/incubation").json()
check("history lists every batch", {x["id"] for x in all_["batches"]} == {d0["id"], d3["id"], d4["id"], d14["id"], d15["id"]})
check("average is over the finished batches", all_["average"]["batches"] == 2 and all_["average"]["days"][:3] == [2.5, 0, 1.5] and all_["average"]["hatched"] == 4 and all_["average"]["candlings"]["7"] == 1)
pa = all_["progress_average"]["chicken"]
check("progress runs from day 0, over open and finished batches", pa["batches"] == 5 and pa["good"][0] == 100 and pa["hatched"][20] == 0 and pa["hatched"][21] > 0)
print("ALL PASS" if ok else "SOME FAILED")
if __name__ == "__main__":
    sys.exit(0 if ok else 1)
