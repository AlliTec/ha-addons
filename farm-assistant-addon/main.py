
import json
import os
import sys
import asyncpg
import logging
from datetime import datetime, timedelta
from fastapi import FastAPI, Request, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from typing import List, Dict, Optional
import zipfile
import tempfile

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

# --- Database Setup ---

def get_config():
    """Loads addon configuration from /data/options.json or local data/options.json."""
    # Try local data directory first for development
    config_path = "data/options.json"
    if not os.path.exists(config_path):
        # Fall back to production path
        config_path = "/data/options.json"
        if not os.path.exists(config_path):
            logging.error(f"Configuration file not found at {config_path}. Please configure the addon and start it again.")
            sys.exit(1)
    
    try:
        with open(config_path, "r") as f:
            config = json.load(f)
        
        required_keys = ["db_host", "db_user", "db_password", "db_name"]
        if not all(key in config and config[key] for key in required_keys):
            logging.error("Database configuration is incomplete. Please provide values for db_host, db_user, db_password, and db_name.")
            sys.exit(1)
            
        return config
    except json.JSONDecodeError:
        logging.error(f"Invalid JSON in {config_path}. Please check the file content.")
        sys.exit(1)

config = get_config()

DB_HOST = config.get("db_host")
DB_PORT = config.get("db_port", 5432)
DB_USER = config.get("db_user")
DB_PASSWORD = config.get("db_password")
DB_NAME = config.get("db_name")

logging.info(f"Database configuration loaded: Host={DB_HOST}, Port={DB_PORT}, User={DB_USER}, DB={DB_NAME}")

DATABASE_URL = f"postgresql://{DB_USER}:{DB_PASSWORD}@{DB_HOST}:{DB_PORT}/{DB_NAME}"

async def check_connection():
    """Checks if a connection to the database can be established."""
    try:
        logging.info(f"Attempting to connect to the database at {DB_HOST}...")
        conn = await asyncpg.connect(DATABASE_URL, timeout=10)
        await conn.close()
        logging.info("Database connection successful.")
        return True
    except Exception as e:
        logging.error(f"Database connection failed. Please check your configuration. Error: {e}")
        return False

# --- FastAPI App ---

app = FastAPI()

# Add CORS middleware to allow browser requests
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

HAL_TOKEN = config.get("hal_api_token") or ""
INGRESS_HOSTS = {"172.30.32.2", "127.0.0.1"}   # HA Supervisor ingress proxy (and the container itself)

@app.middleware("http")
async def lan_guard(request: Request, call_next):
    """The add-on port is published on the LAN for HAL. The full app (edit, delete, restore) stays ingress-only;
    the LAN gets ONLY the read-only /api/hal/* routes and HAL's one write (a service visit, farm_service.py), and only with the bearer token."""
    if request.client and request.client.host in INGRESS_HOSTS:
        return await call_next(request)
    if (request.url.path.startswith("/api/hal/") and (request.method == "GET" or (request.method, request.url.path) == ("POST", "/api/hal/service-visit")) and HAL_TOKEN
            and request.headers.get("authorization") == f"Bearer {HAL_TOKEN}"):
        return await call_next(request)
    return JSONResponse(status_code=401, content={"detail": "unauthorised"})

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Return validation errors as JSON instead of HTML"""
    return JSONResponse(
        status_code=422,
        content={"detail": exc.errors()}
    )

@app.on_event("startup")
async def startup_event():
    if not await check_connection():
        logging.error("Database connection failed. The application will not work correctly.")
    await create_chemical_table()
    try:
        await incubation_router.ensure_table()
    except Exception as e:      # the rest of the app must still start
        logging.error(f"incubation table not ready: {e}")
    try:
        await farm_service.ensure_intervals(DATABASE_URL)
    except Exception as e:
        logging.error(f"service intervals not ready: {e}")

import incubation
import farm_forecast
import farm_service
incubation_router = incubation.make_router(DATABASE_URL)
app.include_router(incubation_router)

# Use local paths for development, production paths for container
static_dir = "static" if os.path.exists("static") else "/app/static"
templates_dir = "templates" if os.path.exists("templates") else "/app/templates"

app.mount("/static", StaticFiles(directory=static_dir), name="static")
templates = Jinja2Templates(directory=templates_dir)

@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    """Catch-all handler to ensure all errors return JSON"""
    logging.error(f"Unhandled exception: {exc}")
    return JSONResponse(
        status_code=500,
        content={"detail": str(exc)}
    )

# --- Pydantic Models ---

class Animal(BaseModel):
    tag_id: Optional[str] = None
    name: str
    gender: Optional[str] = None
    breed: Optional[str] = None
    birth_date: Optional[str] = None
    health_status: Optional[str] = None
    notes: Optional[str] = None
    dam_id: Optional[int] = None
    sire_id: Optional[int] = None
    features: Optional[str] = None
    photo_path: Optional[str] = None
    photo_mime_type: Optional[str] = None
    pic: Optional[str] = None
    dod: Optional[str] = None
    status: Optional[str] = None
    weight: Optional[float] = None

class Event(BaseModel):
    date: str
    time: str
    category: str  # 'livestock' or 'asset'
    item_id: int
    title: str
    duration: float
    notes: Optional[str] = None
    status: str = 'scheduled'  # scheduled, in_progress, completed, cancelled
    priority: str = 'medium'  # low, medium, high, urgent
    date_completed: Optional[str] = None
    actual_duration: Optional[float] = None

def get_animal_type(gender):
    if gender in ["Cow", "Bull", "Steer", "Heifer"]:
        return "Cattle"
    elif gender in ["Bitch", "Dog"]:
        return "Dog"
    elif gender in ["Queen", "Tom"]:
        return "Cat"
    elif gender in ["Hen", "Rooster", "Cockerel", "Pullet", "Capon"]:
        return "Chicken"
    elif gender in ["Doe", "Buck", "Kid", "Wether", "Billy", "Nanny"]:
        return "Goat"
    elif gender in ["Ewe", "Ram", "Lamb", "Wether"]:
        return "Sheep"
    elif gender in ["Sow", "Boar", "Gilt", "Barrow", "Piglet"]:
        return "Pig"
    elif gender in ["Mare", "Stallion", "Gelding", "Foal", "Colt", "Filly"]:
        return "Horse"
    elif gender in ["Jack", "Jenny", "Foal", "Colt", "Filly"]:
        return "Donkey"
    elif gender in ["Female", "Stud", "Gelding"]:  # Llama and Alpaca
        return "Llama"  # Default to Llama, will be overridden by category field if available
    elif gender in ["Goose", "Gander"]:
        return "Goose"
    elif gender in ["Hen", "Drake"]:
        return "Duck"
    elif gender in ["Tom", "Hen"]:  # Turkey
        return "Turkey"
    elif gender in ["Buck", "Doe"]:  # Rabbit
        return "Rabbit"
    else:
        return None





# --- API Endpoints ---

@app.get("/", response_class=HTMLResponse)
async def read_item(request: Request):
    # Read version from config.yaml for cache-busting
    import os
    addon_version = "unknown"
    
    # Try multiple possible paths for config.yaml
    config_paths = [
        'config.yaml',  # Relative path
        '/data/config.yaml',  # Home Assistant data path
        os.path.join(os.path.dirname(__file__), 'config.yaml'),  # Script directory
        '/home/sog/ai-projects/ha-addons/farm-assistant-addon/config.yaml'  # Absolute fallback
    ]
    
    for config_path in config_paths:
        try:
            with open(config_path, 'r') as f:
                for line in f:
                    if line.startswith('version:'):
                        addon_version = line.split(':')[1].strip().strip('"')
                        break
                if addon_version != "unknown":
                    break
        except:
            continue
    try:
        conn = await asyncpg.connect(DATABASE_URL)
        records = await conn.fetch("""
            SELECT
                lr.id, lr.tag_id, lr.name, lr.breed, lr.birth_date, lr.gender, lr.health_status, lr.notes, lr.created_at, 
                dam.name as dam_name, sire.name as sire_name, 
                lr.status, lr.features, lr.photo_path, lr.pic, lr.dod
            FROM livestock_records lr
            LEFT JOIN livestock_records dam ON lr.dam_id = dam.id
            LEFT JOIN livestock_records sire ON lr.sire_id = sire.id
            ORDER BY lr.name
        """)
        await conn.close()
        animals = [dict(record) for record in records]
        for animal in animals:
            animal['animal_type'] = get_animal_type(animal['gender'])
    except Exception as e:
        animals = []
    return templates.TemplateResponse(request, "index.html", {"addon_version": addon_version, "animals": animals, "timestamp": int(datetime.now().timestamp() * 1000)})





@app.get("/api/hal/summary")
async def hal_summary(days: int = 14):
    """Read-only digest for HAL: what is overdue or due soon on the farm. One call, small, no writes."""
    days = max(1, min(days, 90))
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        async with conn.transaction(readonly=True):
            maint = await conn.fetch("""
                SELECT ms.id, ai.name AS asset, ms.task_description AS task, ms.due_date, ms.status, ms.notes,
                       (ms.due_date - CURRENT_DATE) AS days_until_due
                FROM maintenance_schedules ms JOIN asset_inventory ai ON ai.id = ms.asset_id
                WHERE ms.status IS DISTINCT FROM 'completed' AND ms.completed_date IS NULL
                  AND ms.due_date <= CURRENT_DATE + $1::int
                ORDER BY ms.due_date LIMIT 50""", days)
            cal = await conn.fetch("""
                SELECT id, entry_date, entry_type, category, title, description, related_name, event_time,
                       (entry_date - CURRENT_DATE) AS days_until
                FROM calendar_entries
                WHERE entry_type IN ('action', 'event') AND date_completed IS NULL
                  AND entry_date BETWEEN CURRENT_DATE - 30 AND CURRENT_DATE + $1::int
                ORDER BY entry_date, event_time NULLS LAST LIMIT 80""", days)
            sick = await conn.fetch("""
                SELECT id, name, tag_id, health_status, notes FROM livestock_records
                WHERE dod IS NULL AND health_status IS NOT NULL AND btrim(health_status) <> ''
                  AND lower(btrim(health_status)) NOT IN ('health', 'healthy', 'ok', 'normal', 'well')
                  AND lower(health_status) NOT LIKE '%good%'
                ORDER BY name LIMIT 30""")
            herd = await conn.fetch("""
                SELECT gender, count(*) AS n FROM livestock_records WHERE dod IS NULL GROUP BY gender""")
        rows = lambda rs: [dict(r) for r in rs]
        m, c = rows(maint), rows(cal)
        try:
            inc = await incubation.open_due(DATABASE_URL, days)      # 2026-12-21: egg incubator jobs due or coming up
        except Exception as e:
            logging.error(f"hal_summary incubation failed: {e}")
            inc = {"incubation_due": [], "incubation_upcoming": []}
        return {**inc, "as_of": datetime.now().isoformat(timespec="minutes"), "window_days": days,
                "maintenance_overdue": [x for x in m if x["days_until_due"] < 0],
                "maintenance_due_soon": [x for x in m if x["days_until_due"] >= 0],
                "calendar_overdue": [x for x in c if x["days_until"] < 0],
                "calendar_upcoming": [x for x in c if x["days_until"] >= 0],
                "animals_needing_attention": rows(sick), "living_animals_by_gender": rows(herd)}
    except Exception as e:
        logging.error(f"hal_summary failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.get("/api/hal/register")
async def hal_register():
    """Read-only for HAL: machinery with hours and service history, and the chemical register."""
    return await farm_service.register(DATABASE_URL)

@app.post("/api/hal/service-visit")
async def hal_service_visit(visit: farm_service.Visit):
    """HAL books one machine's service: its schedules and one calendar entry."""
    return await farm_service.save_visit(DATABASE_URL, visit)

@app.get("/api/hal/forecast")
async def hal_forecast(days: int = 14):
    """Read-only predictions for HAL (2026-12-21): when each usage-based service falls due at the current rate of use, which animals are gaining or losing
    weight, chemicals out of date or nearly, and animal treatments not done. Numbers come from farm_forecast.py; this only reads."""
    days = max(1, min(days, 90))
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        async with conn.transaction(readonly=True):
            sched = await conn.fetch("""
                SELECT ms.id, ai.id AS asset_id, ai.name AS asset, ms.task_description AS task, ms.interval_type, ms.interval_value, ms.last_maintenance_usage
                FROM maintenance_schedules ms JOIN asset_inventory ai ON ai.id = ms.asset_id
                WHERE ms.interval_type IN ('hours', 'km') AND ms.interval_value IS NOT NULL
                  AND ms.status IS DISTINCT FROM 'completed' AND ms.completed_date IS NULL LIMIT 100""")
            ids = list({r["asset_id"] for r in sched})
            usage = await conn.fetch("""
                SELECT asset_id, timestamp, usage_type, usage_value FROM asset_usage_log
                WHERE asset_id = ANY($1::int[]) AND timestamp >= NOW() - INTERVAL '90 days' AND usage_value IS NOT NULL ORDER BY asset_id, timestamp""", ids)
            latest = await conn.fetch("""
                SELECT DISTINCT ON (asset_id) asset_id, timestamp, usage_type, usage_value FROM asset_usage_log
                WHERE asset_id = ANY($1::int[]) AND usage_value IS NOT NULL ORDER BY asset_id, timestamp DESC""", ids)
            weights = await conn.fetch("""
                SELECT w.animal_id, lr.name, lr.tag_id, w.weight, w.weight_unit, w.measurement_date
                FROM animal_weight_history w JOIN livestock_records lr ON lr.id = w.animal_id
                WHERE lr.dod IS NULL AND w.measurement_date >= CURRENT_DATE - 180
                ORDER BY w.animal_id, w.measurement_date, w.measurement_time""")
            chem = await conn.fetch("""
                SELECT id, name, chemical_type, expiry_date, quantity, unit, location, (expiry_date - CURRENT_DATE) AS days_left
                FROM chemical_inventory WHERE expiry_date IS NOT NULL AND expiry_date <= CURRENT_DATE + 60 ORDER BY expiry_date LIMIT 30""")
            events = await conn.fetch("""
                SELECT h.id, lr.name, h.title, h.event_date, h.priority, h.status, (h.event_date - CURRENT_DATE) AS days_until
                FROM animal_history h JOIN livestock_records lr ON lr.id = h.animal_id
                WHERE h.status IN ('scheduled', 'in_progress') AND h.date_completed IS NULL AND lr.dod IS NULL
                  AND h.event_date BETWEEN CURRENT_DATE - 60 AND CURRENT_DATE + $1::int ORDER BY h.event_date LIMIT 40""", days)
        by_asset = {}
        for r in usage:
            by_asset.setdefault(r["asset_id"], []).append(r)
        last = {r["asset_id"]: r for r in latest}
        services = []
        for r in sched:
            cur = last.get(r["asset_id"])
            if not cur:
                continue
            same = [(u["timestamp"], u["usage_value"]) for u in by_asset.get(r["asset_id"], []) if u["usage_type"] == cur["usage_type"]]
            f = farm_forecast.service_forecast(cur["usage_value"], r["last_maintenance_usage"], r["interval_value"], farm_forecast.usage_rate(same))
            services.append({"schedule_id": r["id"], "asset": r["asset"], "task": r["task"], "usage_type": cur["usage_type"], "interval": r["interval_value"],
                             "now": float(cur["usage_value"]), "last_reading": cur["timestamp"].date().isoformat(), **f})
        grouped = {}
        for r in weights:
            grouped.setdefault((r["animal_id"], r["name"], r["tag_id"]), []).append((r["measurement_date"], r["weight"], r["weight_unit"]))
        trends = []
        for (aid, name, tag), pts in grouped.items():
            t = farm_forecast.weight_trend(pts)
            if t:
                trends.append({"animal_id": aid, "name": name, "tag_id": tag, "weighings": len(pts), **t})
        rows = lambda rs: [dict(r) for r in rs]
        return {"as_of": datetime.now().isoformat(timespec="minutes"), "window_days": days, "service_forecast": sorted(services, key=lambda x: (x["days_to_due"] is None, x["days_to_due"] or 0)),
                "weight_trends": trends, "chemicals_expiring": rows(chem), "animal_events_open": rows(events)}
    except Exception as e:
        logging.error(f"hal_forecast failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.get("/get_animals")
async def get_animals():
    try:
        conn = await asyncpg.connect(DATABASE_URL)
        records = await conn.fetch("""
            SELECT
                lr.id, lr.tag_id, lr.name, lr.breed, lr.birth_date, lr.gender, lr.health_status, lr.notes, lr.created_at, 
                dam.name as dam_name, sire.name as sire_name, 
                lr.status, lr.features, lr.photo_path, lr.pic, lr.dod
            FROM livestock_records lr
            LEFT JOIN livestock_records dam ON lr.dam_id = dam.id
            LEFT JOIN livestock_records sire ON lr.sire_id = sire.id
            ORDER BY lr.name
        """)
        await conn.close()
        logging.info(f"Fetched {len(records)} animals from database.")
        animals = [dict(record) for record in records]
        for animal in animals:
            animal['animal_type'] = get_animal_type(animal['gender'])
        return animals
    except Exception as e:
        logging.error(f"Error fetching animals: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/animals")
async def get_animals_for_dropdown():
    conn = await asyncpg.connect(DATABASE_URL)
    records = await conn.fetch("SELECT id, name, gender FROM livestock_records ORDER BY name")
    await conn.close()
    animals = [dict(record) for record in records]
    return animals

@app.get("/api/animal-types")
async def get_available_animal_types():
    try:
        conn = await asyncpg.connect(DATABASE_URL)
        records = await conn.fetch("SELECT gender FROM livestock_records WHERE gender IS NOT NULL ORDER BY gender")
        await conn.close()
        
        # Get all unique animal types from existing records
        animal_types = set()
        for record in records:
            animal_type = get_animal_type(record['gender'])
            if animal_type:
                animal_types.add(animal_type)
        
        # Always include "All" option
        available_types = ["All"] + sorted(list(animal_types))
        return available_types
    except Exception as e:
        logging.error(f"Error getting animal types: {e}")
        return ["All"]

@app.get("/get_animal/{animal_id}")
async def get_animal(animal_id: int):
    try:
        conn = await asyncpg.connect(DATABASE_URL)
        record = await conn.fetchrow("""
            SELECT id, tag_id, name, breed, birth_date, gender, health_status, notes, created_at, 
                   dam_id, sire_id, status, features, photo_path, pic, dod,
                   (SELECT name FROM livestock_records WHERE id = lr.dam_id) as dam_name,
                   (SELECT name FROM livestock_records WHERE id = lr.sire_id) as sire_name
            FROM livestock_records lr 
            WHERE lr.id = $1
        """, animal_id)
        
        # Get offspring (animals where this animal is dam or sire)
        offspring = await conn.fetch("""
            SELECT id, name, gender, birth_date 
            FROM livestock_records 
            WHERE dam_id = $1 OR sire_id = $1
            ORDER BY birth_date DESC
        """, animal_id)
        
        await conn.close()
        animal_data = dict(record)
        animal_data['offspring'] = [dict(off) for off in offspring]
        return animal_data
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/delete_animal/{animal_id}")
async def delete_animal(animal_id: int):
    try:
        conn = await asyncpg.connect(DATABASE_URL)
        await conn.execute("DELETE FROM livestock_records WHERE id = $1", animal_id)
        await conn.close()
        return {"message": "Animal deleted successfully"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/add_animal")
async def add_animal(animal: Animal):
    try:
        birth_date = datetime.fromisoformat(animal.birth_date).date() if animal.birth_date else None
        dod = datetime.fromisoformat(animal.dod).date() if animal.dod else None
    except ValueError:
        birth_date = None
        dod = None

    # Clear dod if status is not 'Deceased'
    if animal.status != 'Deceased':
        dod = None

    try:
        conn = await asyncpg.connect(DATABASE_URL)
        result = await conn.fetchval("""
            INSERT INTO livestock_records 
            (tag_id, name, gender, breed, birth_date, health_status, notes, dam_id, sire_id, features, photo_path, pic, dod, status)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
            RETURNING id
        """, animal.tag_id, animal.name, animal.gender, animal.breed, birth_date, animal.health_status, 
              animal.notes, animal.dam_id, animal.sire_id, animal.features, animal.photo_path, 
              animal.pic, dod, animal.status)
        await conn.close()
        return {"message": "Animal added successfully", "id": result}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/update_animal/{animal_id}")
async def update_animal(animal_id: int, animal: Animal):
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        logging.info(f"Updating animal {animal_id} with data: {animal}")
        
        # Convert string dates to date objects for database
        birth_date = datetime.strptime(animal.birth_date, '%Y-%m-%d').date() if animal.birth_date else None
        dod = datetime.strptime(animal.dod, '%Y-%m-%d').date() if animal.dod else None
        
        # Get current animal data to check if weight changed
        current_animal = await conn.fetchrow("SELECT weight FROM livestock_records WHERE id = $1", animal_id)
        current_weight = current_animal['weight'] if current_animal else None
        
        # Update animal record
        await conn.execute("""
            UPDATE livestock_records 
            SET tag_id = $1, name = $2, gender = $3, breed = $4, 
                birth_date = $5, health_status = $6, notes = $7,
                status = $8, dam_id = $9, sire_id = $10, features = $11,
                photo_path = $12, pic = $13, dod = $14, weight = $15
            WHERE id = $16
        """, animal.tag_id, animal.name, animal.gender, animal.breed,
            birth_date, animal.health_status, animal.notes,
            animal.status, animal.dam_id, animal.sire_id, animal.features,
            animal.photo_path, animal.pic, dod, animal.weight, animal_id)
        
        # If weight changed, record it in weight history
        if animal.weight is not None and animal.weight != current_weight:
            await conn.execute("""
                INSERT INTO animal_weight_history (animal_id, weight, weight_unit, measurement_date, measurement_time, notes, recorded_by)
                VALUES ($1, $2, 'kg', CURRENT_DATE, CURRENT_TIME, 'Weight updated during animal edit', 'System')
            """, animal_id, animal.weight)
            
            logging.info(f"Weight history recorded for animal {animal_id}: {animal.weight}kg")
        
        logging.info(f"Animal {animal_id} updated successfully")
        return {"message": "Animal updated successfully"}
    except Exception as e:
        logging.error(f"Error updating animal {animal_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

# --- Event Management Endpoints ---

@app.post("/api/events")
async def add_event(event: Event):
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        logging.info(f"Adding event: {event}")
        
        # Combine date and time into full timestamp
        event_datetime = f"{event.date} {event.time}:00"
        
        if event.category == 'livestock':
            # Add to animal_history table
            event_date = datetime.strptime(event.date, '%Y-%m-%d').date()
            event_time = datetime.strptime(event.time, '%H:%M').time()
            await conn.execute("""
                INSERT INTO animal_history 
                (animal_id, event_date, event_time, title, duration_hours, notes, status, priority, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, NOW())
            """, event.item_id, event_date, event_time, event.title, event.duration, 
                  event.notes, event.status, event.priority)
            
            # Also add to calendar for display
            await conn.execute("""
                INSERT INTO calendar_entries 
                (entry_date, event_time, duration_hours, entry_type, category, title, description, related_id, related_name, created_at)
                VALUES ($1, $2, $3, 'event', $4, $5, $6, $7, 
                        (SELECT name || ' (' || tag_id || ')' FROM livestock_records WHERE id = $7), NOW())
            """, event_date, datetime.strptime(event.time, '%H:%M').time(), event.duration, 'livestock', event.title, event.notes, event.item_id)
            
        elif event.category == 'asset':
            # Add to maintenance_history table
            event_date = datetime.strptime(event.date, '%Y-%m-%d').date()
            await conn.execute("""
                INSERT INTO maintenance_history 
                (asset_id, maintenance_type, start_date, completion_date, duration_hours, notes, status, priority, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, NOW())
            """, event.item_id, event.title, event_date, 
                  event_date if event.status == 'completed' else None, 
                  event.duration, event.notes, event.status, event.priority)
            
            # Also add to calendar for display
            await conn.execute("""
                INSERT INTO calendar_entries 
                (entry_date, event_time, duration_hours, entry_type, category, title, description, related_id, related_name, created_at)
                VALUES ($1, $2, $3, 'event', $4, $5, $6, $7, 
                        (SELECT name || ' (' || make || ' ' || COALESCE(model, '') || ')' FROM asset_inventory WHERE id = $7), NOW())
            """, event_date, datetime.strptime(event.time, '%H:%M').time(), event.duration, 'asset', event.title, event.notes, event.item_id)
        
        logging.info(f"Event added successfully for {event.category} item {event.item_id}")
        return {"message": "Event added successfully", "id": "success"}

    except Exception as e:
        logging.error(f"Error adding event: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.delete("/api/events/{event_id}")
async def delete_event(event_id: int):
    """Delete a calendar event by ID"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        logging.info(f"Deleting event with ID: {event_id}")
        
        # Delete from calendar_entries table
        result = await conn.execute("""
            DELETE FROM calendar_entries 
            WHERE id = $1
        """, event_id)
        
        # Also delete from animal_history if it exists there
        await conn.execute("""
            DELETE FROM animal_history 
            WHERE id = $1
        """, event_id)
        
        # Also delete from maintenance_history if it exists there  
        await conn.execute("""
            DELETE FROM maintenance_history 
            WHERE id = $1
        """, event_id)
        
        logging.info(f"Event {event_id} deleted successfully")
        return {"message": "Event deleted successfully"}

    except Exception as e:
        logging.error(f"Error deleting event: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.get("/api/events/{event_id}")
async def get_event(event_id: int):
    """Get a specific calendar event by ID"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        logging.info(f"Fetching event with ID: {event_id}")
        
        # Get event from calendar_entries table
        event = await conn.fetchrow("""
            SELECT id, entry_date as date, event_time as time, duration_hours as duration,
                   category, title, description as notes, related_id as item_id,
                   entry_type, date_completed, actual_duration_hours as actual_duration
            FROM calendar_entries 
            WHERE id = $1
        """, event_id)
        
        if not event:
            raise HTTPException(status_code=404, detail="Event not found")
        
        # Convert to dict and format time
        event_dict = dict(event)
        if event_dict['time']:
            event_dict['time'] = event_dict['time'].strftime('%H:%M')
        
        # Add default values for fields that don't exist in calendar_entries
        event_dict['status'] = 'scheduled'
        event_dict['priority'] = 'medium'
        
        # Format date_completed if it exists
        if event_dict['date_completed']:
            event_dict['date_completed'] = event_dict['date_completed'].strftime('%Y-%m-%d')
        
        logging.info(f"Event {event_id} retrieved successfully")
        return event_dict
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error fetching event: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.put("/api/events/{event_id}")
async def update_event(event_id: int, event: Event):
    """Update a calendar event by ID"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        logging.info(f"Updating event {event_id}: {event}")
        
        # Combine date and time into full timestamp
        event_datetime = f"{event.date} {event.time}:00"
        
        # Update calendar_entries table
        event_date = datetime.strptime(event.date, '%Y-%m-%d').date()
        event_time = datetime.strptime(event.time, '%H:%M').time() if event.time else None
        date_completed = datetime.strptime(event.date_completed, '%Y-%m-%d').date() if event.date_completed else None
        await conn.execute("""
            UPDATE calendar_entries 
            SET entry_date = $1, event_time = $2, duration_hours = $3, category = $4, 
                title = $5, description = $6, related_id = $7, date_completed = $8, 
                actual_duration_hours = $9, updated_at = NOW()
            WHERE id = $10
        """, event_date, event_time, event.duration, 
              event.category, event.title, event.notes, event.item_id, date_completed, 
              event.actual_duration, event_id)
        
        # Update animal_history if it's a livestock event
        if event.category == 'livestock':
            event_date = datetime.strptime(event.date, '%Y-%m-%d').date()
            event_time = datetime.strptime(event.time, '%H:%M').time()
            date_completed = datetime.strptime(event.date_completed, '%Y-%m-%d').date() if event.date_completed else None
            await conn.execute("""
                UPDATE animal_history 
                SET event_date = $1, event_time = $2, title = $3, duration_hours = $4, 
                    notes = $5, status = $6, priority = $7, date_completed = $8, 
                    actual_duration_hours = $9, updated_at = NOW()
                WHERE id = $10
            """, event_date, event_time, event.title, event.duration, 
                  event.notes, event.status, event.priority, date_completed, 
                  event.actual_duration, event_id)
        
        # Update maintenance_history if it's an asset event
        elif event.category == 'asset':
            event_date = datetime.strptime(event.date, '%Y-%m-%d').date()
            date_completed = datetime.strptime(event.date_completed, '%Y-%m-%d').date() if event.date_completed else None
            await conn.execute("""
                UPDATE maintenance_history 
                SET maintenance_type = $1, start_date = $2, completion_date = $3, 
                    duration_hours = $4, notes = $5, status = $6, priority = $7, 
                    date_completed = $8, actual_duration_hours = $9, updated_at = NOW()
                WHERE id = $10
            """, event.title, event_date, 
                  date_completed if event.status == 'completed' else None, 
                  event.duration, event.notes, event.status, event.priority, 
                  date_completed, event.actual_duration, event_id)
        
        logging.info(f"Event {event_id} updated successfully")
        return {"message": "Event updated successfully"}
        
    except Exception as e:
        logging.error(f"Error updating event: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

class MaintenanceScheduleCreate(BaseModel):
    asset_id: int
    task_description: str
    due_date: str  # Mandatory field
    completed_date: Optional[str] = None
    status: Optional[str] = "pending"
    is_unscheduled: Optional[bool] = False
    maintenance_trigger_type: Optional[str] = None
    maintenance_trigger_value: Optional[int] = None
    last_maintenance_usage: Optional[float] = None
    meter_reading: Optional[int] = None
    interval_type: str  # Mandatory field
    interval_value: int  # Mandatory field
    cost: Optional[float] = None
    supplier: Optional[str] = None
    invoice_number: Optional[str] = None
    notes: Optional[str] = None

@app.post("/api/maintenance-schedule")
async def create_maintenance_schedule(schedule: MaintenanceScheduleCreate):
    # Create the maintenance schedule
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Convert date strings to date objects for asyncpg
        # due_date is now mandatory
        due_date_obj = datetime.strptime(schedule.due_date, '%Y-%m-%d').date()
        completed_date_obj = None
        
        if schedule.completed_date:
            completed_date_obj = datetime.strptime(schedule.completed_date, '%Y-%m-%d').date()
        
        # Convert empty strings to None for database constraints
        maintenance_trigger_type = schedule.maintenance_trigger_type.strip() if schedule.maintenance_trigger_type and schedule.maintenance_trigger_type.strip() else None
        # interval_type is now mandatory
        interval_type = schedule.interval_type.strip() if schedule.interval_type else None
        supplier = schedule.supplier.strip() if schedule.supplier and schedule.supplier.strip() else None
        invoice_number = schedule.invoice_number.strip() if schedule.invoice_number and schedule.invoice_number.strip() else None
        notes = schedule.notes.strip() if schedule.notes and schedule.notes.strip() else None
        
        # Insert maintenance schedule
        query = """
            INSERT INTO maintenance_schedules (
                asset_id, task_description, due_date, completed_date, status, 
                is_unscheduled, maintenance_trigger_type, maintenance_trigger_value,
                last_maintenance_usage, meter_reading, interval_type, interval_value,
                cost, supplier, invoice_number, notes
            ) VALUES (
                $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16
            ) RETURNING id
        """
        
        result = await conn.fetchrow(
            query,
            schedule.asset_id,
            schedule.task_description,
            due_date_obj,
            completed_date_obj,
            schedule.status,
            schedule.is_unscheduled,
            maintenance_trigger_type,
            schedule.maintenance_trigger_value,
            schedule.last_maintenance_usage,
            schedule.meter_reading,
            interval_type,
            schedule.interval_value,
            schedule.cost,
            supplier,
            invoice_number,
            notes
        )
        
        return {"message": "Maintenance schedule created successfully", "id": result['id']}
    finally:
        await conn.close()

@app.post("/api/maintenance/check-schedule")
async def trigger_maintenance_scheduling():
    """Manually trigger maintenance scheduling check"""
    return await check_and_schedule_maintenance()

@app.post("/api/migrate/animal_history")
async def migrate_animal_history():
    """Create animal_history table if it doesn't exist"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Read and execute migration script
        with open('create_animal_history_table.sql', 'r') as f:
            migration_sql = f.read()
        
        await conn.execute(migration_sql)
        logging.info("Animal history table migration completed successfully")
        return {"message": "Animal history table created successfully"}
        
    except Exception as e:
        logging.error(f"Error running animal history migration: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.post("/api/migrate/calendar_entries")
async def migrate_calendar_entries():
    """Create calendar_entries table if it doesn't exist"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Read and execute migration script
        with open('create_calendar_entries_table.sql', 'r') as f:
            migration_sql = f.read()
        
        await conn.execute(migration_sql)
        logging.info("Calendar entries table migration completed successfully")
        return {"message": "Calendar entries table created successfully"}
        
    except Exception as e:
        logging.error(f"Error running calendar entries migration: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.post("/api/migrate/asset_badge")
async def migrate_asset_badge():
    """Add badge field to asset_inventory table"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Read and execute migration script
        with open('add_badge_to_assets.sql', 'r') as f:
            migration_sql = f.read()
        
        await conn.execute(migration_sql)
        logging.info("Asset badge migration completed successfully")
        return {"message": "Asset badge field added successfully"}
        
    except Exception as e:
        logging.error(f"Error running asset badge migration: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.post("/api/migrate/asset_year_body")
async def migrate_asset_year_body():
    """Add year and body_feature fields to asset_inventory table"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Read and execute migration script
        with open('add_year_body_feature_to_assets.sql', 'r') as f:
            migration_sql = f.read()
        
        await conn.execute(migration_sql)
        logging.info("Asset year and body_feature migration completed successfully")
        return {"message": "Asset year and body_feature fields added successfully"}
        
    except Exception as e:
        logging.error(f"Error running asset year/body migration: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.post("/api/migrate/vehicle_data")
async def migrate_vehicle_data():
    """Create vehicle_data table and populate with data"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Create vehicle_data table
        with open('create_vehicle_data_table.sql', 'r') as f:
            migration_sql = f.read()
        await conn.execute(migration_sql)
        
        # Populate vehicle_data table
        with open('populate_vehicle_data.sql', 'r') as f:
            migration_sql = f.read()
        await conn.execute(migration_sql)
        
        logging.info("Vehicle data table migration completed successfully")
        return {"message": "Vehicle data table created and populated successfully"}
        
    except Exception as e:
        logging.error(f"Error running vehicle data migration: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.post("/api/migrate/badge-feature")
async def migrate_badge_feature():
    """Add badge/trim level support to vehicle_data table"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Read and execute the badge migration script
        with open('add_badge_feature_to_vehicle_data.sql', 'r') as f:
            migration_sql = f.read()
        
        await conn.execute(migration_sql)
        
        logging.info("Badge feature migration completed successfully")
        return {"message": "Badge feature added to vehicle data successfully"}
    except Exception as e:
        logging.error(f"Error running badge feature migration: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.post("/api/migrate/weight")
async def migrate_weight_columns():
    """Add weight columns to database tables"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Add weight column to livestock_records
        await conn.execute("""
            ALTER TABLE livestock_records 
            ADD COLUMN IF NOT EXISTS weight DECIMAL(8,2)
        """)
        
        # Add weight columns to animal_history
        await conn.execute("""
            ALTER TABLE animal_history 
            ADD COLUMN IF NOT EXISTS weight DECIMAL(8,2),
            ADD COLUMN IF NOT EXISTS weight_unit VARCHAR(10) DEFAULT 'kg'
        """)
        
        # Create animal_weight_history table
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS animal_weight_history (
                id SERIAL PRIMARY KEY,
                animal_id INTEGER NOT NULL REFERENCES livestock_records(id) ON DELETE CASCADE,
                weight DECIMAL(8,2) NOT NULL,
                weight_unit VARCHAR(10) DEFAULT 'kg',
                measurement_date DATE NOT NULL DEFAULT CURRENT_DATE,
                measurement_time TIME NOT NULL DEFAULT CURRENT_TIME,
                notes TEXT,
                recorded_by VARCHAR(100),
                created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
            )
        """)
        
        # Create indexes
        await conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_livestock_records_weight ON livestock_records(weight);
            CREATE INDEX IF NOT EXISTS idx_animal_history_weight ON animal_history(weight);
            CREATE INDEX IF NOT EXISTS idx_animal_weight_history_animal_id ON animal_weight_history(animal_id);
            CREATE INDEX IF NOT EXISTS idx_animal_weight_history_date ON animal_weight_history(measurement_date);
        """)
        
        return {"message": "Weight columns and tables migrated successfully"}
    except Exception as e:
        logging.error(f"Error in weight migration: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.post("/api/migrate/all")
async def migrate_all():
    """Run all pending migrations"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Run animal history migration
        with open('create_animal_history_table.sql', 'r') as f:
            migration_sql = f.read()
        await conn.execute(migration_sql)
        
        # Run calendar entries migration
        with open('create_calendar_entries_table.sql', 'r') as f:
            migration_sql = f.read()
        await conn.execute(migration_sql)
        
        # Run asset year/body migration
        with open('add_year_body_feature_to_assets.sql', 'r') as f:
            migration_sql = f.read()
        await conn.execute(migration_sql)
        
        # Create vehicle_data table
        with open('create_vehicle_data_table.sql', 'r') as f:
            migration_sql = f.read()
        await conn.execute(migration_sql)
        
        # Populate vehicle_data table
        with open('populate_vehicle_data.sql', 'r') as f:
            migration_sql = f.read()
        await conn.execute(migration_sql)
        
        logging.info("All migrations completed successfully")
        return {"message": "All migrations completed successfully"}
        
    except Exception as e:
        logging.error(f"Error running migrations: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

# --- VIN Decoder Service ---
from vin_decoder import decode_vin, lookup_vehicle_specifications, validate_vin

# --- Vehicle Data Endpoints ---

@app.get("/api/vehicle/makes")
async def get_vehicle_makes(category: str = None):
    """Get all vehicle makes, optionally filtered by category"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        if category:
            makes = await conn.fetch(
                "SELECT DISTINCT make FROM vehicle_data WHERE category = $1 ORDER BY make",
                category
            )
        else:
            makes = await conn.fetch(
                "SELECT DISTINCT make FROM vehicle_data ORDER BY make"
            )
        return [make['make'] for make in makes]
    finally:
        await conn.close()

@app.get("/api/vehicle/models")
async def get_vehicle_models(make: str = None):
    """Get vehicle models, optionally filtered by make"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        if make:
            models = await conn.fetch(
                "SELECT DISTINCT model FROM vehicle_data WHERE make = $1 AND model <> 'Unknown Model' ORDER BY model",
                make
            )
        else:
            models = await conn.fetch(
                "SELECT DISTINCT model FROM vehicle_data ORDER BY model"
            )
        return [model['model'] for model in models]
    finally:
        await conn.close()

@app.get("/api/vehicle/years")
async def get_vehicle_years(make: str = None, model: str = None):
    """Get vehicle years, optionally filtered by make and model"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        if make and model:
            years = await conn.fetch(
                """SELECT DISTINCT year_start, year_end 
                   FROM vehicle_data 
                   WHERE make = $1 AND model = $2 
                   ORDER BY year_start""",
                make, model
            )
        elif make:
            years = await conn.fetch(
                """SELECT DISTINCT year_start, year_end 
                   FROM vehicle_data 
                   WHERE make = $1 
                   ORDER BY year_start""",
                make
            )
        else:
            years = await conn.fetch(
                """SELECT DISTINCT year_start, year_end 
                   FROM vehicle_data 
                   ORDER BY year_start"""
            )
        return [{"year_start": year['year_start'], "year_end": year['year_end']} for year in years]
    finally:
        await conn.close()

@app.get("/api/vehicle/body-types")
async def get_vehicle_body_types(make: str = None, model: str = None, year: int = None):
    """Get vehicle body types, optionally filtered by make, model, and year"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        query = "SELECT DISTINCT body_type FROM vehicle_data WHERE 1=1"
        params = []
        param_count = 0
        
        if make:
            param_count += 1
            query += f" AND make = ${param_count}"
            params.append(make)
        
        if model:
            param_count += 1
            query += f" AND model = ${param_count}"
            params.append(model)
        
        if year:
            param_count += 1
            query += f" AND (${param_count} BETWEEN year_start AND COALESCE(year_end, 9999))"
            params.append(year)
        
        query += " ORDER BY body_type"
        
        body_types = await conn.fetch(query, *params)
        return [body_type['body_type'] for body_type in body_types]
    finally:
        await conn.close()

@app.get("/api/vehicle/badges")
async def get_vehicle_badges(make: str = None, model: str = None, year: int = None, body_type: str = None):
    """Get vehicle badges/trim levels, optionally filtered by make, model, year, and body type"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        query = "SELECT DISTINCT badge FROM vehicle_data WHERE badge IS NOT NULL AND badge != ''"
        params = []
        param_count = 0
        
        if make:
            param_count += 1
            query += f" AND make = ${param_count}"
            params.append(make)
        
        if model:
            param_count += 1
            query += f" AND model = ${param_count}"
            params.append(model)
        
        if year:
            param_count += 1
            query += f" AND (${param_count} BETWEEN year_start AND COALESCE(year_end, 9999))"
            params.append(year)
        
        if body_type:
            param_count += 1
            query += f" AND body_type = ${param_count}"
            params.append(body_type)
        
        query += " ORDER BY badge"
        
        badges = await conn.fetch(query, *params)
        return [badge['badge'] for badge in badges]
    finally:
        await conn.close()

@app.get("/api/vin/decode/{vin}")
async def decode_vin_endpoint(vin: str):
    """Decode VIN and return basic vehicle information"""
    try:
        decoded = decode_vin(vin)
        return decoded
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error decoding VIN: {str(e)}")

@app.get("/api/vin/specifications/{vin}")
async def get_vehicle_specifications(vin: str):
    """Get detailed vehicle specifications from VIN"""
    try:
        specs = lookup_vehicle_specifications(vin)
        return specs
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error getting specifications: {str(e)}")

@app.post("/api/vin/validate")
async def validate_vin_endpoint(request: dict):
    """Validate VIN format and checksum"""
    vin = request.get("vin", "")
    if not vin:
        raise HTTPException(status_code=400, detail="VIN is required")
    
    try:
        is_valid = validate_vin(vin)
        return {"vin": vin, "valid": is_valid}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error validating VIN: {str(e)}")

@app.get("/api/vin/vehicle-data/{vin}")
async def get_vehicle_data_from_vin(vin: str):
    """Decode VIN and return vehicle data in database-compatible format"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # First decode the VIN
        decoded = decode_vin(vin)
        
        if not decoded or not decoded.get('valid'):
            raise HTTPException(status_code=400, detail="Invalid VIN")
        
        # Extract vehicle information from decoded VIN
        manufacturer = decoded.get('manufacturer', '')
        year = decoded.get('year')
        model_info = decoded.get('model_info', {})
        
        # Extract make from manufacturer (e.g., "Ford (Australia)" -> "Ford")
        make = manufacturer.split(' ')[0] if manufacturer else ''
        model = model_info.get('model', '')
        body_type = model_info.get('body_type', '')
        badge = model_info.get('trim', '')
        
        # Look up matching vehicle in database
        query = """
            SELECT make, model, year_start, year_end, body_type, badge, category 
            FROM vehicle_data 
            WHERE make = $1 
            AND model = $2 
            AND ($3 BETWEEN year_start AND COALESCE(year_end, 9999))
            AND body_type = $4
        """
        params = [make, model, year, body_type]
        
        # Add badge filter if available
        if badge:
            query += " AND badge = $5"
            params.append(badge)
        
        query += " LIMIT 1"
        
        result = await conn.fetchrow(query, *params)
        
        if result:
            # Return database record
            return {
                "make": result['make'],
                "model": result['model'],
                "year": year,
                "body_type": result['body_type'],
                "badge": result['badge'],
                "category": result['category'],
                "vin": vin,
                "valid": True,
                "source": "database"
            }
        else:
            # Try to find closest match without badge
            query_no_badge = """
                SELECT make, model, year_start, year_end, body_type, badge, category 
                FROM vehicle_data 
                WHERE make = $1 
                AND model = $2 
                AND ($3 BETWEEN year_start AND COALESCE(year_end, 9999))
                AND body_type = $4
                LIMIT 1
            """
            result_no_badge = await conn.fetchrow(query_no_badge, make, model, year, body_type)
            
            if result_no_badge:
                return {
                    "make": result_no_badge['make'],
                    "model": result_no_badge['model'],
                    "year": year,
                    "body_type": result_no_badge['body_type'],
                    "badge": result_no_badge['badge'],
                    "category": result_no_badge['category'],
                    "vin": vin,
                    "valid": True,
                    "source": "database_closest_match"
                }
            else:
                # Return decoded VIN data even if not found in database
                return {
                    "make": make,
                    "model": model,
                    "year": year,
                    "body_type": body_type,
                    "badge": badge,
                    "vin": vin,
                    "valid": True,
                    "source": "vin_decoder_only"
                }
                
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error looking up vehicle data from VIN: {str(e)}")
    finally:
        await conn.close()

@app.get("/api/vehicle/search")
async def search_vehicles(make: str = None, model: str = None, year: int = None, body_type: str = None, badge: str = None):
    """Search vehicles with multiple filters"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        query = "SELECT make, model, year_start, year_end, body_type, badge, category FROM vehicle_data WHERE 1=1"
        params = []
        param_count = 0
        
        if make:
            param_count += 1
            query += f" AND make = ${param_count}"
            params.append(make)
        
        if model:
            param_count += 1
            query += f" AND model = ${param_count}"
            params.append(model)
        
        if year:
            param_count += 1
            query += f" AND (${param_count} BETWEEN year_start AND COALESCE(year_end, 9999))"
            params.append(year)
        
        if body_type:
            param_count += 1
            query += f" AND body_type = ${param_count}"
            params.append(body_type)
        
        if badge:
            param_count += 1
            query += f" AND badge = ${param_count}"
            params.append(badge)
        
        query += " ORDER BY make, model, year_start"
        
        vehicles = await conn.fetch(query, *params)
        return [
            {
                "make": v['make'],
                "model": v['model'],
                "year_start": v['year_start'],
                "year_end": v['year_end'],
                "body_type": v['body_type'],
                "badge": v['badge'],
                "category": v['category']
            }
            for v in vehicles
        ]
    finally:
        await conn.close()

# --- Vehicle Data Management Endpoints ---

@app.post("/api/vehicle/make")
async def add_vehicle_make(make: str = None, category: str = "Vehicle"):
    """Add a new vehicle make to the database"""
    if not make:
        return {"success": False, "message": "Make is required"}
    
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Check if make already exists
        existing = await conn.fetchval(
            "SELECT COUNT(*) FROM vehicle_data WHERE make = $1 AND category = $2",
            make, category
        )
        
        if existing > 0:
            return {"success": False, "message": "Make already exists"}
        
        # Add a basic entry for the new make
        await conn.execute(
            """
            INSERT INTO vehicle_data (make, model, category)
            VALUES ($1, 'Unknown Model', $2)
            """,
            make, category
        )
        
        return {"success": True, "message": f"Make '{make}' added successfully"}
    finally:
        await conn.close()

@app.post("/api/vehicle/model")
async def add_vehicle_model(make: str = None, model: str = None, category: str = "Vehicle"):
    """Add a new vehicle model to the database"""
    if not make or not model:
        return {"success": False, "message": "Both make and model are required"}
    
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Check if model already exists for this make
        existing = await conn.fetchval(
            "SELECT COUNT(*) FROM vehicle_data WHERE make = $1 AND model = $2",
            make, model
        )
        
        if existing > 0:
            return {"success": False, "message": "Model already exists for this make"}
        
        # Add the new model
        await conn.execute(
            """
            INSERT INTO vehicle_data (make, model, category)
            VALUES ($1, $2, $3)
            """,
            make, model, category
        )
        
        return {"success": True, "message": f"Model '{model}' added for make '{make}'"}
    finally:
        await conn.close()

@app.put("/api/vehicle/model")
async def update_vehicle_model(make: str = None, model: str = None, year_start: int = None, year_end: int = None):
    """Update vehicle model years in the database"""
    if not make or not model:
        return {"success": False, "message": "Both make and model are required"}
    
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Update the model with new years
        await conn.execute(
            """
            UPDATE vehicle_data 
            SET year_start = $1, year_end = $2
            WHERE make = $3 AND model = $4
            """,
            year_start, year_end, make, model
        )
        
        return {"success": True, "message": f"Model '{model}' updated with years {year_start}-{year_end}"}
    except Exception as e:
        return {"success": False, "message": f"Error updating model: {str(e)}"}
    finally:
        await conn.close()

# --- Database Backup and Restore Endpoints ---

@app.get("/api/backup")
async def backup_database():
    """Create a complete backup of all database tables"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Get all table names
        tables = await conn.fetch("""
            SELECT tablename FROM pg_tables 
            WHERE schemaname = 'public' 
            AND tablename IN (
                'asset_inventory', 'animals', 'animal_history', 'animal_weight_history',
                'animal_photos', 'asset_photos', 'vehicle_data', 'calendar_entries'
            )
            ORDER BY tablename
        """)
        
        backup_data = {}
        
        for table in tables:
            table_name = table['tablename']
            # Get all data from the table
            records = await conn.fetch(f"SELECT * FROM {table_name}")
            backup_data[table_name] = [dict(record) for record in records]
        
        # Create backup JSON with metadata
        backup = {
            "version": "1.0",
            "created_at": datetime.now().isoformat(),
            "description": "Farm Assistant Database Backup",
            "tables": backup_data
        }
        
        # Create temporary file
        with tempfile.NamedTemporaryFile(mode='w', suffix='.json', delete=False) as tmp_file:
            json.dump(backup, tmp_file, indent=2, default=str)
            tmp_file_path = tmp_file.name
        
        # Create zip file
        zip_path = tmp_file_path.replace('.json', '.zip')
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            zipf.write(tmp_file_path, f"farm_assistant_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
        
        # Clean up temp JSON file
        os.unlink(tmp_file_path)
        
        return FileResponse(
            path=zip_path,
            filename=f"farm_assistant_backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip",
            media_type="application/zip"
        )
        
    except Exception as e:
        logging.error(f"Backup failed: {e}")
        raise HTTPException(status_code=500, detail=f"Backup failed: {str(e)}")
    finally:
        await conn.close()

@app.post("/api/restore")
async def restore_database(file: UploadFile = File(...)):
    """Restore database from backup file"""
    if not file.filename.endswith('.zip'):
        raise HTTPException(status_code=400, detail="Only ZIP backup files are supported")
    
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Save uploaded file to temp location
        with tempfile.NamedTemporaryFile(delete=False, suffix='.zip') as tmp_zip:
            content = await file.read()
            tmp_zip.write(content)
            tmp_zip_path = tmp_zip.name
        
        # Extract ZIP file
        with tempfile.TemporaryDirectory() as tmp_dir:
            with zipfile.ZipFile(tmp_zip_path, 'r') as zipf:
                zipf.extractall(tmp_dir)
            
            # Find JSON backup file
            backup_files = [f for f in os.listdir(tmp_dir) if f.endswith('.json')]
            if not backup_files:
                raise HTTPException(status_code=400, detail="No JSON backup file found in ZIP")
            
            backup_file = os.path.join(tmp_dir, backup_files[0])
            
            # Load backup data
            with open(backup_file, 'r') as f:
                backup = json.load(f)
            
            # Validate backup format
            if 'tables' not in backup:
                raise HTTPException(status_code=400, detail="Invalid backup format")
            
            # Begin transaction
            async with conn.transaction():
                # Clear existing data (in correct order to avoid foreign key constraints)
                tables_to_clear = [
                    'animal_photos', 'asset_photos', 'animal_weight_history',
                    'calendar_entries', 'animal_history', 'vehicle_data',
                    'asset_inventory', 'animals'
                ]
                
                for table in tables_to_clear:
                    if table in backup['tables']:
                        await conn.execute(f"DELETE FROM {table}")
                        logging.info(f"Cleared table: {table}")
                
                # Restore data
                for table_name, records in backup['tables'].items():
                    if not records:
                        continue
                    
                    # Get column names from first record
                    if records:
                        columns = list(records[0].keys())
                        
                        # Build INSERT query
                        placeholders = ', '.join([f'${i+1}' for i in range(len(columns))])
                        columns_str = ', '.join(columns)
                        
                        for record in records:
                            values = []
                            for col in columns:
                                value = record.get(col)
                                # Handle date conversion for known date columns
                                if value and col in ['purchase_date', 'registration_due', 'insurance_due', 'warranty_expiry_date', 'birth_date', 'event_date']:
                                    if isinstance(value, str):
                                        try:
                                            # Try to parse the date string
                                            value = datetime.strptime(value, '%Y-%m-%d').date()
                                        except ValueError:
                                            try:
                                                # Try datetime format
                                                value = datetime.fromisoformat(value.replace('Z', '+00:00')).date()
                                            except ValueError:
                                                value = None
                                # Handle datetime conversion for known datetime columns
                                elif value and col in ['created_at', 'updated_at']:
                                    if isinstance(value, str):
                                        try:
                                            # Try to parse datetime string
                                            value = datetime.fromisoformat(value.replace('Z', '+00:00'))
                                        except ValueError:
                                            try:
                                                # Try datetime with time format
                                                value = datetime.strptime(value, '%Y-%m-%d %H:%M:%S')
                                            except ValueError:
                                                value = None
                                # Handle time conversion for known time columns
                                elif value and col in ['event_time']:
                                    if isinstance(value, str):
                                        try:
                                            # Parse time string
                                            hours, minutes, seconds = value.split(':')
                                            value = f"{hours.zfill(2)}:{minutes.zfill(2)}:{seconds.zfill(2)}"
                                        except ValueError:
                                            value = None
                                values.append(value)
                            await conn.execute(
                                f"INSERT INTO {table_name} ({columns_str}) VALUES ({placeholders})",
                                *values
                            )
                        
                        logging.info(f"Restored {len(records)} records to {table_name}")
        
        # Clean up temp files
        os.unlink(tmp_zip_path)
        
        return {"success": True, "message": "Database restored successfully"}
        
    except Exception as e:
        logging.error(f"Restore failed: {e}")
        raise HTTPException(status_code=500, detail=f"Restore failed: {str(e)}")
    finally:
        await conn.close()

# --- Asset Management Endpoints ---

class AssetCreate(BaseModel):
    # Basic Information
    name: str
    category: Optional[str] = None
    make: Optional[str] = None
    model: Optional[str] = None
    year: Optional[int] = None
    body_feature: Optional[str] = None
    badge: Optional[str] = None
    serial_number: Optional[str] = None
    quantity: Optional[int] = 1
    
    # Status & Location
    status: Optional[str] = "operational"
    location: Optional[str] = None
    parent_asset_id: Optional[int] = None
    
    # Purchase Information
    purchase_date: Optional[str] = None
    purchase_price: Optional[float] = None
    purchase_location: Optional[str] = None
    warranty_provider: Optional[str] = None
    warranty_expiry_date: Optional[str] = None
    
    # Registration & Insurance
    registration_no: Optional[str] = None
    registration_due: Optional[str] = None
    insurance_info: Optional[str] = None
    insurance_due: Optional[str] = None
    
    # Permits & Documentation
    permit_info: Optional[str] = None
    manual_or_doc_path: Optional[str] = None
    
    # General Notes
    notes: Optional[str] = None
    
    # Usage Information
    usage_type: Optional[str] = None
    usage_value: Optional[float] = None
    usage_notes: Optional[str] = None



def get_next_saturday():
    """Get the date of the next Saturday"""
    today = datetime.now().date()
    days_until_saturday = (5 - today.weekday()) % 7  # Saturday is weekday 5
    if days_until_saturday == 0:
        # Today is Saturday, schedule for next Saturday
        days_until_saturday = 7
    return today + timedelta(days=days_until_saturday)

async def check_and_schedule_maintenance():
    """Check all maintenance schedules and create calendar events for due maintenance"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Get all maintenance schedules with interval-based triggers
        schedules = await conn.fetch("""
            SELECT ms.*, ai.name as asset_name, ai.make, ai.model
            FROM maintenance_schedules ms
            JOIN asset_inventory ai ON ms.asset_id = ai.id
            WHERE ms.interval_type IN ('hours', 'km')      -- months can not be compared with a meter reading
            AND ms.interval_value IS NOT NULL
            AND ms.status != 'completed'
        """)
        
        for schedule in schedules:
            # Get latest usage for this asset
            latest_usage = await conn.fetchrow("""
                SELECT usage_value, usage_type, timestamp 
                FROM asset_usage_log 
                WHERE asset_id = $1 
                ORDER BY timestamp DESC 
                LIMIT 1
            """, schedule['asset_id'])
            
            if not latest_usage:
                logging.info(f"No usage records found for asset {schedule['asset_name']}")
                continue
            
            current_usage = latest_usage['usage_value']
            last_maintenance_usage = schedule['last_maintenance_usage'] or 0
            
            # Calculate usage since last maintenance
            usage_since_last = current_usage - last_maintenance_usage
            
            # Calculate 10% threshold
            threshold = schedule['interval_value'] * 0.1
            remaining_usage = schedule['interval_value'] - usage_since_last
            
            logging.info(f"Asset {schedule['asset_name']}: "
                       f"current={current_usage}, last_maintenance={last_maintenance_usage}, "
                       f"usage_since_last={usage_since_last}, "
                       f"interval={schedule['interval_value']}, "
                       f"remaining={remaining_usage}, threshold={threshold}")
            
            # Check if asset is within 10% of interval
            if remaining_usage <= threshold and remaining_usage > 0:
                # Check if we already have a scheduled event for this maintenance
                existing_event = await conn.fetchrow("""
                    SELECT id FROM calendar_entries 
                    WHERE related_id = $1 
                    AND category = 'asset'
                    AND entry_date >= CURRENT_DATE
                    AND title = $2
                """, schedule['asset_id'], schedule['task_description'])
                
                if existing_event:
                    logging.info(f"Event already scheduled for {schedule['asset_name']} - {schedule['task_description']}")
                    continue
                
                # Schedule maintenance for next Saturday
                next_saturday = get_next_saturday()
                
                # Create calendar event
                await conn.execute("""
                    INSERT INTO calendar_entries (
                        entry_date, category, title, description, related_id, 
                        related_name, entry_type, created_at, updated_at
                    ) VALUES (
                        $1, 'asset', $2, $3, $4, $5, 'event', NOW(), NOW()
                    )
                """, next_saturday, schedule['task_description'], 
                      f"Scheduled maintenance for {schedule['asset_name']}. "
                      f"Current usage: {current_usage:.1f}, Interval: {schedule['interval_value']} {schedule['interval_type']}",
                      schedule['asset_id'], f"{schedule['asset_name']} - {schedule['make']} {schedule['model']}")
                
                logging.info(f"Scheduled maintenance for {schedule['asset_name']} on {next_saturday}: {schedule['task_description']}")
                
                # Update maintenance schedule to mark as scheduled
                await conn.execute("""
                    UPDATE maintenance_schedules 
                    SET status = 'scheduled', due_date = $1
                    WHERE id = $2
                """, next_saturday, schedule['id'])
        
        return {"message": "Maintenance scheduling check completed"}
        
    except Exception as e:
        logging.error(f"Error in maintenance scheduling: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.get("/api/assets")
async def get_assets(parent_id: Optional[int] = None):
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        if parent_id is not None:
            # Return only child assets of the specified parent
            print(f"Fetching assets with parent_id: {parent_id}")
            try:
                 records = await conn.fetch("""
                 SELECT id, name, make, model, location, status, quantity, category,
                         serial_number, purchase_date, registration_no, registration_due,
                         permit_info, insurance_info, insurance_due, warranty_provider,
                         warranty_expiry_date, purchase_price, purchase_location,
                         manual_or_doc_path, notes, parent_asset_id, body_feature, badge, created_at
                 FROM asset_inventory 
                 WHERE parent_asset_id = $1
                  ORDER BY name
                """, parent_id)
                 logging.info(f"Query executed successfully, found {len(records)} records")
            except Exception as e:
                print(f"Database query error: {e}")
                raise
        else:
            # Return all assets
            records = await conn.fetch("""
                 SELECT id, name, make, model, location, status, quantity, category,
                          serial_number, purchase_date, registration_no, registration_due,
                          permit_info, insurance_info, insurance_due, warranty_provider,
                          warranty_expiry_date, purchase_price, purchase_location,
                          manual_or_doc_path, notes, parent_asset_id, body_feature, badge, created_at
                 FROM asset_inventory 
                 ORDER BY name
                """)
        assets = [dict(record) for record in records]
        return assets
    finally:
        await conn.close()

@app.get("/api/asset/{asset_id}")
async def get_asset(asset_id: int):
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        record = await conn.fetchrow("""
            SELECT id, name, make, model, location, status, quantity, category,
                   serial_number, purchase_date, registration_no, registration_due,
                   permit_info, insurance_info, insurance_due, warranty_provider,
                   warranty_expiry_date, purchase_price, purchase_location,
                    manual_or_doc_path, notes, parent_asset_id, body_feature, badge, created_at,
                    year
            FROM asset_inventory 
            WHERE id = $1
        """, asset_id)
        if not record:
            raise HTTPException(status_code=404, detail="Asset not found")
        
        # Get latest usage reading for this asset
        usage_record = await conn.fetchrow("""
            SELECT usage_type, usage_value, timestamp
            FROM asset_usage_log 
            WHERE asset_id = $1 
            ORDER BY timestamp DESC 
            LIMIT 1
        """, asset_id)
        
        asset_data = dict(record)
        if usage_record:
            asset_data['latest_usage'] = {
                'usage_type': usage_record['usage_type'],
                'usage_value': usage_record['usage_value'],
                'timestamp': usage_record['timestamp'].isoformat()
            }
        
        return asset_data
    finally:
        await conn.close()

@app.get("/api/asset/{asset_id}/maintenance")
async def get_asset_maintenance_history(asset_id: int):
    """Get maintenance history for a specific asset"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Get completed maintenance records
        maintenance_records = await conn.fetch("""
            SELECT 'maintenance' as record_type, id, task_description, completed_date, supplier, cost, meter_reading, status,
                   notes, invoice_number, due_date, is_unscheduled, maintenance_trigger_type,
                   maintenance_trigger_value, last_maintenance_usage, interval_type, interval_value
            FROM maintenance_schedules 
            WHERE asset_id = $1 
            ORDER BY completed_date DESC
        """, asset_id)
        
        # Get scheduled calendar events for this asset
        scheduled_events = await conn.fetch("""
            SELECT 'scheduled' as record_type, id, title as task_description, entry_date as completed_date, 
                   NULL as supplier, NULL as cost, NULL as meter_reading, 
                   CASE WHEN entry_date < CURRENT_DATE THEN 'overdue' ELSE 'scheduled' END as status,
                   description as notes, NULL as invoice_number, NULL as due_date, 
                   NULL as is_unscheduled, NULL as maintenance_trigger_type,
                   NULL as maintenance_trigger_value, NULL as last_maintenance_usage, 
                   NULL as interval_type, NULL as interval_value,
                   event_time, duration_hours
            FROM calendar_entries 
            WHERE related_id = $1 AND category = 'asset' AND entry_type = 'event'
            ORDER BY entry_date DESC, event_time DESC
        """, asset_id)
        
        # Combine and sort all records by date
        all_records = []
        
        # Add maintenance records
        for record in maintenance_records:
            all_records.append(dict(record))
        
        # Add scheduled events
        for record in scheduled_events:
            all_records.append(dict(record))
        
        # Sort by date (scheduled events with future dates come after completed ones)
        all_records.sort(key=lambda x: (x['completed_date'] or '9999-12-31'), reverse=True)
        
        return all_records
    finally:
        await conn.close()

@app.get("/api/animal/{animal_id}/weight-history")
async def get_animal_weight_history(animal_id: int):
    """Get weight history for a specific animal"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        records = await conn.fetch("""
            SELECT id, weight, weight_unit, measurement_date, measurement_time, notes, recorded_by, created_at
            FROM animal_weight_history 
            WHERE animal_id = $1 
            ORDER BY measurement_date DESC, measurement_time DESC
        """, animal_id)
        
        return [dict(record) for record in records]
    except Exception as e:
        logging.error(f"Error fetching weight history for animal {animal_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.post("/api/animal/{animal_id}/weight")
async def record_animal_weight(animal_id: int, weight: float, notes: str = None, recorded_by: str = "User"):
    """Record a new weight measurement for an animal"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Insert weight record
        await conn.execute("""
            INSERT INTO animal_weight_history (animal_id, weight, weight_unit, measurement_date, measurement_time, notes, recorded_by)
            VALUES ($1, $2, 'kg', CURRENT_DATE, CURRENT_TIME, $3, $4)
        """, animal_id, weight, notes, recorded_by)
        
        # Update current weight in livestock_records
        await conn.execute("""
            UPDATE livestock_records 
            SET weight = $1 
            WHERE id = $2
        """, weight, animal_id)
        
        logging.info(f"Weight recorded for animal {animal_id}: {weight}kg")
        return {"message": "Weight recorded successfully"}
    except Exception as e:
        logging.error(f"Error recording weight for animal {animal_id}: {str(e)}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        await conn.close()

@app.get("/api/livestock/{animal_id}/history")
async def get_livestock_history(animal_id: int):
    """Get history for a specific animal"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Get completed animal history records
        history_records = await conn.fetch("""
            SELECT 'history' as record_type, id, title as task_description, event_date as completed_date, 
                   NULL as supplier, NULL as cost, NULL as meter_reading, status,
                   notes, NULL as invoice_number, NULL as due_date, 
                   NULL as is_unscheduled, NULL as maintenance_trigger_type,
                   NULL as maintenance_trigger_value, NULL as last_maintenance_usage, 
                   NULL as interval_type, NULL as interval_value,
                   event_time, duration_hours
            FROM animal_history 
            WHERE animal_id = $1 
            ORDER BY event_date DESC
        """, animal_id)
        
        # Get scheduled calendar events for this animal
        scheduled_events = await conn.fetch("""
            SELECT 'scheduled' as record_type, id, title as task_description, entry_date as completed_date, 
                   NULL as supplier, NULL as cost, NULL as meter_reading, 
                   CASE WHEN entry_date < CURRENT_DATE THEN 'overdue' ELSE 'scheduled' END as status,
                   description as notes, NULL as invoice_number, NULL as due_date, 
                   NULL as is_unscheduled, NULL as maintenance_trigger_type,
                   NULL as maintenance_trigger_value, NULL as last_maintenance_usage, 
                   NULL as interval_type, NULL as interval_value,
                   event_time, duration_hours
            FROM calendar_entries 
            WHERE related_id = $1 AND category = 'livestock' AND entry_type = 'event'
            ORDER BY entry_date DESC, event_time DESC
        """, animal_id)
        
        # Combine and sort all records by date
        all_records = []
        
        # Add history records
        for record in history_records:
            all_records.append(dict(record))
        
        # Add scheduled events
        for record in scheduled_events:
            all_records.append(dict(record))
        
        # Sort by date (scheduled events with future dates come after completed ones)
        all_records.sort(key=lambda x: (x['completed_date'] or '9999-12-31'), reverse=True)
        
        return all_records
    finally:
        await conn.close()

@app.post("/api/animal/{animal_id}/photo")
async def upload_animal_photo(animal_id: int, file: UploadFile = File(...)):
    """Upload and store a photo for an animal"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Validate file type
        if not file.content_type or not file.content_type.startswith('image/'):
            raise HTTPException(status_code=400, detail="File must be an image")
        
        # Read file content
        file_content = await file.read()
        
        # Check file size (limit to 5MB)
        if len(file_content) > 5 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="File size must be less than 5MB")
        
        # Insert photo into animal_photos table
        await conn.execute("""
            INSERT INTO animal_photos (animal_id, photo_data, photo_mime_type, filename, file_size)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id
        """, animal_id, file_content, file.content_type, file.filename, len(file_content))
        
        return {"message": "Photo uploaded successfully", "filename": file.filename}
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error uploading photo for animal {animal_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to upload photo")
    finally:
        await conn.close()

@app.get("/api/animal/{animal_id}/photos")
async def get_animal_photos(animal_id: int):
    """Retrieve all photos for an animal"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        photos = await conn.fetch("""
            SELECT id, filename, photo_mime_type, upload_time, file_size, description
            FROM animal_photos 
            WHERE animal_id = $1 
            ORDER BY upload_time DESC
        """, animal_id)
        
        return [
            {
                "id": photo["id"],
                "filename": photo["filename"],
                "mime_type": photo["photo_mime_type"],
                "upload_time": photo["upload_time"].isoformat(),
                "file_size": photo["file_size"],
                "description": photo["description"]
            }
            for photo in photos
        ]
        
    except Exception as e:
        logging.error(f"Error retrieving photos for animal {animal_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve photos")
    finally:
        await conn.close()

@app.get("/api/animal/{animal_id}/photo/{photo_id}")
async def get_animal_photo(animal_id: int, photo_id: int):
    """Retrieve a specific photo for an animal"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        record = await conn.fetchrow("""
            SELECT photo_data, photo_mime_type, filename
            FROM animal_photos 
            WHERE id = $1 AND animal_id = $2
        """, photo_id, animal_id)
        
        if not record:
            raise HTTPException(status_code=404, detail="Photo not found")
        
        from fastapi.responses import Response
        return Response(
            content=record['photo_data'],
            media_type=record['photo_mime_type'],
            headers={"Content-Disposition": f"inline; filename={record['filename']}"}
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error retrieving photo {photo_id} for animal {animal_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve photo")
    finally:
        await conn.close()

# Keep old endpoint for backward compatibility
@app.get("/api/animal/{animal_id}/photo")
async def get_animal_photo_legacy(animal_id: int):
    """Retrieve an animal's primary photo (legacy endpoint)"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # First try new table, fallback to old table
        record = await conn.fetchrow("""
            SELECT ap.photo_data, ap.photo_mime_type, ap.filename
            FROM animal_photos ap
            WHERE ap.animal_id = $1 
            ORDER BY ap.upload_time ASC
            LIMIT 1
        """, animal_id)
        
        if not record:
            # Fallback to old single photo in livestock_records
            record = await conn.fetchrow("""
                SELECT photo_data, photo_mime_type, photo_path
                FROM livestock_records 
                WHERE id = $1 AND photo_data IS NOT NULL
            """, animal_id)
        
        if not record:
            raise HTTPException(status_code=404, detail="Photo not found")
        
        from fastapi.responses import Response
        return Response(
            content=record['photo_data'],
            media_type=record['photo_mime_type'] or 'image/jpeg',
            headers={"Content-Disposition": f"inline; filename={record.get('filename', record.get('photo_path', 'photo.jpg'))}"}
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error retrieving photo for animal {animal_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve photo")
    finally:
        await conn.close()

@app.delete("/api/animal/{animal_id}/photo/{photo_id}")
async def delete_animal_photo(animal_id: int, photo_id: int):
    """Delete a specific photo for an animal"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        result = await conn.execute("""
            DELETE FROM animal_photos 
            WHERE id = $1 AND animal_id = $2
        """, photo_id, animal_id)
        
        if "DELETE 0" in result:
            raise HTTPException(status_code=404, detail="Photo not found")
            
        return {"message": "Photo deleted successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error deleting photo {photo_id} for animal {animal_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete photo")
    finally:
        await conn.close()

# Keep old endpoint for backward compatibility
@app.delete("/api/animal/{animal_id}/photo")
async def delete_animal_photo_legacy(animal_id: int):
    """Delete all photos for an animal (legacy endpoint)"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Delete from new table
        await conn.execute("""
            DELETE FROM animal_photos WHERE animal_id = $1
        """, animal_id)
        
        # Clear from old table
        result = await conn.execute("""
            UPDATE livestock_records 
            SET photo_data = NULL, photo_mime_type = NULL, photo_path = NULL
            WHERE id = $1
        """, animal_id)
        
        if "UPDATE 0" in result:
            raise HTTPException(status_code=404, detail="Animal not found")
            
        return {"message": "All photos deleted successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error deleting photos for animal {animal_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete photos")
    finally:
        await conn.close()

@app.post("/api/asset")
async def add_asset(asset: AssetCreate):
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        async with conn.transaction():
            # Convert date strings to date objects
            purchase_date = datetime.strptime(asset.purchase_date, '%Y-%m-%d').date() if asset.purchase_date else None
            registration_due = datetime.strptime(asset.registration_due, '%Y-%m-%d').date() if asset.registration_due else None
            insurance_due = datetime.strptime(asset.insurance_due, '%Y-%m-%d').date() if asset.insurance_due else None
            warranty_expiry_date = datetime.strptime(asset.warranty_expiry_date, '%Y-%m-%d').date() if asset.warranty_expiry_date else None
            
            # Convert empty strings to None for unique constraint fields
            serial_number = asset.serial_number.strip() if asset.serial_number and asset.serial_number.strip() else None
            registration_no = asset.registration_no.strip() if asset.registration_no and asset.registration_no.strip() else None
            
            # Insert asset with all fields
            result = await conn.fetchrow("""
                INSERT INTO asset_inventory 
                (name, category, make, model, year, body_feature, badge, serial_number, purchase_date, status,
                 parent_asset_id, location, quantity, registration_no, registration_due,
                 permit_info, insurance_info, insurance_due, warranty_provider,
                 warranty_expiry_date, purchase_price, purchase_location,
                 manual_or_doc_path, notes, created_at)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11,
                        $12, $13, $14, $15, $16, $17, $18, $19, $20, $21, $22, $23, $24, NOW())
                RETURNING id
            """, asset.name, asset.category, asset.make, asset.model, asset.year, asset.body_feature, 
                asset.badge, serial_number, purchase_date, asset.status, asset.parent_asset_id, asset.location,
                asset.quantity, registration_no, registration_due, asset.permit_info,
                asset.insurance_info, insurance_due, asset.warranty_provider,
                warranty_expiry_date, asset.purchase_price, asset.purchase_location,
                asset.manual_or_doc_path, asset.notes)
            
            asset_id = result["id"]
            
            # Add usage log entry if usage data provided
            if asset.usage_type and asset.usage_value is not None:
                await conn.execute("""
                    INSERT INTO asset_usage_log 
                    (asset_id, timestamp, usage_type, usage_value, notes)
                    VALUES ($1, NOW(), $2, $3, $4)
                """, asset_id, asset.usage_type, asset.usage_value, asset.usage_notes)
                
        return {"message": "Asset added successfully", "id": asset_id}
    finally:
        await conn.close()

@app.put("/api/asset/{asset_id}")
async def update_asset(asset_id: int, asset: AssetCreate):
    logging.info(f"Updating asset {asset_id} with data: {asset}")
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        async with conn.transaction():
            # Convert date strings to date objects
            purchase_date = datetime.strptime(asset.purchase_date, '%Y-%m-%d').date() if asset.purchase_date else None
            registration_due = datetime.strptime(asset.registration_due, '%Y-%m-%d').date() if asset.registration_due else None
            insurance_due = datetime.strptime(asset.insurance_due, '%Y-%m-%d').date() if asset.insurance_due else None
            warranty_expiry_date = datetime.strptime(asset.warranty_expiry_date, '%Y-%m-%d').date() if asset.warranty_expiry_date else None
            
            # Convert empty strings to None for unique constraint fields
            serial_number = asset.serial_number.strip() if asset.serial_number and asset.serial_number.strip() else None
            registration_no = asset.registration_no.strip() if asset.registration_no and asset.registration_no.strip() else None
            
            # Update asset with all fields
            await conn.execute("""
                UPDATE asset_inventory 
                SET name = $1, category = $2, make = $3, model = $4, year = $5, body_feature = $6,
                    badge = $7, serial_number = $8, purchase_date = $9, status = $10, parent_asset_id = $11, location = $12,
                    quantity = $13, registration_no = $14, registration_due = $15,
                    permit_info = $16, insurance_info = $17, insurance_due = $18,
                    warranty_provider = $19, warranty_expiry_date = $20, purchase_price = $21,
                    purchase_location = $22, manual_or_doc_path = $23, notes = $24
                WHERE id = $25
            """, asset.name, asset.category, asset.make, asset.model, asset.year, asset.body_feature,
                asset.badge, serial_number, purchase_date, asset.status, asset.parent_asset_id, asset.location,
                asset.quantity, registration_no, registration_due, asset.permit_info,
                asset.insurance_info, insurance_due, asset.warranty_provider,
                warranty_expiry_date, asset.purchase_price, asset.purchase_location,
                asset.manual_or_doc_path, asset.notes, asset_id)
            
            logging.info(f"Successfully updated asset {asset_id} in database")
            
            # Add usage log entry if usage data provided
            if asset.usage_type and asset.usage_value is not None:
                await conn.execute("""
                    INSERT INTO asset_usage_log 
                    (asset_id, timestamp, usage_type, usage_value, notes)
                    VALUES ($1, NOW(), $2, $3, $4)
                """, asset_id, asset.usage_type, asset.usage_value, asset.usage_notes)
                logging.info(f"Added usage log entry for asset {asset_id}")
                
        return {"message": "Asset updated successfully"}
    except Exception as e:
        logging.error(f"Error updating asset {asset_id}: {str(e)}")
        raise
    finally:
        await conn.close()

@app.post("/api/maintenance-schedule")
async def create_maintenance_schedule(schedule: MaintenanceScheduleCreate):
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Convert date strings to date objects for asyncpg
        due_date_obj = None
        completed_date_obj = None
        
        if schedule.due_date:
            due_date_obj = datetime.strptime(schedule.due_date, '%Y-%m-%d').date()
        
        if schedule.completed_date:
            completed_date_obj = datetime.strptime(schedule.completed_date, '%Y-%m-%d').date()
        
        # Convert empty strings to None for database constraints
        maintenance_trigger_type = schedule.maintenance_trigger_type.strip() if schedule.maintenance_trigger_type and schedule.maintenance_trigger_type.strip() else None
        interval_type = schedule.interval_type.strip() if schedule.interval_type and schedule.interval_type.strip() else None
        supplier = schedule.supplier.strip() if schedule.supplier and schedule.supplier.strip() else None
        invoice_number = schedule.invoice_number.strip() if schedule.invoice_number and schedule.invoice_number.strip() else None
        notes = schedule.notes.strip() if schedule.notes and schedule.notes.strip() else None
        
        # Insert maintenance schedule
        query = """
            INSERT INTO maintenance_schedules (
                asset_id, task_description, due_date, completed_date, status, 
                is_unscheduled, maintenance_trigger_type, maintenance_trigger_value,
                last_maintenance_usage, meter_reading, interval_type, interval_value,
                cost, supplier, invoice_number, notes
            ) VALUES (
                $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16
            ) RETURNING id
        """
        
        result = await conn.fetchrow(
            query,
            schedule.asset_id,
            schedule.task_description,
            due_date_obj,
            completed_date_obj,
            schedule.status,
            schedule.is_unscheduled,
            maintenance_trigger_type,
            schedule.maintenance_trigger_value,
            schedule.last_maintenance_usage,
            schedule.meter_reading,
            interval_type,
            schedule.interval_value,
            schedule.cost,
            supplier,
            invoice_number,
            notes
        )
        
        return {"message": "Maintenance schedule created successfully", "id": result['id']}
    finally:
        await conn.close()

@app.get("/api/maintenance-schedule/{schedule_id}")
async def get_maintenance_schedule(schedule_id: int):
    """Get a single maintenance schedule for editing"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        record = await conn.fetchrow("SELECT * FROM maintenance_schedules WHERE id = $1", schedule_id)
        if not record:
            raise HTTPException(status_code=404, detail="Maintenance schedule not found")
        return dict(record)
    finally:
        await conn.close()

@app.put("/api/maintenance-schedule/{schedule_id}")
async def update_maintenance_schedule(schedule_id: int, schedule: MaintenanceScheduleCreate):
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Convert date strings to date objects for asyncpg
        # due_date is now mandatory
        due_date_obj = datetime.strptime(schedule.due_date, '%Y-%m-%d').date()
        completed_date_obj = None
        
        if schedule.completed_date:
            completed_date_obj = datetime.strptime(schedule.completed_date, '%Y-%m-%d').date()
        
        # Convert empty strings to None for database constraints
        maintenance_trigger_type = schedule.maintenance_trigger_type.strip() if schedule.maintenance_trigger_type and schedule.maintenance_trigger_type.strip() else None
        # interval_type is now mandatory
        interval_type = schedule.interval_type.strip() if schedule.interval_type else None
        supplier = schedule.supplier.strip() if schedule.supplier and schedule.supplier.strip() else None
        invoice_number = schedule.invoice_number.strip() if schedule.invoice_number and schedule.invoice_number.strip() else None
        notes = schedule.notes.strip() if schedule.notes and schedule.notes.strip() else None
        
        # Update maintenance schedule
        await conn.execute("""
            UPDATE maintenance_schedules 
            SET asset_id = $1, task_description = $2, due_date = $3, completed_date = $4, status = $5, 
                is_unscheduled = $6, maintenance_trigger_type = $7, maintenance_trigger_value = $8,
                last_maintenance_usage = $9, meter_reading = $10, interval_type = $11, interval_value = $12,
                cost = $13, supplier = $14, invoice_number = $15, notes = $16
            WHERE id = $17
        """, schedule.asset_id, schedule.task_description, due_date_obj, completed_date_obj, schedule.status,
            schedule.is_unscheduled, maintenance_trigger_type, schedule.maintenance_trigger_value,
            schedule.last_maintenance_usage, schedule.meter_reading, interval_type, schedule.interval_value,
            schedule.cost, supplier, invoice_number, notes, schedule_id)
        
        return {"message": "Maintenance schedule updated successfully"}
    finally:
        await conn.close()

@app.delete("/api/maintenance-schedule/{schedule_id}")
async def delete_maintenance_schedule(schedule_id: int):
    """Delete a maintenance schedule"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        await conn.execute("DELETE FROM maintenance_schedules WHERE id = $1", schedule_id)
        return {"message": "Maintenance schedule deleted successfully"}
    finally:
        await conn.close()

@app.delete("/api/asset/{asset_id}")
async def delete_asset(asset_id: int):
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        await conn.execute("DELETE FROM asset_inventory WHERE id = $1", asset_id)
        return {"message": "Asset deleted successfully"}
    finally:
        await conn.close()

# --- Asset Photo Endpoints ---

@app.post("/api/asset/{asset_id}/photo")
async def upload_asset_photo(asset_id: int, file: UploadFile = File(...)):
    """Upload and store a photo for an asset (identical to animal system)"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Check if asset exists
        asset = await conn.fetchrow("SELECT id FROM asset_inventory WHERE id = $1", asset_id)
        if not asset:
            raise HTTPException(status_code=404, detail="Asset not found")
        
        # Validate file type
        if not file.content_type or not file.content_type.startswith('image/'):
            raise HTTPException(status_code=400, detail="File must be an image")
        
        # Read file content
        file_content = await file.read()
        
        # Check file size (limit to 5MB)
        if len(file_content) > 5 * 1024 * 1024:
            raise HTTPException(status_code=400, detail="File size must be less than 5MB")
        
        # Insert photo into asset_photos table
        await conn.execute("""
            INSERT INTO asset_photos (asset_id, photo_data, photo_mime_type, filename, file_size)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING id
        """, asset_id, file_content, file.content_type, file.filename, len(file_content))
        
        return {"message": "Photo uploaded successfully", "filename": file.filename}
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error uploading photo for asset {asset_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to upload photo")
    finally:
        await conn.close()

@app.get("/api/asset/{asset_id}/photos")
async def get_asset_photos(asset_id: int):
    """Retrieve all photos for an asset (identical to animal system)"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        photos = await conn.fetch("""
            SELECT id, filename, photo_mime_type, upload_time, file_size, description
            FROM asset_photos 
            WHERE asset_id = $1 
            ORDER BY upload_time DESC
        """, asset_id)
        
        return [
            {
                "id": photo["id"],
                "filename": photo["filename"],
                "mime_type": photo["photo_mime_type"],
                "upload_time": photo["upload_time"].isoformat(),
                "file_size": photo["file_size"],
                "description": photo["description"]
            }
            for photo in photos
        ]
        
    except Exception as e:
        logging.error(f"Error retrieving photos for asset {asset_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve photos")
    finally:
        await conn.close()

@app.get("/api/asset/{asset_id}/photo/{photo_id}")
async def get_asset_photo(asset_id: int, photo_id: int):
    """Retrieve a specific photo for an asset (identical to animal system)"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        record = await conn.fetchrow("""
            SELECT photo_data, photo_mime_type, filename
            FROM asset_photos 
            WHERE id = $1 AND asset_id = $2
        """, photo_id, asset_id)
        
        if not record:
            raise HTTPException(status_code=404, detail="Photo not found")
        
        from fastapi.responses import Response
        return Response(
            content=record['photo_data'],
            media_type=record['photo_mime_type'],
            headers={"Content-Disposition": f"inline; filename={record['filename']}"}
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error retrieving photo {photo_id} for asset {asset_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve photo")
    finally:
        await conn.close()

@app.delete("/api/asset/{asset_id}/photo/{photo_id}")
async def delete_asset_photo(asset_id: int, photo_id: int):
    """Delete a specific photo for an asset (identical to animal system)"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Check if photo exists and belongs to asset
        photo = await conn.fetchrow(
            "SELECT id FROM asset_photos WHERE id = $1 AND asset_id = $2", 
            photo_id, asset_id
        )
        if not photo:
            raise HTTPException(status_code=404, detail="Photo not found")
        
        # Delete photo
        await conn.execute(
            "DELETE FROM asset_photos WHERE id = $1 AND asset_id = $2", 
            photo_id, asset_id
        )
        
        return {"message": "Photo deleted successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error deleting photo {photo_id} for asset {asset_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete photo")
    finally:
        await conn.close()

# Keep old endpoint for backward compatibility
@app.get("/api/asset/{asset_id}/photo")
async def get_asset_photo_legacy(asset_id: int):
    """Retrieve an asset's primary photo (legacy endpoint - identical to animal system)"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        record = await conn.fetchrow("""
            SELECT ap.id, ap.photo_data, ap.photo_mime_type, ap.filename
            FROM asset_photos ap
            WHERE ap.asset_id = $1
            ORDER BY ap.upload_time ASC
            LIMIT 1
        """, asset_id)
        
        if not record:
            raise HTTPException(status_code=404, detail="No photo found for this asset")
        
        from fastapi.responses import Response
        return Response(
            content=record['photo_data'],
            media_type=record['photo_mime_type'],
            headers={"Content-Disposition": f"inline; filename={record['filename']}"}
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error retrieving legacy photo for asset {asset_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to retrieve photo")
    finally:
        await conn.close()

@app.delete("/api/asset/{asset_id}/photo")
async def delete_all_asset_photos(asset_id: int):
    """Delete all photos for an asset (legacy endpoint - identical to animal system)"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        # Check if asset exists
        asset = await conn.fetchrow("SELECT id FROM asset_inventory WHERE id = $1", asset_id)
        if not asset:
            raise HTTPException(status_code=404, detail="Asset not found")
        
        # Delete all photos
        await conn.execute("DELETE FROM asset_photos WHERE asset_id = $1", asset_id)
        
        return {"message": "All photos deleted successfully"}
        
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error deleting all photos for asset {asset_id}: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete photos")
    finally:
        await conn.close()

# --- Chemical Inventory Endpoints ---

class Chemical(BaseModel):
    name: str
    chemical_type: str = "other"
    purpose: Optional[str] = None
    supplier: Optional[str] = None
    purchase_date: Optional[str] = None
    expiry_date: Optional[str] = None
    location: Optional[str] = None
    ppe_requirements: Optional[str] = None
    msds_link: Optional[str] = None
    quantity: int = 1
    unit: Optional[str] = None
    notes: Optional[str] = None

async def create_chemical_table():
    """Create chemical_inventory table if it doesn't exist"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS chemical_inventory (
                id SERIAL PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                chemical_type VARCHAR(50) DEFAULT 'other',
                purpose VARCHAR(500),
                supplier VARCHAR(255),
                purchase_date DATE,
                expiry_date DATE,
                location VARCHAR(255),
                ppe_requirements VARCHAR(500),
                msds_link VARCHAR(500),
                quantity INTEGER DEFAULT 1,
                unit VARCHAR(50),
                notes TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        logging.info("Chemical inventory table created/verified successfully")
    except Exception as e:
        logging.error(f"Error creating chemical table: {e}")
    finally:
        await conn.close()

@app.get("/api/chemicals")
async def get_chemicals(chemical_type: Optional[str] = None):
    """Get all chemicals, optionally filtered by type"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        if chemical_type:
            records = await conn.fetch("""
                SELECT id, name, chemical_type, purpose, supplier, purchase_date,
                       expiry_date, location, ppe_requirements, msds_link,
                       quantity, unit, notes, created_at, updated_at
                FROM chemical_inventory
                WHERE chemical_type = $1
                ORDER BY name
            """, chemical_type)
        else:
            records = await conn.fetch("""
                SELECT id, name, chemical_type, purpose, supplier, purchase_date,
                       expiry_date, location, ppe_requirements, msds_link,
                       quantity, unit, notes, created_at, updated_at
                FROM chemical_inventory
                ORDER BY name
            """)
        chemicals = [dict(record) for record in records]
        for chem in chemicals:
            for key in ['purchase_date', 'expiry_date']:
                if chem[key]:
                    chem[key] = chem[key].isoformat()
        return chemicals
    except Exception as e:
        logging.error(f"Error fetching chemicals: {e}")
        raise HTTPException(status_code=500, detail=f"Error fetching chemicals: {str(e)}")
    finally:
        await conn.close()

@app.get("/api/chemical/{chemical_id}")
async def get_chemical(chemical_id: int):
    """Get a single chemical by ID"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        record = await conn.fetchrow("""
            SELECT id, name, chemical_type, purpose, supplier, purchase_date,
                   expiry_date, location, ppe_requirements, msds_link,
                   quantity, unit, notes, created_at, updated_at
            FROM chemical_inventory
            WHERE id = $1
        """, chemical_id)
        if not record:
            raise HTTPException(status_code=404, detail="Chemical not found")
        chem = dict(record)
        for key in ['purchase_date', 'expiry_date']:
            if chem[key]:
                chem[key] = chem[key].isoformat()
        return chem
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Error fetching chemical {chemical_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Error fetching chemical: {str(e)}")
    finally:
        await conn.close()

@app.post("/api/chemicals")
async def create_chemical(chemical: Chemical):
    """Create a new chemical entry"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        purchase_date = None
        if chemical.purchase_date:
            purchase_date = datetime.strptime(chemical.purchase_date, '%Y-%m-%d').date()

        expiry_date = None
        if chemical.expiry_date:
            expiry_date = datetime.strptime(chemical.expiry_date, '%Y-%m-%d').date()

        record = await conn.fetchrow("""
            INSERT INTO chemical_inventory (
                name, chemical_type, purpose, supplier, purchase_date,
                expiry_date, location, ppe_requirements, msds_link,
                quantity, unit, notes
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
            RETURNING id
        """,
            chemical.name, chemical.chemical_type, chemical.purpose,
            chemical.supplier, purchase_date, expiry_date,
            chemical.location, chemical.ppe_requirements, chemical.msds_link,
            chemical.quantity, chemical.unit, chemical.notes
        )
        return {"id": record['id'], "message": "Chemical created successfully"}
    except Exception as e:
        logging.error(f"Error creating chemical: {e}")
        raise HTTPException(status_code=500, detail=f"Error creating chemical: {str(e)}")
    finally:
        await conn.close()

@app.put("/api/chemical/{chemical_id}")
async def update_chemical(chemical_id: int, chemical: Chemical):
    """Update an existing chemical entry"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        purchase_date = None
        if chemical.purchase_date:
            purchase_date = datetime.strptime(chemical.purchase_date, '%Y-%m-%d').date()

        expiry_date = None
        if chemical.expiry_date:
            expiry_date = datetime.strptime(chemical.expiry_date, '%Y-%m-%d').date()

        result = await conn.execute("""
            UPDATE chemical_inventory SET
                name = $1, chemical_type = $2, purpose = $3, supplier = $4,
                purchase_date = $5, expiry_date = $6, location = $7,
                ppe_requirements = $8, msds_link = $9, quantity = $10,
                unit = $11, notes = $12, updated_at = CURRENT_TIMESTAMP
            WHERE id = $13
        """,
            chemical.name, chemical.chemical_type, chemical.purpose,
            chemical.supplier, purchase_date, expiry_date,
            chemical.location, chemical.ppe_requirements, chemical.msds_link,
            chemical.quantity, chemical.unit, chemical.notes, chemical_id
        )
        if result == "UPDATE 0":
            raise HTTPException(status_code=404, detail="Chemical not found")
        return {"message": "Chemical updated successfully"}
    except Exception as e:
        logging.error(f"Error updating chemical: {e}")
        raise HTTPException(status_code=500, detail=f"Error updating chemical: {str(e)}")
    finally:
        await conn.close()

@app.delete("/api/chemical/{chemical_id}")
async def delete_chemical(chemical_id: int):
    """Delete a chemical entry"""
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        result = await conn.execute("DELETE FROM chemical_inventory WHERE id = $1", chemical_id)
        if result == "DELETE 0":
            raise HTTPException(status_code=404, detail="Chemical not found")
        return {"message": "Chemical deleted successfully"}
    except Exception as e:
        logging.error(f"Error deleting chemical: {e}")
        raise HTTPException(status_code=500, detail=f"Error deleting chemical: {str(e)}")
    finally:
        await conn.close()

# --- Calendar Endpoints ---

class CalendarEvent(BaseModel):
    title: str
    date: str
    entry_type: str  # "informational" or "action"
    category: str  # "livestock" or "asset"
    description: str
    related_id: Optional[int] = None
    related_name: Optional[str] = None

@app.get("/api/calendar")
async def get_calendar_events(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    filter_type: Optional[str] = "month",  # year, quarter, month, fortnight, week, day
    entry_type: Optional[str] = None,  # informational, action, or None for all
    category: Optional[str] = None  # livestock, asset, or None for all
):
    """Get calendar events from both livestock and asset registers"""
    print(f"Calendar API called with: start_date={start_date}, end_date={end_date}, filter_type={filter_type}")
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        events = []
        
        # Calculate date range based on filter type
        today = datetime.now().date()
        
        if not start_date or not end_date:
            if filter_type == "day":
                start_date = today.isoformat()
                end_date = today.isoformat()
            elif filter_type == "week":
                start_date = (today - timedelta(days=today.weekday())).isoformat()
                end_date = (today + timedelta(days=6-today.weekday())).isoformat()
            elif filter_type == "fortnight":
                week_num = today.isocalendar()[1]
                if week_num % 2 == 0:
                    start_date = (today - timedelta(days=today.weekday() + 7)).isoformat()
                    end_date = (today + timedelta(days=6-today.weekday())).isoformat()
                else:
                    start_date = (today - timedelta(days=today.weekday())).isoformat()
                    end_date = (today + timedelta(days=13-today.weekday())).isoformat()
            elif filter_type == "month":
                start_date = today.replace(day=1).isoformat()
                next_month = today.replace(day=28) + timedelta(days=4)
                end_date = next_month.replace(day=1) - timedelta(days=1)
                end_date = end_date.isoformat()
            elif filter_type == "quarter":
                quarter = (today.month - 1) // 3 + 1
                start_month = (quarter - 1) * 3 + 1
                start_date = today.replace(month=start_month, day=1).isoformat()
                if quarter == 4:
                    end_date = today.replace(year=today.year + 1, month=1, day=1) - timedelta(days=1)
                else:
                    end_date = today.replace(month=start_month + 3, day=1) - timedelta(days=1)
                end_date = end_date.isoformat()
            elif filter_type == "year":
                start_date = today.replace(month=1, day=1).isoformat()
                end_date = today.replace(month=12, day=31).isoformat()
        
        # Livestock events
        livestock_query = """
            SELECT 
                id, name, birth_date, dod, health_status, gender,
                'livestock' as category,
                CASE 
                    WHEN dod IS NOT NULL THEN 'informational'
                    WHEN birth_date IS NOT NULL THEN 'informational'
                    ELSE 'informational'
                END as entry_type
            FROM livestock_records 
            WHERE (birth_date BETWEEN $1 AND $2 
                   OR dod BETWEEN $1 AND $2)
        """
        
        start_date_obj = datetime.strptime(start_date, '%Y-%m-%d').date()
        end_date_obj = datetime.strptime(end_date, '%Y-%m-%d').date()
        print(f"Parsed dates: start_date_obj={start_date_obj}, end_date_obj={end_date_obj}")
        
        livestock_records = await conn.fetch(livestock_query, start_date_obj, end_date_obj)
        
        for record in livestock_records:
            # Birth date event
            if record['birth_date']:
                # Validate date is reasonable (between 1900 and current year + 1)
                current_year = datetime.now().year
                if record['birth_date'].year >= 1900 and record['birth_date'].year <= current_year + 1:
                    birth_date_str = record['birth_date'].isoformat()
                    print(f"Processing livestock birth: {record['name']}, birth_date={record['birth_date']}, birth_date_str={birth_date_str}")
                    if start_date <= birth_date_str <= end_date:
                        print(f"Adding birth event for {record['name']} on {birth_date_str}")
                        events.append({
                            "title": f"Birth: {record['name']}",
                            "date": birth_date_str,
                            "entry_type": "informational",
                            "category": "livestock",
                            "description": f"{record['gender']} - {record.get('health_status', 'Unknown status')}",
                            "related_id": record['id'],
                            "related_name": record['name']
                        })
                    else:
                        print(f"Skipping birth event for {record['name']} - date {birth_date_str} not in range {start_date} to {end_date}")
                else:
                    print(f"Skipping invalid birth date for {record['name']}: {record['birth_date']} (year out of range)")
            
            # Death date event
            if record['dod']:
                # Validate date is reasonable (between 1900 and current year + 1)
                current_year = datetime.now().year
                if record['dod'].year >= 1900 and record['dod'].year <= current_year + 1:
                    dod_date_str = record['dod'].isoformat()
                    print(f"Processing livestock death: {record['name']}, dod={record['dod']}, dod_date_str={dod_date_str}")
                    if start_date <= dod_date_str <= end_date:
                        print(f"Adding death event for {record['name']} on {dod_date_str}")
                        events.append({
                            "title": f"Deceased: {record['name']}",
                            "date": dod_date_str,
                            "entry_type": "informational",
                            "category": "livestock",
                            "description": f"{record['gender']} - {record.get('health_status', 'Unknown status')}",
                            "related_id": record['id'],
                            "related_name": record['name']
                        })
                    else:
                        print(f"Skipping death event for {record['name']} - date {dod_date_str} not in range {start_date} to {end_date}")
                else:
                    print(f"Skipping invalid death date for {record['name']}: {record['dod']} (year out of range)")
        
        # Asset events
        asset_query = """
            SELECT 
                id, name, purchase_date, registration_due, insurance_due, 
                warranty_expiry_date, status, category,
                'asset' as category,
                CASE 
                    WHEN registration_due IS NOT NULL THEN 'action'
                    WHEN insurance_due IS NOT NULL THEN 'action'
                    WHEN warranty_expiry_date IS NOT NULL THEN 'action'
                    ELSE 'informational'
                END as entry_type
            FROM asset_inventory 
            WHERE (purchase_date BETWEEN $1 AND $2 
                   OR registration_due BETWEEN $1 AND $2
                   OR insurance_due BETWEEN $1 AND $2
                   OR warranty_expiry_date BETWEEN $1 AND $2)
        """
        
        asset_records = await conn.fetch(asset_query, datetime.strptime(start_date, '%Y-%m-%d').date(), datetime.strptime(end_date, '%Y-%m-%d').date())
        
        for record in asset_records:
            # Purchase date event
            if record['purchase_date']:
                purchase_date_str = record['purchase_date'].isoformat()
                if start_date <= purchase_date_str <= end_date:
                    events.append({
                        "title": f"Purchased: {record['name']}",
                        "date": purchase_date_str,
                        "entry_type": "informational",
                        "category": "asset",
                        "description": f"{record.get('category', 'Unknown category')} - {record.get('status', 'Unknown status')}",
                        "related_id": record['id'],
                        "related_name": record['name']
                    })
            
            # Registration due event
            if record['registration_due']:
                # Validate date is reasonable (between 1900 and 2100)
                if record['registration_due'].year >= 1900 and record['registration_due'].year <= 2100:
                    reg_date_str = record['registration_due'].isoformat()
                    print(f"Processing asset registration: {record['name']}, registration_due={record['registration_due']}, reg_date_str={reg_date_str}")
                    if start_date <= reg_date_str <= end_date:
                        print(f"Adding registration event for {record['name']} on {reg_date_str}")
                        events.append({
                            "title": f"Registration Due: {record['name']}",
                            "date": reg_date_str,
                            "entry_type": "action",
                            "category": "asset",
                            "description": f"Registration renewal required for {record.get('category', 'asset')}",
                            "related_id": record['id'],
                            "related_name": record['name']
                        })
                    else:
                        print(f"Skipping registration event for {record['name']} - date {reg_date_str} not in range {start_date} to {end_date}")
                else:
                    print(f"Skipping invalid registration date for {record['name']}: {record['registration_due']} (year out of range)")
            
            # Insurance due event
            if record['insurance_due']:
                # Validate date is reasonable (between 1900 and 2100)
                if record['insurance_due'].year >= 1900 and record['insurance_due'].year <= 2100:
                    insurance_date_str = record['insurance_due'].isoformat()
                    if start_date <= insurance_date_str <= end_date:
                        events.append({
                            "title": f"Insurance Due: {record['name']}",
                            "date": insurance_date_str,
                            "entry_type": "action",
                            "category": "asset",
                            "description": f"Insurance renewal required for {record.get('category', 'asset')}",
                            "related_id": record['id'],
                            "related_name": record['name']
                        })
                else:
                    print(f"Skipping invalid insurance date for {record['name']}: {record['insurance_due']} (year out of range)")
            
            # Warranty expiry event
            if record['warranty_expiry_date']:
                # Validate date is reasonable (between 1900 and 2100)
                if record['warranty_expiry_date'].year >= 1900 and record['warranty_expiry_date'].year <= 2100:
                    warranty_date_str = record['warranty_expiry_date'].isoformat()
                    if start_date <= warranty_date_str <= end_date:
                        events.append({
                            "title": f"Warranty Expiry: {record['name']}",
                            "date": warranty_date_str,
                            "entry_type": "action",
                            "category": "asset",
                            "description": f"Warranty expiring for {record.get('category', 'asset')}",
                            "related_id": record['id'],
                            "related_name": record['name']
                        })
                else:
                    print(f"Skipping invalid warranty date for {record['name']}: {record['warranty_expiry_date']} (year out of range)")
        
        # Maintenance events
        maintenance_query = """
            SELECT 
                ms.id, ms.asset_id, ms.task_description, ms.due_date, 
                ms.completed_date, ms.status, ai.name as asset_name,
                'asset' as category,
                CASE 
                    WHEN ms.status = 'pending' THEN 'action'
                    WHEN ms.status = 'overdue' THEN 'action'
                    ELSE 'informational'
                END as entry_type
            FROM maintenance_schedules ms
            JOIN asset_inventory ai ON ms.asset_id = ai.id
            WHERE (ms.due_date BETWEEN $1 AND $2 
                   OR ms.completed_date BETWEEN $1 AND $2)
        """
        
        maintenance_records = await conn.fetch(maintenance_query, datetime.strptime(start_date, '%Y-%m-%d').date(), datetime.strptime(end_date, '%Y-%m-%d').date())
        
        for record in maintenance_records:
            # Due date event - only show if maintenance is not completed
            if record['due_date'] and start_date <= record['due_date'].isoformat() <= end_date and record['status'] != 'completed':
                events.append({
                    "title": f"Maintenance Due: {record['asset_name']}",
                    "date": record['due_date'].isoformat(),
                    "entry_type": "action",
                    "category": "asset",
                    "description": record['task_description'],
                    "related_id": record['asset_id'],
                    "related_name": record['asset_name'],
                    "maintenance_id": record['id'],
                    "status": record['status']
                })
            
            # Completed date event
            if record['completed_date'] and start_date <= record['completed_date'].isoformat() <= end_date:
                events.append({
                    "title": f"Maintenance Completed: {record['asset_name']}",
                    "date": record['completed_date'].isoformat(),
                    "entry_type": "informational",
                    "category": "asset",
                    "description": record['task_description'],
                    "related_id": record['asset_id'],
                    "related_name": record['asset_name'],
                    "maintenance_id": record['id'],
                    "status": record['status']
                    })
        
        # Chemical expiry events
        chemical_query = """
            SELECT 
                id, name, chemical_type, expiry_date, location, quantity, unit
            FROM chemical_inventory 
            WHERE expiry_date BETWEEN $1 AND $2
        """
        
        chemical_records = await conn.fetch(chemical_query, datetime.strptime(start_date, '%Y-%m-%d').date(), datetime.strptime(end_date, '%Y-%m-%d').date())
        
        for record in chemical_records:
            if record['expiry_date']:
                expiry_date_str = record['expiry_date'].isoformat()
                events.append({
                    "title": f"Chemical Expiry: {record['name']}",
                    "date": expiry_date_str,
                    "entry_type": "action",
                    "category": "chemical",
                    "description": f"{record['chemical_type']} - {record['location']} ({record['quantity']} {record['unit'] or 'units'})",
                    "related_id": record['id'],
                    "related_name": record['name']
                })
        
        # Calendar events (user-created events)
        calendar_events_query = """
            SELECT 
                id, entry_date, event_time, duration_hours, title, description, entry_type, 
                category, related_id, related_name
            FROM calendar_entries 
            WHERE entry_date BETWEEN $1 AND $2
        """
        
        calendar_records = await conn.fetch(calendar_events_query, datetime.strptime(start_date, '%Y-%m-%d').date(), datetime.strptime(end_date, '%Y-%m-%d').date())
        
        for record in calendar_records:
            events.append({
                "id": record['id'],
                "title": record['title'],
                "date": record['entry_date'].isoformat(),
                "time": record['event_time'].isoformat() if record['event_time'] else None,
                "duration": float(record['duration_hours']) if record['duration_hours'] else 1.0,
                "entry_type": record['entry_type'],
                "category": record['category'],
                "description": record['description'] or '',
                "related_id": record['related_id'],
                "related_name": record['related_name'] or 'Unknown'
            })
        
        # Apply filters
        if entry_type:
            events = [e for e in events if e['entry_type'] == entry_type]
        
        if category:
            events = [e for e in events if e['category'] == category]
        
        # Sort by date
        events.sort(key=lambda x: x['date'])
        
        return events
    finally:
        await conn.close()
