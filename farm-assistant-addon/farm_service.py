"""HAL's service planning (2026-12-28, Dale: "He should be scheduling the services and making a parts list ... updating the Farm Assistant Calendar").
register() is what HAL reads: machinery with its hours, service history, chemicals. save_visit() is the ONLY thing HAL may write: one service visit for one machine
(its schedules and one calendar entry). It changes nothing that does not carry HAL's own mark, so records people entered are never touched."""
from datetime import date
from typing import List, Optional

import asyncpg
from fastapi import HTTPException
from pydantic import BaseModel, Field

import farm_forecast

MARK = "[HAL]"

# 2026-12-29: the form offers days, weeks, months and years, but the database's own rule refused at least months (HAL's Golf, printer and AMS visits failed on it)
INTERVALS = """
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'maintenance_schedules'::regclass AND conname = 'maintenance_schedules_interval_type_check'
                 AND pg_get_constraintdef(oid) LIKE '%weeks%' AND pg_get_constraintdef(oid) LIKE '%months%' AND pg_get_constraintdef(oid) LIKE '%years%') THEN
    ALTER TABLE maintenance_schedules DROP CONSTRAINT IF EXISTS maintenance_schedules_interval_type_check;
    ALTER TABLE maintenance_schedules ADD CONSTRAINT maintenance_schedules_interval_type_check
      CHECK (interval_type IN ('hours', 'km', 'days', 'weeks', 'months', 'years')) NOT VALID;
  END IF;
END $$"""


async def ensure_intervals(db):
    conn = await asyncpg.connect(db)
    try:
        await conn.execute(INTERVALS)
    finally:
        await conn.close()


class Service(BaseModel):
    task: str = Field(min_length=3, max_length=200)
    due_date: date
    interval_type: Optional[str] = Field(None, max_length=30)
    interval_value: Optional[float] = Field(None, gt=0)
    last_maintenance_usage: Optional[float] = Field(None, ge=0)
    notes: str = Field("", max_length=4000)


class Visit(BaseModel):
    asset_id: int
    entry_date: date
    title: str = Field(min_length=3, max_length=200)
    description: str = Field("", max_length=8000)
    services: List[Service] = Field(min_length=1, max_length=30)


async def register(db):
    conn = await asyncpg.connect(db)
    try:
        async with conn.transaction(readonly=True):
            assets = await conn.fetch("SELECT id, name, make, model, year, category, status, body_feature, badge, notes FROM asset_inventory ORDER BY id LIMIT 500")      # no serial, registration or insurance details
            usage = await conn.fetch("""SELECT asset_id, timestamp, usage_type, usage_value FROM asset_usage_log
                WHERE usage_value IS NOT NULL ORDER BY asset_id, timestamp""")
            maint = await conn.fetch("""SELECT id, asset_id, task_description AS task, due_date, completed_date, status, meter_reading, interval_type, interval_value,
                (COALESCE(notes, '') LIKE '[HAL]%') AS by_hal FROM maintenance_schedules ORDER BY id DESC LIMIT 1000""")
            chem = await conn.fetch("SELECT id, name, chemical_type, purpose, quantity, unit, location, expiry_date, notes FROM chemical_inventory ORDER BY name LIMIT 500")
            visits = await conn.fetch("""SELECT id, related_id AS asset_id, entry_date, date_completed FROM calendar_entries
                WHERE category = 'asset' AND description LIKE '[HAL]%'""")
    finally:
        await conn.close()
    by = {}
    for u in usage:
        by.setdefault(u["asset_id"], []).append(u)
    out = []
    for a in assets:
        a = dict(a)
        if by.get(a["id"]):
            last = by[a["id"]][-1]
            same = [(u["timestamp"], u["usage_value"]) for u in by[a["id"]] if u["usage_type"] == last["usage_type"]][-60:]
            a["usage"] = {"type": last["usage_type"], "now": float(last["usage_value"]), "read_on": last["timestamp"].date().isoformat(), "per_day": farm_forecast.usage_rate(same)}
        out.append(a)
    return {"assets": out, "maintenance": [dict(m) for m in maint], "chemicals": [dict(c) for c in chem], "hal_visits": [dict(v) for v in visits]}


async def save_visit(db, v):
    conn = await asyncpg.connect(db)
    try:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(761228)")      # two runs at once must not both insert
            asset = await conn.fetchrow("SELECT name, make, model FROM asset_inventory WHERE id = $1", v.asset_id)
            if not asset:
                raise HTTPException(status_code=404, detail="Asset not found")
            ids = []
            for s in v.services:
                notes = f"{MARK} {s.notes}"
                sid = await conn.fetchval("""SELECT id FROM maintenance_schedules WHERE asset_id = $1 AND task_description = $2 AND completed_date IS NULL
                    AND status IS DISTINCT FROM 'completed' AND notes LIKE '[HAL]%' LIMIT 1""", v.asset_id, s.task)
                if sid:
                    await conn.execute("""UPDATE maintenance_schedules SET due_date = $2, interval_type = $3, interval_value = $4, last_maintenance_usage = $5, notes = $6
                        WHERE id = $1""", sid, s.due_date, s.interval_type, s.interval_value, s.last_maintenance_usage, notes)
                else:
                    sid = await conn.fetchval("""INSERT INTO maintenance_schedules (asset_id, task_description, due_date, status, is_unscheduled, interval_type, interval_value,
                        last_maintenance_usage, notes) VALUES ($1, $2, $3, 'scheduled', FALSE, $4, $5, $6, $7) RETURNING id""",
                                              v.asset_id, s.task, s.due_date, s.interval_type, s.interval_value, s.last_maintenance_usage, notes)
                ids.append(sid)
            await conn.execute("""DELETE FROM maintenance_schedules WHERE asset_id = $1 AND notes LIKE '[HAL]%' AND completed_date IS NULL
                AND status IS DISTINCT FROM 'completed' AND NOT (id = ANY($2::int[]))""", v.asset_id, ids)      # HAL's own open jobs that are no longer in his plan
            text = f"{MARK} {v.description}"
            eid = await conn.fetchval("""SELECT id FROM calendar_entries WHERE related_id = $1 AND category = 'asset' AND date_completed IS NULL
                AND entry_date >= CURRENT_DATE AND description LIKE '[HAL]%' ORDER BY entry_date LIMIT 1""", v.asset_id)
            if eid:
                await conn.execute("UPDATE calendar_entries SET entry_date = $2, title = $3, description = $4 WHERE id = $1", eid, v.entry_date, v.title, text)
            else:
                eid = await conn.fetchval("""INSERT INTO calendar_entries (entry_date, category, title, description, related_id, related_name, entry_type, created_at, updated_at)
                    VALUES ($1, 'asset', $2, $3, $4, $5, 'event', NOW(), NOW()) RETURNING id""", v.entry_date, v.title, text, v.asset_id,
                                          " ".join(str(x) for x in (asset["name"], "-", asset["make"], asset["model"]) if x)[:255])
        return {"entry_id": eid, "schedule_ids": ids}
    finally:
        await conn.close()
