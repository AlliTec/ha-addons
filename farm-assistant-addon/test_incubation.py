"""API test for the incubator with an in-memory stand-in for Postgres (never touches the real database)."""
import asyncio
import json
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
        if sql.lstrip().startswith("CREATE"):
            return "CREATE TABLE"
        if sql.startswith("DELETE"):
            return "DELETE 1" if ROWS.pop(a[0], None) else "DELETE 0"

    async def close(self):
        pass

    async def fetch(self, sql, *a):
        rows = list(ROWS.values())
        return [r for r in rows if not r["closed"]] if "WHERE NOT closed" in sql else rows

    async def fetchrow(self, sql, *a):
        if sql.startswith("INSERT"):
            _n[0] += 1
            r = dict(id=_n[0], egg_type=a[0], eggs_set=a[1], set_at=a[2], incubator=a[3], notes=a[4], done=a[5], hatched=None, closed=False)
            ROWS[r["id"]] = r
            return r
        r = ROWS.get(a[0])
        if r and sql.startswith("UPDATE") and "done=" in sql:
            r["done"] = a[1]
        elif r and sql.startswith("UPDATE"):
            r["hatched"], r["closed"] = a[1], a[2]
        return r


async def fake_connect(*a, **k):
    return FakeConn()


asyncpg.connect = fake_connect
app = FastAPI()
app.include_router(incubation.make_router("fake"))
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
out = asyncio.run(incubation.open_due("fake", 14))
check("HAL summary lists the due job and upcoming ones", [d["key"] for d in out["incubation_due"]] == ["candle7"] and {"candle14", "lockdown", "hatch"} <= {d["key"] for d in out["incubation_upcoming"]})
r = c.put(f"/api/incubation/{b['id']}/result", json={"hatched": 9, "closed": True}).json()
check("record hatch closes the batch and silences it", r["closed"] and r["hatched"] == 9 and r["due"] == [])
check("closed batch is not in HAL's list", asyncio.run(incubation.open_due("fake", 14)) == {"incubation_due": [], "incubation_upcoming": []})
check("delete works, second delete 404", c.delete(f"/api/incubation/{b['id']}").status_code == 200 and c.delete(f"/api/incubation/{b['id']}").status_code == 404)
print("ALL PASS" if ok else "SOME FAILED")
if __name__ == "__main__":
    sys.exit(0 if ok else 1)
