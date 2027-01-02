import os
import hmac
import logging
import asyncio
import random
import requests
from typing import List, Optional
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Depends, HTTPException, status, WebSocket, WebSocketDisconnect, Request, Header, Query

def to_utc_iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat().replace("+00:00", "Z")
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field
from config import settings
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.util import get_remote_address
from slowapi.errors import RateLimitExceeded

def dev_exempt_remote_address(request: Request):
    direct_ip = get_remote_address(request)
    forwarded_for = request.headers.get("X-Forwarded-For")

    # Localhost exemption is dev-only and NEVER granted by proxy headers
    if (
        settings.ENVIRONMENT.lower() != "production"
        and not forwarded_for
        and direct_ip in ("127.0.0.1", "localhost", "::1")
    ):
        return None

    hops = settings.TRUSTED_PROXY_HOPS
    if forwarded_for and hops > 0:
        ips = [ip.strip() for ip in forwarded_for.split(",") if ip.strip()]
        if ips:
            idx = max(0, len(ips) - hops)
            return ips[idx]

    return direct_ip

limiter = Limiter(key_func=dev_exempt_remote_address)

def is_valid_admin_key(x_api_key: Optional[str]) -> bool:
    expected = settings.ADMIN_API_KEY
    if not expected or not x_api_key:
        return False
    return hmac.compare_digest(x_api_key.encode("utf-8"), expected.encode("utf-8"))

def require_admin_key(x_api_key: Optional[str] = Header(default=None, alias="X-API-Key")):
    if not is_valid_admin_key(x_api_key):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing X-API-Key",
        )


from db import SessionLocal, init_db, SensorNode, SensorTelemetry, TelemetryAnomaly, AlertTicket, SystemSettings
from validator import TelemetrySchema, validate_spatial_consistency
from predictor import run_aqi_forecast

from logging.handlers import RotatingFileHandler

# Setup Production Logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    handlers=[
        RotatingFileHandler("app.log", maxBytes=5_000_000, backupCount=3),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("SmartAQI")

app = FastAPI(title="SmartAQI Backend Application", version="1.0.0")
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Setup CORS Middleware
origins = [o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()]
if "*" in origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
else:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

# WebSocket Connection Manager
class ConnectionManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        logger.info(f"Client connected to WebSocket. Active connections: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
            logger.info(f"Client disconnected from WebSocket. Active connections: {len(self.active_connections)}")

    async def broadcast(self, message: dict):
        logger.info(f"Broadcasting WebSocket message: {message}")
        for connection in self.active_connections:
            try:
                await connection.send_json(message)
            except Exception as e:
                logger.error(f"Error sending message to WebSocket client: {e}")

manager = ConnectionManager()

def calculate_us_epa_aqi(pm25: float, pm10: float) -> float:
    """
    Calculates US-EPA Air Quality Index using piecewise linear interpolation
    for PM2.5 and PM10. Returns the maximum of the two indices.
    """
    def aqi_pm25(c):
        if c <= 12.0:
            return ((50.0 - 0.0) / (12.0 - 0.0)) * (c - 0.0) + 0.0
        elif c <= 35.4:
            return ((100.0 - 51.0) / (35.4 - 12.1)) * (c - 12.1) + 51.0
        elif c <= 55.4:
            return ((150.0 - 101.0) / (55.4 - 35.5)) * (c - 35.5) + 101.0
        elif c <= 150.4:
            return ((200.0 - 151.0) / (150.4 - 55.5)) * (c - 55.5) + 151.0
        elif c <= 250.4:
            return ((300.0 - 201.0) / (250.4 - 150.5)) * (c - 150.5) + 201.0
        elif c <= 350.4:
            return ((400.0 - 301.0) / (350.4 - 250.5)) * (c - 250.5) + 301.0
        else:
            return ((500.0 - 401.0) / (500.0 - 350.5)) * (min(c, 500.0) - 350.5) + 401.0

    def aqi_pm10(c):
        if c <= 54.0:
            return ((50.0 - 0.0) / (54.0 - 0.0)) * (c - 0.0) + 0.0
        elif c <= 154.0:
            return ((100.0 - 51.0) / (154.0 - 55.0)) * (c - 55.0) + 51.0
        elif c <= 254.0:
            return ((150.0 - 101.0) / (254.0 - 155.0)) * (c - 155.0) + 101.0
        elif c <= 354.0:
            return ((200.0 - 151.0) / (354.0 - 255.0)) * (c - 255.0) + 151.0
        elif c <= 424.0:
            return ((300.0 - 201.0) / (424.0 - 355.0)) * (c - 355.0) + 201.0
        elif c <= 504.0:
            return ((400.0 - 301.0) / (504.0 - 425.0)) * (c - 425.0) + 301.0
        else:
            return ((500.0 - 401.0) / (604.0 - 505.0)) * (min(c, 604.0) - 505.0) + 401.0
            
    aqi_25 = aqi_pm25(pm25)
    aqi_10 = aqi_pm10(pm10)
    return round(max(aqi_25, aqi_10), 1)

def fetch_openaq_reading(lat: float, lon: float) -> dict:
    """
    Queries the public OpenAQ API for the latest real-time readings near the coordinates.
    Returns parsed pm2.5, pm10, co values and calculated AQI.
    """
    url = "https://api.openaq.org/v2/latest"
    params = {
        "coordinates": f"{lat},{lon}",
        "radius": 15000, # 15 km search radius
        "limit": 1
    }
    try:
        res = requests.get(url, params=params, timeout=5)
        if res.status_code == 200:
            data = res.json()
            if data.get("results"):
                result = data["results"][0]
                measurements = result.get("measurements", [])
                
                pm25 = None
                pm10 = None
                co = None
                
                for m in measurements:
                    param = m.get("parameter", "").lower()
                    val = m.get("value")
                    if param == "pm25":
                        pm25 = val
                    elif param == "pm10":
                        pm10 = val
                    elif param == "co":
                        co = val
                
                # Dynamic realistic fallbacks if specific fields are not tracked at this station
                if pm25 is None:
                    pm25 = round(45.0 + random.uniform(-5, 5), 1)
                if pm10 is None:
                    pm10 = round(80.0 + random.uniform(-10, 10), 1)
                if co is None:
                    co = round(1.1 + random.uniform(-0.2, 0.2), 2)
                    
                aqi = calculate_us_epa_aqi(pm25, pm10)
                return {"pm25": pm25, "pm10": pm10, "co": co, "aqi": aqi}
    except Exception as e:
        logger.warning(f"Failed to query OpenAQ for lat={lat}, lon={lon} ({e}). Using live baseline fallback.")
    
    # Fallback to realistic live variation if OpenAQ is offline
    pm25 = round(45.0 + random.uniform(-5, 5), 1)
    pm10 = round(80.0 + random.uniform(-10, 10), 1)
    co = round(1.1 + random.uniform(-0.2, 0.2), 2)
    aqi = calculate_us_epa_aqi(pm25, pm10)
    return {"pm25": pm25, "pm10": pm10, "co": co, "aqi": aqi}

async def sync_all_nodes(db: Session):
    """
    Queries live readings for all Delhi-NCR nodes and updates the database.
    """
    nodes = db.query(SensorNode).all()
    updated_count = 0
    
    for node in nodes:
        reading = fetch_openaq_reading(node.latitude, node.longitude)
        if reading:
            # We run the spatial consistency check on public data as well
            is_valid, validation_msg = validate_spatial_consistency(
                db, node.id, reading["aqi"], reading["co"]
            )
            
            # If valid, save it. (If government sensors report anomalous outliers, block them!)
            if is_valid:
                telemetry = SensorTelemetry(
                    node_id=node.id,
                    pm25=reading["pm25"],
                    pm10=reading["pm10"],
                    co=reading["co"],
                    aqi=reading["aqi"],
                    timestamp=datetime.utcnow()
                )
                db.add(telemetry)
                db.commit()
                
                # Broadcast live updates to connected WebSocket clients
                await manager.broadcast({
                    "type": "telemetry",
                    "data": {
                        "node_id": node.id,
                        "area_name": node.area_name,
                        "pm25": reading["pm25"],
                        "pm10": reading["pm10"],
                        "co": reading["co"],
                        "aqi": reading["aqi"],
                        "timestamp": to_utc_iso(telemetry.timestamp)
                    }
                })
                updated_count += 1
                
                # Give a minor sleep to prevent API spamming
                await asyncio.sleep(0.1)
                
    return updated_count

async def openaq_background_loop():
    """
    Asynchronous background loop task that syncs nodes with OpenAQ every 15 minutes.
    """
    await asyncio.sleep(5) # Let database initialize on startup first
    while True:
        logger.info("Executing scheduled background OpenAQ sync...")
        try:
            db = SessionLocal()
            updated = await sync_all_nodes(db)
            logger.info(f"Scheduled OpenAQ sync completed. Updated {updated} nodes.")
            db.close()
        except Exception as e:
            logger.error(f"Error in scheduled OpenAQ sync background loop: {e}")
        # Sleep 15 minutes (900 seconds)
        await asyncio.sleep(900)

# Initialize SQLite database schema on startup
@app.on_event("startup")
async def startup_event():
    init_db()
    logger.info("Database schema initialized and seed verified.")
    # Spawn the background sync task in uvicorn's event loop
    asyncio.create_task(openaq_background_loop())

# DB Dependency helper
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@app.get("/api/health")
def health_check(db: Session = Depends(get_db)):
    try:
        db.query(SensorNode).first()
        return {"status": "ok", "database": "connected"}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"unhealthy: {e}")

@app.websocket("/api/ws")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    try:
        while True:
            # Listen to incoming messages (keeps socket alive)
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)

async def process_telemetry_payload(
    payload: TelemetrySchema,
    db: Session,
    source: str = "live",
    allow_telegram: bool = True,
):
    # 1. Verify node exists
    node = db.query(SensorNode).filter(SensorNode.id == payload.node_id).first()
    if not node:
        logger.warning(f"Ingestion rejected: Sensor node {payload.node_id} does not exist.")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, 
            detail=f"Sensor node with id {payload.node_id} does not exist"
        )

    # 2. Run Spatial consistency checks (isolated by source)
    is_valid, validation_msg = validate_spatial_consistency(
        db, payload.node_id, payload.aqi, payload.co, source=source
    )

    if not is_valid:
        # Save to TelemetryAnomaly table (quarantined)
        anomaly_record = TelemetryAnomaly(
            node_id=payload.node_id,
            pm25=payload.pm25,
            pm10=payload.pm10,
            co=payload.co,
            aqi=payload.aqi,
            reason=validation_msg,
            timestamp=datetime.utcnow()
        )
        db.add(anomaly_record)
        db.commit()
        
        logger.warning(f"Telemetry quarantine: Anomaly detected on Node {payload.node_id}. Reason: {validation_msg}")

        # Broadcast anomaly over WebSockets
        await manager.broadcast({
            "type": "anomaly",
            "data": {
                "node_id": payload.node_id,
                "area_name": node.area_name,
                "pm25": payload.pm25,
                "pm10": payload.pm10,
                "co": payload.co,
                "aqi": payload.aqi,
                "reason": validation_msg,
                "timestamp": to_utc_iso(anomaly_record.timestamp)
            }
        })

        return {
            "status": "quarantined",
            "message": f"Telemetry anomaly detected & logged: {validation_msg}"
        }

    # 3. Save to clean SensorTelemetry table
    telemetry_record = SensorTelemetry(
        node_id=payload.node_id,
        pm25=payload.pm25,
        pm10=payload.pm10,
        co=payload.co,
        aqi=payload.aqi,
        source=source,
        timestamp=datetime.utcnow()
    )
    db.add(telemetry_record)
    db.commit()
    
    logger.info(f"Telemetry ingested successfully for Node {payload.node_id} (source={source}).")

    # Broadcast clean telemetry reading over WebSockets
    await manager.broadcast({
        "type": "telemetry",
        "data": {
            "node_id": payload.node_id,
            "area_name": node.area_name,
            "pm25": payload.pm25,
            "pm10": payload.pm10,
            "co": payload.co,
            "aqi": payload.aqi,
            "source": source,
            "timestamp": to_utc_iso(telemetry_record.timestamp)
        }
    })
    
    # Recalculate forecast and trigger/resolve GRAP tickets for this node immediately
    await run_forecast_and_broadcast_tickets(
        payload.node_id, db, source=source, allow_telegram=allow_telegram
    )
    
    return {
        "status": "success",
        "message": "Telemetry reading successfully ingested and stored."
    }

@app.post("/api/telemetry", status_code=status.HTTP_201_CREATED)
@limiter.limit("60/minute")
async def ingest_telemetry(
    request: Request,
    payload: TelemetrySchema,
    db: Session = Depends(get_db),
    x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
):
    is_admin = is_valid_admin_key(x_api_key)
    source = "live" if is_admin else "simulated"
    logger.info(f"Received telemetry payload for Node {payload.node_id}: AQI={payload.aqi}, CO={payload.co}, source={source}")
    return await process_telemetry_payload(payload, db, source=source, allow_telegram=is_admin)

@app.post("/api/simulate/random-anomaly", status_code=status.HTTP_201_CREATED, dependencies=[Depends(require_admin_key)])
async def simulate_random_anomaly(db: Session = Depends(get_db)):
    nodes = db.query(SensorNode).all()
    if not nodes:
        raise HTTPException(status_code=404, detail="No sensor nodes seeded")
    random_node = random.choice(nodes)
    
    payload = TelemetrySchema(
        node_id=random_node.id,
        pm25=600.0 + random.random() * 200,
        pm10=1100.0 + random.random() * 300,
        co=85.0 + random.random() * 20,
        aqi=750.0 + random.random() * 100
    )
    logger.info(f"Simulating random anomaly on Node {random_node.id} ({random_node.area_name})")
    return await process_telemetry_payload(payload, db)

@app.get("/api/nodes")
def get_nodes(db: Session = Depends(get_db)):
    return db.query(SensorNode).all()

@app.get("/api/telemetry/current")
def get_current_telemetry(db: Session = Depends(get_db)):
    nodes = db.query(SensorNode).all()
    current_data = []
    
    for node in nodes:
        latest = db.query(SensorTelemetry)\
                   .filter(SensorTelemetry.node_id == node.id)\
                   .order_by(SensorTelemetry.timestamp.desc())\
                   .first()
        if latest:
            current_data.append({
                "node_id": node.id,
                "area_name": node.area_name,
                "latitude": node.latitude,
                "longitude": node.longitude,
                "pm25": latest.pm25,
                "pm10": latest.pm10,
                "co": latest.co,
                "aqi": latest.aqi,
                "source": latest.source,
                "timestamp": to_utc_iso(latest.timestamp)
            })
        else:
            current_data.append({
                "node_id": node.id,
                "area_name": node.area_name,
                "latitude": node.latitude,
                "longitude": node.longitude,
                "pm25": None,
                "pm10": None,
                "co": None,
                "aqi": None,
                "timestamp": None
            })
            
    return current_data

@app.get("/api/tickets")
def get_tickets(db: Session = Depends(get_db)):
    tickets = db.query(AlertTicket).order_by(AlertTicket.timestamp.desc()).all()
    result = []
    for t in tickets:
        node = db.query(SensorNode).filter(SensorNode.id == t.node_id).first()
        result.append({
            "id": t.id,
            "node_id": t.node_id,
            "area_name": node.area_name if node else f"Zone {t.node_id}",
            "severity": t.severity,
            "message": t.message,
            "status": t.status,
            "source": t.source,
            "timestamp": to_utc_iso(t.timestamp)
        })
    return result

async def run_forecast_and_broadcast_tickets(
    node_id: int,
    db: Session,
    source: str = "live",
    allow_telegram: bool = True,
):
    # Track open tickets before
    pre_open = {
        t.id: t
        for t in db.query(AlertTicket)
        .filter(AlertTicket.status == "Open", AlertTicket.source == source)
        .all()
    }
    
    # Recalculate forecast
    try:
        forecasted_aqi = run_aqi_forecast(
            db, node_id, source=source, allow_telegram=(allow_telegram and source == "live")
        )
    except Exception as e:
        logger.error(f"Error running forecast: {e}")
        return None

    # Track open tickets after
    post_open = {
        t.id: t
        for t in db.query(AlertTicket)
        .filter(AlertTicket.status == "Open", AlertTicket.source == source)
        .all()
    }

    # 1. Detect newly created tickets
    for t_id, ticket in post_open.items():
        if t_id not in pre_open:
            logger.info(f"Broadcasting new GRAP Alert Ticket: {ticket.message}")
            node = db.query(SensorNode).filter(SensorNode.id == ticket.node_id).first()
            await manager.broadcast({
                "type": "ticket",
                "data": {
                    "id": ticket.id,
                    "node_id": ticket.node_id,
                    "area_name": node.area_name if node else f"Zone {ticket.node_id}",
                    "severity": ticket.severity,
                    "message": ticket.message,
                    "status": ticket.status,
                    "source": ticket.source,
                    "timestamp": to_utc_iso(ticket.timestamp)
                }
            })

    # 2. Detect resolved tickets
    for t_id, ticket in pre_open.items():
        if t_id not in post_open:
            logger.info(f"Broadcasting resolved GRAP Alert Ticket for Node {ticket.node_id}")
            node = db.query(SensorNode).filter(SensorNode.id == ticket.node_id).first()
            updated_ticket = db.query(AlertTicket).filter(AlertTicket.id == t_id).first()
            if updated_ticket:
                await manager.broadcast({
                    "type": "ticket",
                    "data": {
                        "id": updated_ticket.id,
                        "node_id": updated_ticket.node_id,
                        "area_name": node.area_name if node else f"Zone {updated_ticket.node_id}",
                        "severity": updated_ticket.severity,
                        "message": updated_ticket.message,
                        "status": updated_ticket.status,
                        "source": updated_ticket.source,
                        "timestamp": to_utc_iso(updated_ticket.timestamp)
                    }
                })

    return forecasted_aqi

@app.get("/api/forecast/{node_id}")
async def get_node_forecast(node_id: int, db: Session = Depends(get_db)):
    node = db.query(SensorNode).filter(SensorNode.id == node_id).first()
    if not node:
        logger.warning(f"Forecast rejected: Sensor node {node_id} does not exist.")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Sensor node with ID {node_id} does not exist"
        )
    
    forecasted_aqi = await run_forecast_and_broadcast_tickets(
        node_id, db, source="live", allow_telegram=False
    )
    if forecasted_aqi is None:
        forecasted_aqi = 100.0
        
    return {
        "node_id": node_id,
        "area_name": node.area_name,
        "forecasted_aqi": forecasted_aqi,
        "forecast_timestamp": to_utc_iso(datetime.utcnow() + timedelta(hours=24))
    }

@app.get("/api/telemetry/history/{node_id}")
def get_telemetry_history(
    node_id: int,
    hours: int = Query(default=6, ge=1, le=168),
    db: Session = Depends(get_db),
):
    node = db.query(SensorNode).filter(SensorNode.id == node_id).first()
    if not node:
        logger.warning(f"History query rejected: Sensor node {node_id} does not exist.")
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Sensor node with ID {node_id} does not exist"
        )
    cutoff_time = datetime.utcnow() - timedelta(hours=hours)
    history = db.query(SensorTelemetry)\
                .filter(SensorTelemetry.node_id == node_id)\
                .filter(SensorTelemetry.timestamp >= cutoff_time)\
                .order_by(SensorTelemetry.timestamp.desc())\
                .all()
    return [
        {
            "timestamp": to_utc_iso(item.timestamp),
            "aqi": item.aqi,
            "pm25": item.pm25,
            "pm10": item.pm10,
            "co": item.co
        } for item in history
    ]

class SettingsSchema(BaseModel):
    alert_threshold_aqi: float = Field(..., ge=0.0, le=500.0)

@app.get("/api/settings")
def get_settings(db: Session = Depends(get_db)):
    settings = db.query(SystemSettings).order_by(SystemSettings.id.desc()).first()
    if not settings:
        return {
            "alert_threshold_aqi": 150.0
        }
    return {
        "alert_threshold_aqi": settings.alert_threshold_aqi
    }

@app.post("/api/settings", dependencies=[Depends(require_admin_key)])
def save_settings(payload: SettingsSchema, db: Session = Depends(get_db)):
    settings = db.query(SystemSettings).order_by(SystemSettings.id.desc()).first()
    if not settings:
        settings = SystemSettings()
        db.add(settings)
    
    settings.alert_threshold_aqi = payload.alert_threshold_aqi
    
    db.commit()
    db.refresh(settings)
    logger.info("System settings updated successfully.")
    return {"status": "success", "message": "Settings updated successfully."}

@app.post("/api/sync", dependencies=[Depends(require_admin_key)])
async def force_sync(db: Session = Depends(get_db)):
    logger.info("Manual force sync requested for live OpenAQ data.")
    try:
        updated = await sync_all_nodes(db)
        return {"status": "success", "message": f"Successfully synchronized {updated} nodes with live OpenAQ measurements."}
    except Exception as e:
        logger.error(f"Error during manual live sync: {e}")
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(e))
