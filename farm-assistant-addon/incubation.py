"""Farm Assistant > Tools > Incubator (2026-12-21). One table, a small API. The schedule itself is computed (incubation_logic.py), only the batch and what is ticked off is stored."""
import json
import logging
from datetime import datetime, timedelta
from typing import Optional

import asyncpg
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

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


class NewBatch(BaseModel):
    egg_type: str
    eggs_set: int = 0
    set_at: str                       # "2026-12-21T18:30" (the time the eggs went in)
    incubator: Optional[str] = None
    notes: Optional[str] = None


class Done(BaseModel):
    done: bool = True


class Result(BaseModel):
    hatched: Optional[int] = None
    closed: bool = True


def _batch(row, today=None):
    b = dict(row)
    b["done"] = json.loads(b["done"]) if isinstance(b["done"], str) else (b["done"] or {})
    st = logic.status(b, today=today)
    return {"id": b["id"], "egg_type": b["egg_type"], "eggs_set": b["eggs_set"], "set_at": b["set_at"].isoformat(timespec="minutes"),
            "incubator": b["incubator"], "notes": b["notes"], "hatched": b["hatched"], "closed": b["closed"], **st}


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
        return [_batch(x) for x in rows]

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
            row = await c.fetchrow("INSERT INTO incubation_batches (egg_type, eggs_set, set_at, incubator, notes, done) VALUES ($1,$2,$3,$4,$5,$6::jsonb) RETURNING *",
                                   b.egg_type.strip().lower(), b.eggs_set, when, b.incubator, b.notes, json.dumps({"set": when.isoformat(timespec="minutes")}))
        finally:
            await c.close()
        return _batch(row)

    @r.put("/api/incubation/{batch_id}/task/{key}")
    async def tick(batch_id: int, key: str, d: Done):
        c = await conn()
        try:
            row = await c.fetchrow("SELECT * FROM incubation_batches WHERE id=$1", batch_id)
            if not row:
                raise HTTPException(status_code=404, detail="batch not found")
            done = json.loads(row["done"]) if isinstance(row["done"], str) else dict(row["done"] or {})
            if key not in {j["key"] for j in logic.build_schedule(row["egg_type"], row["set_at"])}:
                raise HTTPException(status_code=404, detail="no such job in this batch")
            if d.done:
                done[key] = datetime.now().isoformat(timespec="minutes")
            else:
                done.pop(key, None)
            row = await c.fetchrow("UPDATE incubation_batches SET done=$2::jsonb WHERE id=$1 RETURNING *", batch_id, json.dumps(done))
        finally:
            await c.close()
        return _batch(row)

    @r.put("/api/incubation/{batch_id}/result")
    async def result(batch_id: int, res: Result):
        c = await conn()
        try:
            row = await c.fetchrow("UPDATE incubation_batches SET hatched=$2, closed=$3 WHERE id=$1 RETURNING *", batch_id, res.hatched, res.closed)
        finally:
            await c.close()
        if not row:
            raise HTTPException(status_code=404, detail="batch not found")
        return _batch(row)

    @r.delete("/api/incubation/{batch_id}")
    async def delete(batch_id: int):
        c = await conn()
        try:
            n = await c.execute("DELETE FROM incubation_batches WHERE id=$1", batch_id)
        finally:
            await c.close()
        if n == "DELETE 0":
            raise HTTPException(status_code=404, detail="batch not found")
        return {"deleted": batch_id}

    return r
