import pytest
from datetime import datetime, timedelta
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from db import Base, SensorNode, SensorTelemetry, TelemetryAnomaly, AlertTicket, SystemSettings
from main import app, get_db

# Set up an in-memory SQLite database for test runs
SQLALCHEMY_DATABASE_URL = "sqlite:///./test.db"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Override the get_db dependency to point to the test db
def override_get_db():
    try:
        db = TestingSessionLocal()
        yield db
    finally:
        db.close()

app.dependency_overrides[get_db] = override_get_db

client = TestClient(app)

@pytest.fixture(autouse=True)
def setup_db():
    # Create tables before each test
    Base.metadata.create_all(bind=engine)
    
    # Seed nodes for test database
    db = TestingSessionLocal()
    if db.query(SensorNode).count() == 0:
        db.bulk_save_objects([
            SensorNode(id=1, latitude=28.6139, longitude=77.2090, area_name="Connaught Place"),
            SensorNode(id=2, latitude=28.5750, longitude=77.2100, area_name="R.K. Puram"),
            SensorNode(id=3, latitude=28.5921, longitude=77.0463, area_name="Dwarka"),
        ])
        db.commit()
    db.close()
    
    yield
    
    # Drop tables after each test to ensure clean isolations
    Base.metadata.drop_all(bind=engine)

def test_get_nodes():
    response = client.get("/api/nodes")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 3
    assert data[0]["area_name"] == "Connaught Place"

def test_ingest_telemetry_valid():
    payload = {
        "node_id": 1,
        "pm25": 45.0,
        "pm10": 80.0,
        "co": 1.1,
        "aqi": 65.0
    }
    response = client.post("/api/telemetry", json=payload)
    assert response.status_code == 201
    data = response.json()
    assert data["status"] == "success"

def test_ingest_telemetry_invalid_node():
    payload = {
        "node_id": 999, # Nonexistent node ID
        "pm25": 45.0,
        "pm10": 80.0,
        "co": 1.1,
        "aqi": 65.0
    }
    response = client.post("/api/telemetry", json=payload)
    assert response.status_code == 404

def test_ingest_telemetry_negative_values():
    payload = {
        "node_id": 1,
        "pm25": -5.0, # Negative validation failure
        "pm10": 80.0,
        "co": 1.1,
        "aqi": 65.0
    }
    response = client.post("/api/telemetry", json=payload)
    assert response.status_code == 422

def test_spatial_anomaly_quarantine():
    # 1. Seed nodes 2 and 3 with low AQI readings to establish neighbor baselines
    db = TestingSessionLocal()
    now = datetime.utcnow()
    db.bulk_save_objects([
        SensorTelemetry(node_id=2, pm25=30.0, pm10=60.0, co=0.8, aqi=50.0, timestamp=now),
        SensorTelemetry(node_id=3, pm25=32.0, pm10=65.0, co=0.9, aqi=52.0, timestamp=now)
    ])
    db.commit()
    db.close()

    # 2. Ingest an extreme outlier (AQI = 750) on Node 1 (adjacent to nodes 2 & 3 within 2km)
    payload = {
        "node_id": 1,
        "pm25": 600.0,
        "pm10": 1100.0,
        "co": 95.0, # Exceeds absolute CO threshold of 50
        "aqi": 750.0
    }
    response = client.post("/api/telemetry", json=payload)
    assert response.status_code == 201
    data = response.json()
    
    # Verify server quarantines the anomalous readings
    assert data["status"] == "quarantined"
    assert "anomaly detected" in data["message"].lower()

def test_get_current_telemetry():
    # Seed one clean telemetry log
    db = TestingSessionLocal()
    db.add(SensorTelemetry(node_id=1, pm25=30.0, pm10=60.0, co=0.8, aqi=50.0, timestamp=datetime.utcnow()))
    db.commit()
    db.close()

    response = client.get("/api/telemetry/current")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 3
    node1_data = next(item for item in data if item["node_id"] == 1)
    assert node1_data["aqi"] == 50.0

def test_get_tickets():
    # Seed an alert ticket
    db = TestingSessionLocal()
    db.add(AlertTicket(node_id=1, severity="Poor", message="Test warning details", status="Open", timestamp=datetime.utcnow()))
    db.commit()
    db.close()

    response = client.get("/api/tickets")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["message"] == "Test warning details"

def test_settings_endpoints(monkeypatch):
    import main

    # Test GET settings default value (must not expose Telegram credentials)
    response = client.get("/api/settings")
    assert response.status_code == 200
    data = response.json()
    assert "telegram_bot_token" not in data
    assert "telegram_chat_id" not in data
    assert data["alert_threshold_aqi"] == 150.0

    # Fail closed when ADMIN_API_KEY is unset
    monkeypatch.setattr(main.settings, "ADMIN_API_KEY", "")
    assert client.post("/api/settings", json={"alert_threshold_aqi": 180.0}, headers={"X-API-Key": "anything"}).status_code == 401

    monkeypatch.setattr(main.settings, "ADMIN_API_KEY", "test_admin_key")
    # Unauthenticated / wrong key rejected with 401
    assert client.post("/api/settings", json={"alert_threshold_aqi": 180.0}).status_code == 401
    assert client.post("/api/settings", json={"alert_threshold_aqi": 180.0}, headers={"X-API-Key": "wrong"}).status_code == 401

    # Test POST settings validation (0-500 range) with valid key
    headers = {"X-API-Key": "test_admin_key"}
    assert client.post("/api/settings", json={"alert_threshold_aqi": -5}, headers=headers).status_code == 422
    assert client.post("/api/settings", json={"alert_threshold_aqi": 501}, headers=headers).status_code == 422

    # Test POST settings valid update
    post_res = client.post("/api/settings", json={"alert_threshold_aqi": 180.0}, headers=headers)
    assert post_res.status_code == 200
    
    # Verify values are updated and credentials are still absent
    get_res = client.get("/api/settings")
    assert get_res.status_code == 200
    updated_data = get_res.json()
    assert "telegram_bot_token" not in updated_data
    assert "telegram_chat_id" not in updated_data
    assert updated_data["alert_threshold_aqi"] == 180.0

def test_protected_write_endpoints_require_api_key(monkeypatch):
    import main

    # Fail closed when ADMIN_API_KEY is unset
    monkeypatch.setattr(main.settings, "ADMIN_API_KEY", "")
    for route, body in [
        ("/api/settings", {"alert_threshold_aqi": 150.0}),
        ("/api/sync", None),
        ("/api/simulate/random-anomaly", None),
    ]:
        res = client.post(route, json=body) if body is not None else client.post(route)
        assert res.status_code == 401

    # Reject missing or wrong X-API-Key when ADMIN_API_KEY is set
    monkeypatch.setattr(main.settings, "ADMIN_API_KEY", "secret_key_abc")
    for route, body in [
        ("/api/settings", {"alert_threshold_aqi": 150.0}),
        ("/api/sync", None),
        ("/api/simulate/random-anomaly", None),
    ]:
        res_no_key = client.post(route, json=body) if body is not None else client.post(route)
        assert res_no_key.status_code == 401
        res_wrong_key = (
            client.post(route, json=body, headers={"X-API-Key": "wrong_key"})
            if body is not None
            else client.post(route, headers={"X-API-Key": "wrong_key"})
        )
        assert res_wrong_key.status_code == 401

    # Valid key succeeds on protected route
    res_ok = client.post("/api/simulate/random-anomaly", headers={"X-API-Key": "secret_key_abc"})
    assert res_ok.status_code == 201

def test_public_telemetry_is_simulated_and_never_sends_telegram(monkeypatch):
    import main
    import predictor

    telegram_calls = []
    monkeypatch.setattr(main.settings, "ADMIN_API_KEY", "secret_key_abc")
    monkeypatch.setattr(
        predictor,
        "fetch_weather_forecast",
        lambda lat, lon: {"temp": 25.0, "humidity": 50.0, "wind_speed": 3.0, "wind_dir": 270, "boundary_layer": 800},
    )
    monkeypatch.setattr(predictor, "dispatch_telegram_alert", lambda db, msg: telegram_calls.append(msg))

    # Public demo telemetry (no key) -> stored as simulated, never sends Telegram
    public_res = client.post("/api/telemetry", json={"node_id": 1, "pm25": 250.0, "pm10": 420.0, "co": 4.2, "aqi": 350.0})
    assert public_res.status_code == 201
    assert len(telegram_calls) == 0

    db = TestingSessionLocal()
    try:
        latest_public = db.query(SensorTelemetry).order_by(SensorTelemetry.id.desc()).first()
        assert latest_public.source == "simulated"
    finally:
        db.close()

    # Authenticated telemetry (valid key) -> stored as live
    admin_res = client.post(
        "/api/telemetry",
        json={"node_id": 2, "pm25": 25.0, "pm10": 50.0, "co": 0.9, "aqi": 60.0},
        headers={"X-API-Key": "secret_key_abc"},
    )
    assert admin_res.status_code == 201

    db = TestingSessionLocal()
    try:
        latest_admin = db.query(SensorTelemetry).order_by(SensorTelemetry.id.desc()).first()
        assert latest_admin.source == "live"
    finally:
        db.close()

def test_telegram_alert_uses_env_without_markdown(monkeypatch):
    import predictor

    captured = {}

    class DummyResponse:
        status_code = 200
        text = "ok"

    def fake_post(url, json=None, timeout=None):
        captured["url"] = url
        captured["json"] = json
        return DummyResponse()

    monkeypatch.setattr(predictor.config_settings, "TELEGRAM_BOT_TOKEN", "env_token_xyz")
    monkeypatch.setattr(predictor.config_settings, "TELEGRAM_CHAT_ID", "env_chat_789")
    monkeypatch.setattr(predictor.requests, "post", fake_post)

    db = TestingSessionLocal()
    try:
        predictor.dispatch_telegram_alert(db, "AQI is high at Connaught_Place")
    finally:
        db.close()

    assert captured["url"] == "https://api.telegram.org/botenv_token_xyz/sendMessage"
    assert captured["json"]["chat_id"] == "env_chat_789"
    assert "parse_mode" not in captured["json"]
    assert "Connaught_Place" in captured["json"]["text"]

def test_get_telemetry_history():
    db = TestingSessionLocal()
    now = datetime.utcnow()
    t1 = SensorTelemetry(node_id=1, pm25=10.0, pm10=20.0, co=0.5, aqi=30.0, timestamp=now - timedelta(hours=10))
    t2 = SensorTelemetry(node_id=1, pm25=20.0, pm10=40.0, co=1.0, aqi=60.0, timestamp=now - timedelta(hours=4))
    t3 = SensorTelemetry(node_id=1, pm25=30.0, pm10=60.0, co=1.5, aqi=90.0, timestamp=now - timedelta(hours=2))
    
    db.add_all([t1, t2, t3])
    db.commit()
    db.close()

    response = client.get("/api/telemetry/history/1")
    assert response.status_code == 200
    data = response.json()
    assert len(data) == 2
    assert data[0]["aqi"] == 90.0
    assert data[1]["aqi"] == 60.0

    response_12 = client.get("/api/telemetry/history/1?hours=12")
    assert response_12.status_code == 200
    data_12 = response_12.json()
    assert len(data_12) == 3
    assert data_12[0]["aqi"] == 90.0
    assert data_12[1]["aqi"] == 60.0
    assert data_12[2]["aqi"] == 30.0

    response_404 = client.get("/api/telemetry/history/999")
    assert response_404.status_code == 404

def test_ingest_rate_limiting(monkeypatch):
    import predictor

    monkeypatch.setattr(
        predictor,
        "fetch_weather_forecast",
        lambda lat, lon: {"temp": 25.0, "humidity": 50.0, "wind_speed": 3.0, "wind_dir": 270, "boundary_layer": 800},
    )
    payload = {
        "node_id": 1,
        "pm25": 45.0,
        "pm10": 80.0,
        "co": 1.1,
        "aqi": 65.0
    }
    # Send 100 rapid requests
    responses = [client.post("/api/telemetry", json=payload) for _ in range(100)]
    status_codes = [r.status_code for r in responses]
    assert 429 in status_codes

def test_rate_limit_uses_x_forwarded_for():
    import main
    from starlette.requests import Request

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/telemetry",
        "headers": [(b"x-forwarded-for", b"203.0.113.10, 10.0.0.1")],
        "client": ("127.0.0.1", 12345),
    }
    req = Request(scope)
    assert main.dev_exempt_remote_address(req) == "203.0.113.10"

def test_health_check():
    response = client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["database"] == "connected"



