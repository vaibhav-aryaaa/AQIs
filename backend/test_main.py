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

    # Hours must be capped at 1-168
    assert client.get("/api/telemetry/history/1?hours=1000000000000").status_code == 422
    assert client.get("/api/telemetry/history/1?hours=0").status_code == 422
    assert client.get("/api/telemetry/history/1?hours=169").status_code == 422

def test_all_api_and_ws_timestamps_are_utc_aware(monkeypatch):
    import predictor

    monkeypatch.setattr(
        predictor,
        "fetch_weather_forecast",
        lambda lat, lon: {"temp": 25.0, "humidity": 50.0, "wind_speed": 3.0, "wind_dir": 270, "boundary_layer": 800},
    )

    with client.websocket_connect("/api/ws") as ws:
        res = client.post("/api/telemetry", json={"node_id": 1, "pm25": 30.0, "pm10": 60.0, "co": 0.9, "aqi": 55.0})
        assert res.status_code == 201
        ws_msg = ws.receive_json()
        assert ws_msg["type"] == "telemetry"
        ws_ts = ws_msg["data"]["timestamp"]
        assert ws_ts.endswith("Z")
        assert datetime.fromisoformat(ws_ts).tzinfo is not None

    current_res = client.get("/api/telemetry/current")
    assert current_res.status_code == 200
    node1 = next(item for item in current_res.json() if item["node_id"] == 1)
    assert node1["timestamp"].endswith("Z")
    assert datetime.fromisoformat(node1["timestamp"]).tzinfo is not None

    forecast_res = client.get("/api/forecast/1")
    assert forecast_res.status_code == 200
    f_ts = forecast_res.json()["forecast_timestamp"]
    assert f_ts.endswith("Z")
    assert datetime.fromisoformat(f_ts).tzinfo is not None

def test_ingest_rate_limiting(monkeypatch):
    import main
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
    main.limiter.reset()
    assert 429 in status_codes

def test_rate_limit_trusted_proxy_hops_and_localhost_exemption(monkeypatch):
    import main
    from starlette.requests import Request

    def make_req(headers=None, client=("127.0.0.1", 12345)):
        scope = {
            "type": "http",
            "method": "POST",
            "path": "/api/telemetry",
            "headers": headers or [],
            "client": client,
        }
        return Request(scope)

    monkeypatch.setattr(main.settings, "ENVIRONMENT", "development")
    monkeypatch.setattr(main.settings, "TRUSTED_PROXY_HOPS", 1)

    # Spoofed leftmost X-Forwarded-For must NOT be trusted or grant localhost exemption
    req_spoofed = make_req(
        headers=[(b"x-forwarded-for", b"127.0.0.1, 203.0.113.10")],
        client=("10.0.0.5", 12345),
    )
    assert main.dev_exempt_remote_address(req_spoofed) == "203.0.113.10"

    # Configurable hop count (e.g. Cloudflare + Render = 2 hops)
    monkeypatch.setattr(main.settings, "TRUSTED_PROXY_HOPS", 2)
    req_two_hops = make_req(
        headers=[(b"x-forwarded-for", b"1.1.1.1, 203.0.113.10, 172.68.1.1")],
        client=("10.0.0.5", 12345),
    )
    assert main.dev_exempt_remote_address(req_two_hops) == "203.0.113.10"

    # X-Forwarded-For: 127.0.0.1 never grants localhost exemption even from loopback socket
    req_hdr_loopback = make_req(
        headers=[(b"x-forwarded-for", b"127.0.0.1")],
        client=("127.0.0.1", 12345),
    )
    assert main.dev_exempt_remote_address(req_hdr_loopback) == "127.0.0.1"

    # Direct loopback in development (no proxy headers) is exempted
    req_dev_local = make_req(headers=[], client=("127.0.0.1", 12345))
    assert main.dev_exempt_remote_address(req_dev_local) is None

    # Production mode disables localhost exemption completely
    monkeypatch.setattr(main.settings, "ENVIRONMENT", "production")
    assert main.dev_exempt_remote_address(req_dev_local) == "127.0.0.1"

def test_simulated_and_live_data_fully_separated(monkeypatch):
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

    # 1. Seed live neighbors at ~50 AQI and a simulated neighbor spike at 400 AQI
    db = TestingSessionLocal()
    now = datetime.utcnow()
    db.bulk_save_objects([
        SensorTelemetry(node_id=2, pm25=30.0, pm10=60.0, co=0.8, aqi=50.0, source="live", timestamp=now),
        SensorTelemetry(node_id=3, pm25=32.0, pm10=65.0, co=0.9, aqi=52.0, timestamp=now),
        SensorTelemetry(node_id=2, pm25=300.0, pm10=500.0, co=5.0, aqi=400.0, source="simulated", timestamp=now + timedelta(seconds=1)),
    ])
    db.commit()
    db.close()

    # Live reading on node 1 at 55 AQI must validate against live neighbors only (not quarantined)
    live_res = client.post(
        "/api/telemetry",
        json={"node_id": 1, "pm25": 35.0, "pm10": 65.0, "co": 0.9, "aqi": 55.0},
        headers={"X-API-Key": "secret_key_abc"},
    )
    assert live_res.status_code == 201
    assert live_res.json()["status"] == "success"

    # 2. Public simulated high-AQI reading creates a simulated ticket and never sends Telegram
    sim_res = client.post(
        "/api/telemetry",
        json={"node_id": 1, "pm25": 250.0, "pm10": 420.0, "co": 4.2, "aqi": 350.0},
    )
    assert sim_res.status_code == 201
    assert len(telegram_calls) == 0

    tickets_res = client.get("/api/tickets")
    assert tickets_res.status_code == 200
    sim_tickets = [t for t in tickets_res.json() if t["node_id"] == 1 and t["source"] == "simulated"]
    assert len(sim_tickets) == 1
    assert sim_tickets[0]["status"] == "Open"

    # 3. Live low-AQI reading must NOT resolve the simulated ticket
    live_low_res = client.post(
        "/api/telemetry",
        json={"node_id": 1, "pm25": 15.0, "pm10": 30.0, "co": 0.4, "aqi": 35.0},
        headers={"X-API-Key": "secret_key_abc"},
    )
    assert live_low_res.status_code == 201
    sim_tickets_after = [t for t in client.get("/api/tickets").json() if t["node_id"] == 1 and t["source"] == "simulated"]
    assert sim_tickets_after[0]["status"] == "Open"

    # 4. GET /api/forecast/{node_id} must never send Telegram
    db = TestingSessionLocal()
    db.add(SensorTelemetry(node_id=2, pm25=250.0, pm10=420.0, co=4.2, aqi=350.0, source="live", timestamp=datetime.utcnow() + timedelta(seconds=5)))
    db.commit()
    db.close()

    forecast_res = client.get("/api/forecast/2")
    assert forecast_res.status_code == 200
    assert len(telegram_calls) == 0

def test_dispatch_telegram_alert_redacts_token_on_error(monkeypatch, capsys):
    import predictor
    import requests as req_lib

    secret_token = "999888777:SECRET_BOT_TOKEN_XYZ"
    monkeypatch.setattr(predictor.config_settings, "TELEGRAM_BOT_TOKEN", secret_token)
    monkeypatch.setattr(predictor.config_settings, "TELEGRAM_CHAT_ID", "123456")

    def raise_conn_error(url, json=None, timeout=None):
        raise req_lib.exceptions.ConnectionError(f"Failed to connect to {url}")

    monkeypatch.setattr(predictor.requests, "post", raise_conn_error)

    db = TestingSessionLocal()
    try:
        predictor.dispatch_telegram_alert(db, "Test alert message")
    finally:
        db.close()

    captured_out = capsys.readouterr().out
    assert secret_token not in captured_out
    assert "[REDACTED]" in captured_out

def test_non_ascii_api_key_returns_401_not_500(monkeypatch):
    import main

    monkeypatch.setattr(main.settings, "ADMIN_API_KEY", "ascii_secret_key")
    # Raw Latin-1 non-ASCII header bytes (sent by curl/HTTP clients, crashes str hmac.compare_digest with 500)
    non_ascii_headers = {b"X-API-Key": "clé-secrète".encode("latin-1")}

    res = client.post("/api/settings", json={"alert_threshold_aqi": 150.0}, headers=non_ascii_headers)
    assert res.status_code == 401

    tel_res = client.post(
        "/api/telemetry",
        json={"node_id": 1, "pm25": 25.0, "pm10": 50.0, "co": 0.9, "aqi": 60.0},
        headers=non_ascii_headers,
    )
    assert tel_res.status_code == 201
    assert main.is_valid_admin_key("clé-secrète-🔑") is False

def test_websocket_upgrade_returns_101_on_uvicorn(tmp_path):
    import base64
    import os
    import socket
    import subprocess
    import sys
    import time
    import requests as req_lib

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    backend_dir = os.path.dirname(os.path.abspath(__file__))
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{tmp_path / 'ws_test.db'}"

    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=backend_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                r = req_lib.get(f"http://127.0.0.1:{port}/api/health", timeout=1)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)
        else:
            stdout, stderr = proc.communicate(timeout=2)
            raise AssertionError(f"uvicorn did not become healthy: {stderr.decode(errors='replace')}")

        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        upgrade_req = (
            f"GET /api/ws HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        ).encode("ascii")

        with socket.create_connection(("127.0.0.1", port), timeout=5) as ws_sock:
            ws_sock.sendall(upgrade_req)
            resp = ws_sock.recv(1024).decode("ascii", errors="replace")

        status_line = resp.splitlines()[0]
        assert "101" in status_line, f"Expected 101 Switching Protocols, got: {status_line}"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

def test_health_check():
    response = client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["database"] == "connected"



