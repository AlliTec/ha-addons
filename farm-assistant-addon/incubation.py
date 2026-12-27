"""Farm Assistant > Tools > Incubator (2026-12-21). One table, a small API. The schedule itself is computed (incubation_logic.py), only the batch and what is ticked off is stored."""
import json
import logging
from datetime import datetime, timedelta
from typing import Optional

import asyncpg
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import incubation_logic as logic

CREATE = """
CREATE TABLE IF NOT EXISTS incubation_batches (
    id SERIAL PRIMARY KEY,
    egg_type TEXT NOT NULL,
    eggs_set INTEGER NOT NULL DEFAULT 0,
    set_at TIMESTAMP NOT NULL,
    incubator TEXT,
    notes TEXT,
    done JSONB NOT NULL DEFAULT '{}'::jsonb,
    hatched INTEGER,
    closed BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
)"""
# 2026-12-28: chicks per day {"2026-12-28": 4}, failed eggs per candling {"candle7": 2}, when the user finished the batch
ADD_COLUMNS = """
ALTER TABLE incubation_batches
    ADD COLUMN IF NOT EXISTS hatches JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS discards JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS finished_at TIMESTAMP,
    ADD COLUMN IF NOT EXISTS breed_no INTEGER"""
# batches from before serial numbers (2026-12-28) are numbered per breed in the order the eggs went in
NUMBER_OLD = """
UPDATE incubation_batches b SET breed_no = s.n
FROM (SELECT id, ROW_NUMBER() OVER (PARTITION BY egg_type ORDER BY set_at, id) AS n FROM incubation_batches) s
WHERE s.id = b.id AND b.breed_no IS NULL"""


class NewBatch(BaseModel):
    egg_type: str
    eggs_set: int = 0
    set_at: str                       # "2026-12-21T18:30" (the time the eggs went in)
    incubator: Optional[str] = None
    notes: Optional[str] = None


class Done(BaseModel):
    done: bool = True


class Edit(BaseModel):
    eggs_set: int = Field(ge=1)
    set_at: str


class Count(BaseModel):
    count: int = Field(ge=0)


def _batch(row, today=None):
    b = dict(row)
    for k in ("done", "hatches", "discards"):
        b[k] = json.loads(b[k]) if isinstance(b[k], str) else (b[k] or {})
    res = logic.results(b, today=today)
    b["closed"] = logic.is_closed(b, today)
    st = logic.status(b, today=today)
    st["schedule"] = logic.with_daily_checks(st["schedule"], res["hatch_days"], b["done"], st["of_days"], today)
    return {"id": b["id"], "serial": logic.serial(b["egg_type"], b["breed_no"]), "egg_type": b["egg_type"], "eggs_set": b["eggs_set"], "set_at": b["set_at"].isoformat(timespec="minutes"),
            "incubator": b["incubator"], "notes": b["notes"], "closed": b["closed"], **st, **res}


async def open_due(database_url, days=14, today=None):
    """For HAL (/api/hal/summary): the jobs of open batches that are due now or overdue, and those coming in the next `days`."""
    conn = await asyncpg.connect(database_url)
    try:
        rows = await conn.fetch("SELECT * FROM incubation_batches WHERE NOT closed ORDER BY set_at")
    finally:
        await conn.close()
    today = today or datetime.now().date()
    due, soon = [], []
    for r in rows:
        b = _batch(r, today)
        for j in b["due"]:
            due.append({"batch_id": b["id"], "egg_type": b["egg_type"], "eggs_set": b["eggs_set"], "task": j["title"], "key": j["key"], "due_date": j["date"], "detail": j["detail"], "stage": b["stage"], "day": b["day"]})
        for j in b["schedule"]:
            if not j["done"] and today.isoformat() < j["date"] <= (today + timedelta(days=days)).isoformat():
                soon.append({"batch_id": b["id"], "egg_type": b["egg_type"], "task": j["title"], "key": j["key"], "due_date": j["date"]})
    return {"incubation_due": due, "incubation_upcoming": soon}


def make_router(database_url):
    r = APIRouter()

    async def conn():
        return await asyncpg.connect(database_url)

    async def ensure_table():
        c = await conn()
        try:
            await c.execute(CREATE)
            await c.execute(ADD_COLUMNS)
            await c.execute(NUMBER_OLD)
        finally:
            await c.close()

    r.ensure_table = ensure_table

    @r.get("/api/incubation/guide")
    async def guide():
        return {"species": {k: {**v, "range": list(v["range"])} for k, v in logic.SPECIES.items()}, "tips": logic.COMMON_TIPS}

    @r.get("/api/incubation")
    async def list_batches():
        c = await conn()
        try:
            rows = await c.fetch("SELECT * FROM incubation_batches ORDER BY closed, set_at DESC")
        finally:
            await c.close()
        out = [_batch(x) for x in rows]
        return {"batches": out, "average": logic.average(out), "progress_average": logic.progress_average(out)}

    @r.post("/api/incubation")
    async def add_batch(b: NewBatch):
        try:
            when = datetime.fromisoformat(b.set_at)
            logic.build_schedule(b.egg_type, when)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        if b.eggs_set < 0:
            raise HTTPException(status_code=422, detail="eggs_set cannot be negative")
        c = await conn()
        try:
            async with c.transaction():
                await c.execute("LOCK TABLE incubation_batches IN SHARE ROW EXCLUSIVE MODE")          # two batches started at once must not get the same number
                row = await c.fetchrow("INSERT INTO incubation_batches (egg_type, eggs_set, set_at, incubator, notes, done, breed_no) VALUES ($1,$2,$3,$4,$5,$6::jsonb, "
                                       "(SELECT COALESCE(MAX(breed_no), 0) + 1 FROM incubation_batches WHERE egg_type=$1)) RETURNING *",
                                       b.egg_type.strip().lower(), b.eggs_set, when, b.incubator, b.notes, json.dumps({"set": when.isoformat(timespec="minutes")}))
        finally:
            await c.close()
        return _batch(row)

    async def change(batch_id, edit):
        """Lock the row, let edit(batch) return the columns to store, save. Two phones saving at once cannot lose each other's numbers."""
        c = await conn()
        try:
            async with c.transaction():
                row = await c.fetchrow("SELECT * FROM incubation_batches WHERE id=$1 FOR UPDATE", batch_id)
                if not row:
                    raise HTTPException(status_code=404, detail="batch not found")
                b = _batch(row)
                if b["closed"]:
                    raise HTTPException(status_code=409, detail="this batch is finished")
                new = {k: json.loads(row[k]) if isinstance(row[k], str) else dict(row[k] or {}) for k in ("done", "hatches", "discards")}
                new.update(hatched=row["hatched"], closed=row["closed"], finished_at=row["finished_at"], eggs_set=row["eggs_set"], set_at=row["set_at"])
                edit(b, new)
                if new["eggs_set"] and sum(new["hatches"].values()) + sum(new["discards"].values()) > new["eggs_set"]:
                    raise HTTPException(status_code=422, detail=f"that makes more chicks and failed eggs than the {new['eggs_set']} eggs in this batch")
                row = await c.fetchrow("UPDATE incubation_batches SET done=$2::jsonb, hatches=$3::jsonb, discards=$4::jsonb, hatched=$5, closed=$6, finished_at=$7, eggs_set=$8, set_at=$9 WHERE id=$1 RETURNING *",
                                       batch_id, *(json.dumps(new[k]) for k in ("done", "hatches", "discards")), new["hatched"], new["closed"], new["finished_at"], new["eggs_set"], new["set_at"])
        finally:
            await c.close()
        return _batch(row)

    @r.put("/api/incubation/{batch_id}")
    async def edit_batch(batch_id: int, e: Edit):
        """Correct the number of eggs and when they went in."""
        def edit(b, new):
            try:
                when = datetime.fromisoformat(e.set_at)
                new["hatches"], new["done"] = logic.move_start({"egg_type": b["egg_type"], "set_at": new["set_at"], "hatches": new["hatches"], "done": new["done"]}, when)
            except ValueError as err:
                raise HTTPException(status_code=422, detail=str(err))
            new.update(eggs_set=e.eggs_set, set_at=when)
            new["done"]["set"] = when.isoformat(timespec="minutes")
        return await change(batch_id, edit)

    @r.put("/api/incubation/{batch_id}/task/{key}")
    async def tick(batch_id: int, key: str, d: Done):
        def edit(b, new):
            if key not in {j["key"] for j in b["schedule"]}:
                raise HTTPException(status_code=404, detail="no such job in this batch")
            if key == "finish":
                raise HTTPException(status_code=409, detail="use Batch finished")
            if d.done:
                new["done"][key] = datetime.now().isoformat(timespec="minutes")
            else:
                new["done"].pop(key, None)
        return await change(batch_id, edit)

    @r.put("/api/incubation/{batch_id}/candling/{key}")
    async def candling(batch_id: int, key: str, n: Count):
        """Failed eggs taken out at one candling; also ticks that candling."""
        def edit(b, new):
            c = next((c for c in b["candlings"] if c["key"] == key), None)
            if not c:
                raise HTTPException(status_code=404, detail="no such candling in this batch")
            new["discards"][key] = n.count
            new["done"].setdefault(key, datetime.now().isoformat(timespec="minutes"))
        return await change(batch_id, edit)

    @r.put("/api/incubation/{batch_id}/hatch/{day}")
    async def hatch(batch_id: int, day: str, n: Count):
        """Chicks hatched on one day (YYYY-MM-DD), from the due date to today; also ticks that day."""
        def edit(b, new):
            d = next((d for d in b["hatch_days"] if d["date"] == day), None)
            if not d:
                raise HTTPException(status_code=422, detail=f"chicks can be recorded from {b['hatch_date']} to {b['finish_by']}, not ahead of time")
            new["hatches"][day] = n.count
            new["done"].setdefault(logic.hatch_key(d["day"]), datetime.now().isoformat(timespec="minutes"))
        return await change(batch_id, edit)

    @r.put("/api/incubation/{batch_id}/finish")
    async def finish(batch_id: int):
        def edit(b, new):
            if not b["can_finish"]:
                raise HTTPException(status_code=409, detail=f"this batch can be finished from {b['finish_from']}")
            now = datetime.now()
            new.update(hatched=b["hatched"], closed=True, finished_at=now)
            new["done"]["finish"] = now.isoformat(timespec="minutes")
        return await change(batch_id, edit)

    @r.delete("/api/incubation/{batch_id}")
    async def delete(batch_id: int):
        c = await conn()
        try:
            row = await c.fetchrow("SELECT * FROM incubation_batches WHERE id=$1", batch_id)
            if not row:
                raise HTTPException(status_code=404, detail="batch not found")
            if _batch(row)["closed"]:
                raise HTTPException(status_code=409, detail="finished batches are kept as history")
            await c.execute("DELETE FROM incubation_batches WHERE id=$1", batch_id)
        finally:
            await c.close()
        return {"deleted": batch_id}

    return r
