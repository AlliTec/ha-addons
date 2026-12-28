"""HAL's service visits against a throwaway Postgres (never the farm's database): FARM_TEST_DB=postgresql://... python test_farm_service.py"""
import asyncio
import os
from datetime import date, timedelta

import asyncpg

import farm_service as fs

DB = os.environ["FARM_TEST_DB"]
assert "127.0.0.1" in DB, "throwaway database only"
D = date.today()


async def main():
    c = await asyncpg.connect(DB)
    await c.execute("""DROP TABLE IF EXISTS asset_inventory, asset_usage_log, maintenance_schedules, chemical_inventory, calendar_entries CASCADE;
        CREATE TABLE asset_inventory (id SERIAL PRIMARY KEY, name TEXT, make TEXT, model TEXT, year INT, category TEXT, status TEXT, body_feature TEXT, badge TEXT, serial_number TEXT, notes TEXT);
        CREATE TABLE asset_usage_log (id SERIAL, asset_id INT, timestamp TIMESTAMP, usage_type TEXT, usage_value NUMERIC, notes TEXT);
        CREATE TABLE maintenance_schedules (id SERIAL PRIMARY KEY, asset_id INT, task_description TEXT, due_date DATE, completed_date DATE, status TEXT, is_unscheduled BOOLEAN,
            meter_reading NUMERIC, interval_type TEXT CONSTRAINT maintenance_schedules_interval_type_check CHECK (interval_type IN ('hours', 'km')), interval_value NUMERIC, last_maintenance_usage NUMERIC, notes TEXT);
        CREATE TABLE chemical_inventory (id SERIAL, name TEXT, chemical_type TEXT, purpose TEXT, quantity INT, unit TEXT, location TEXT, expiry_date DATE, notes TEXT);
        CREATE TABLE calendar_entries (id SERIAL PRIMARY KEY, entry_date DATE, category TEXT, title TEXT, description TEXT, related_id INT, related_name TEXT, entry_type TEXT,
            created_at TIMESTAMPTZ, updated_at TIMESTAMPTZ, date_completed DATE);
        INSERT INTO asset_inventory (name, make, model, year, serial_number) VALUES ('Tractor', 'Kubota', 'M9540', 2012, 'SECRET');
        INSERT INTO chemical_inventory (name, quantity, unit) VALUES ('15W-40', 20, 'L');
        INSERT INTO maintenance_schedules (asset_id, task_description, notes) VALUES (1, 'Engine oil and filter', 'entered by Dale');
        INSERT INTO calendar_entries (entry_date, category, title, description, related_id, entry_type) VALUES (CURRENT_DATE + 3, 'asset', 'His own entry', 'his', 1, 'event')""")
    await c.executemany("INSERT INTO asset_usage_log (asset_id, timestamp, usage_type, usage_value) VALUES (1, $1, 'hours', $2)",
                        [(__import__("datetime").datetime.now() - timedelta(days=d), v) for d, v in ((100, 400), (0, 500))])
    r = await fs.register(DB)
    assert r["assets"][0]["usage"]["now"] == 500 and r["assets"][0]["usage"]["per_day"] == 1 and "SECRET" not in str(r) and r["chemicals"][0]["name"] == "15W-40"
    months = fs.Visit(asset_id=1, entry_date=D + timedelta(days=9), title="Service: Tractor", services=[fs.Service(task="Coolant", due_date=D, interval_type="months", interval_value=24)])
    try:
        await fs.save_visit(DB, months)
        raise SystemExit("the old rule should refuse months")
    except asyncpg.CheckViolationError:
        pass
    await fs.ensure_intervals(DB)
    await fs.ensure_intervals(DB)
    old = await fs.save_visit(DB, months)
    v = lambda d: fs.Visit(asset_id=1, entry_date=d, title="Service: Tractor", description="parts", services=[fs.Service(task="Engine oil and filter", due_date=d, interval_type="hours", interval_value=250)])
    a = await fs.save_visit(DB, v(D + timedelta(days=9)))
    b = await fs.save_visit(DB, v(D + timedelta(days=16)))
    assert a == b, "the same visit is moved, not added again"
    assert not await c.fetchval("SELECT count(*) FROM maintenance_schedules WHERE id = $1", old["schedule_ids"][0]), "his own dropped job is gone, Dale's row stays (checked below)"
    assert await c.fetchval("SELECT count(*) FROM calendar_entries") == 2 and await c.fetchval("SELECT count(*) FROM maintenance_schedules") == 2
    assert await c.fetchval("SELECT description FROM calendar_entries WHERE title = 'His own entry'") == "his" and await c.fetchval("SELECT due_date FROM maintenance_schedules WHERE notes = 'entered by Dale'") is None
    await c.execute("UPDATE maintenance_schedules SET completed_date = CURRENT_DATE, status = 'completed' WHERE id = $1", a["schedule_ids"][0])
    assert (await fs.save_visit(DB, v(D + timedelta(days=200))))["schedule_ids"] != a["schedule_ids"], "a completed service is never reopened"
    try:
        await fs.save_visit(DB, fs.Visit(**{**v(D).model_dump(), "asset_id": 99}))
        raise SystemExit("unknown machine accepted")
    except fs.HTTPException as e:
        assert e.status_code == 404
    await c.close()
    # the LAN guard, on the real app: HAL's token reaches this one write and no other
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")).read()
    assert '(request.method, request.url.path) == ("POST", "/api/hal/service-visit")' in src
    print("ALL PASS")

asyncio.run(main())
