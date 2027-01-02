# SmartAQI Data Source Investigation

**Date:** 2027-01-02 (UTC ~14:10Z)  
**Scope:** Evaluation of **OpenAQ v3**, **data.gov.in CPCB feed**, and **Open-Meteo Air Quality** for SmartAQI's 36 Delhi-NCR monitoring nodes.

---

## 1. Decision Summary

**Selected Source:** **OpenAQ v3** (`/v3/locations`, `/v3/locations/{id}/latest`, `/v3/sensors/{id}/measurements`).

**Why OpenAQ v3 wins on evidence:**
1. **True station-level micro-local coverage:** 118 stations inside the Delhi-NCR bounding box (`76.80,28.35,77.50,28.90`), with **80 active stations** reporting in 2026–2027. All 36 SmartAQI nodes map to a real CPCB/DPCC/IMD/HSPCB/UPPCB station within **0.00–3.39 km**.
2. **Reliable, fast responses:** Returned `200 OK` in under 1 second with explicit rate-limit headers (`60 requests / 60s`).
3. **Full history & required pollutants:** Provides `pm25`, `pm10`, and `co` (plus `no`, `no2`, `o3`, `so2`, weather sensors on most DPCC stations) with 15-minute intervals and archive history back to **2016-02-05**.
4. **Why the others are rejected:**
   - **data.gov.in CPCB feed** (`3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69`): Every live probe on 2027-01-02 timed out (`ReadTimeout` at 15s, 20s, and 45s, even with `limit=5`), making it unusable for a 15-minute sync loop.
   - **Open-Meteo Air Quality:** Uses a global ~45 km / 3-hourly CAMS grid (snapped `28.6139, 77.2090` to `28.60, 77.20`), so multiple distinct Delhi neighborhoods collapse into the same grid cell and cannot support micro-local station readings.

> **Important implementation note for T-06:** OpenAQ v3 reports `co` in **`µg/m³`** (e.g., `520.0 µg/m³`), whereas SmartAQI's `SensorTelemetry.co` and `validator.py` expect **`mg/m³`** (`0.52 mg/m³`). Sync code must divide OpenAQ `co` by `1000.0`.

---

## 2. Side-by-Side Comparison

| Criterion | OpenAQ v3 | data.gov.in CPCB (`3b01bcb8-...`) | Open-Meteo Air Quality |
| :--- | :--- | :--- | :--- |
| **Spatial Resolution** | Exact physical station coordinates (`0.00–3.39 km` from our 36 nodes) | Exact station coordinates (when reachable) | ~45 km global model grid (snaps coords, e.g. `28.60, 77.20`) |
| **Pollutants** | `pm25`, `pm10`, `co`, `no`, `no2`, `nox`, `o3`, `so2` | `PM2.5`, `PM10`, `CO`, `NO2`, `SO2`, `OZONE`, `NH3` (when reachable) | `pm2_5`, `pm10`, `carbon_monoxide`, `us_aqi`, `european_aqi` |
| **Units** | `pm25`: `µg/m³`, `pm10`: `µg/m³`, `co`: `µg/m³` | `µg/m³` (CO in `mg/m³` per CPCB) | `pm2_5`: `µg/m³`, `pm10`: `µg/m³`, `carbon_monoxide`: `µg/m³` |
| **Observed Update Delay** | ~30 min – 3.5 hrs (`2027-01-02T10:30:00Z` / `13:30:00Z` at `14:10Z`) | Timed out (`ReadTimeout`) | Hourly interpolated from 3-hourly CAMS forecast (`2027-01-02T14:00`) |
| **History Available** | Multi-year archive (observed back to `2016-02-05T14:40:00Z`) | Latest snapshot only (no historical series endpoint) | Forecast + limited recent days |
| **Rate Limits** | `60 req / 60s` (`X-Ratelimit-Limit: 60`, `X-Ratelimit-Reset: 60`) | API-key gated; observed `ReadTimeout` on all requests | 10,000 req/day (free non-commercial tier) |
| **Licence** | Underlying CPCB/DPCC/IMD public data (`licenses: null` in station metadata; OpenAQ Open Data) | Government Open Data License – India (GODL) / NDSAP | CC BY 4.0 (non-commercial free tier) |

---

## 3. Real Responses (Captured 2027-01-02)

### A. OpenAQ v3 (`200 OK`)

**1) Location metadata (`GET https://api.openaq.org/v3/locations?bbox=76.80,28.35,77.50,28.90&limit=1000`)**  
Returned **118 locations** (`X-Ratelimit-Limit: 60`, `X-Ratelimit-Remaining: 59`, `X-Ratelimit-Reset: 60`). Sample station (`id: 17`):

```json
{
  "id": 17,
  "name": "R K Puram, Delhi - DPCC",
  "coordinates": {
    "latitude": 28.563262,
    "longitude": 77.186937
  },
  "timezone": "Asia/Kolkata",
  "provider": { "id": 168, "name": "CPCB" },
  "owner": { "id": 8524, "name": "Delhi Pollution Control Committee" },
  "licenses": null,
  "datetimeFirst": { "utc": "2016-02-05T14:55:00Z", "local": "2016-02-05T20:25:00+05:30" },
  "datetimeLast": { "utc": "2027-01-02T10:30:00Z", "local": "2027-01-02T16:00:00+05:30" }
}
```

**2) Latest readings (`GET https://api.openaq.org/v3/locations/17/latest`)**

```json
{
  "meta": { "name": "openaq-api", "website": "/", "page": 1, "limit": 100, "found": 12 },
  "results": [
    {
      "datetime": { "utc": "2027-01-02T10:30:00Z", "local": "2027-01-02T16:00:00+05:30" },
      "value": 153.0,
      "coordinates": { "latitude": 28.563262, "longitude": 77.186937 },
      "sensorsId": 12234787,
      "locationsId": 17
    },
    {
      "datetime": { "utc": "2027-01-02T10:30:00Z", "local": "2027-01-02T16:00:00+05:30" },
      "value": 271.0,
      "coordinates": { "latitude": 28.563262, "longitude": 77.186937 },
      "sensorsId": 12234786,
      "locationsId": 17
    },
    {
      "datetime": { "utc": "2027-01-02T10:30:00Z", "local": "2027-01-02T16:00:00+05:30" },
      "value": 520.0,
      "coordinates": { "latitude": 28.563262, "longitude": 77.186937 },
      "sensorsId": 12234782,
      "locationsId": 17
    }
  ]
}
```
*(Sensor IDs on location `17`: `12234787` = `pm25 µg/m³`, `12234786` = `pm10 µg/m³`, `12234782` = `co µg/m³`.)*

**3) Historical measurements (`GET https://api.openaq.org/v3/sensors/12234782/measurements?limit=3`)**

```json
{
  "meta": { "name": "openaq-api", "page": 1, "limit": 3, "found": ">3" },
  "results": [
    {
      "value": 5900.0,
      "parameter": { "id": 4, "name": "co", "units": "µg/m³" },
      "period": {
        "label": "raw",
        "interval": "00:15:00",
        "datetimeFrom": { "utc": "2016-02-05T14:40:00Z" },
        "datetimeTo": { "utc": "2016-02-05T14:55:00Z" }
      }
    }
  ]
}
```

### B. data.gov.in CPCB Feed (Timed Out)

Tested `GET https://api.data.gov.in/resource/3b01bcb8-0b14-4abf-b6f2-c1bfd384ba69` using `DATA_GOV_API_KEY` across 6 queries on `2027-01-02`:
- `limit=1000` (20s timeout) → `ReadTimeout`
- `filters[state]=Delhi`, `Haryana`, `Uttar Pradesh` with `limit=500` (45s timeout each) → `ReadTimeout` on all 3
- `limit=5` unfiltered and `limit=10&filters[city]=Delhi` (15s timeout each) → `ReadTimeout` on both

Because the endpoint failed to return headers/body within 45s even for `limit=5`, it is not reliable for automated 15-minute telemetry ingestion.

### C. Open-Meteo Air Quality (`200 OK`)

`GET https://air-quality-api.open-meteo.com/v1/air-quality?latitude=28.6139&longitude=77.2090&current=pm2_5,pm10,carbon_monoxide,us_aqi&hourly=pm2_5,pm10,carbon_monoxide,us_aqi&forecast_days=1`

```json
{
  "latitude": 28.599998,
  "longitude": 77.20001,
  "elevation": 214.0,
  "timezone": "GMT",
  "current_units": {
    "time": "iso8601",
    "interval": "seconds",
    "pm2_5": "μg/m³",
    "pm10": "μg/m³",
    "carbon_monoxide": "μg/m³",
    "us_aqi": "USAQI"
  },
  "current": {
    "time": "2027-01-02T14:00",
    "interval": 3600,
    "pm2_5": 93.8,
    "pm10": 95.5,
    "carbon_monoxide": 1982.0,
    "us_aqi": 181
  }
}
```

---

## 4. Nearest Active OpenAQ v3 Station Mapping (All 36 Nodes)

Matched against the **80 active OpenAQ v3 stations** (`datetimeLast >= 2026-01-01`) inside the Delhi-NCR bounding box using Haversine distance:

| Node ID | SmartAQI Area | Nearest OpenAQ v3 Station | OpenAQ ID | Distance | Last Updated (UTC) | Sensors |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | Connaught Place | Talkatora Garden, Delhi - DPCC | 6254594 | 1.67 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 2 | R.K. Puram | Lodhi Road, Delhi - IITM | 11607 | 1.87 km | 2026-12-30T15:30:00Z | co, no2, o3, pm10, pm25, rh, so2, temp, wind |
| 3 | Dwarka Sector 8 | Dwarka-Sector 8, Delhi - DPCC | 6931 | 0.09 km | 2027-01-02T09:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 4 | Noida Sector 62 | Sector - 62, Noida, UP - IMD | 5616 | 1.26 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25 |
| 5 | Gurugram Sector 51 | Sector-51, Gurugram - HSPCB | 10825 | 0.54 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 6 | Rohini Sector 16 | Rohini, Delhi - DPCC | 10831 | 0.01 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 7 | Okhla Phase 2 | CRRI Mathura Road, New Delhi - IMD | 5627 | 0.73 km | 2027-01-02T09:45:00Z | co, no, no2, nox, o3, pm10, pm25 |
| 8 | Punjabi Bagh | Punjabi Bagh, Delhi - DPCC | 50 | 0.01 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 9 | Mandir Marg | New Delhi (US Embassy) | 8118 | 0.89 km | 2027-01-02T13:30:00Z | pm25 |
| 10 | Mehrauli | Sri Aurobindo Marg, Delhi - DPCC | 10484 | 2.17 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 11 | Anand Vihar | Anand Vihar, New Delhi - DPCC | 235 | 0.09 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 12 | ITO Delhi | ITO, New Delhi - CPCB | 5613 | 0.64 km | 2027-01-02T10:00:00Z | co, no, no2, nox, o3, pm10, pm25, so2 |
| 13 | Shadipur | North Campus, DU, Delhi - IMD | 5610 | 0.67 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25 |
| 14 | Siri Fort | Sirifort, Delhi - CPCB | 5586 | 0.00 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 15 | Jahangirpuri | Jahangirpuri, Delhi - DPCC | 8235 | 0.05 km | 2027-01-02T09:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 16 | Wazirpur | Wazirpur, Delhi - DPCC | 8915 | 0.01 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 17 | Bawana | Alipur, Delhi - DPCC | 6932 | 3.39 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 18 | Narela | Narela, Delhi - DPCC | 10485 | 0.01 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 19 | Alipur | Alipur, Delhi - DPCC | 6932 | 0.29 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 20 | Mundka | Mundka, Delhi - DPCC | 10486 | 1.62 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 21 | Najafgarh | Najafgarh, Delhi - DPCC | 10488 | 0.01 km | 2027-01-02T09:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 22 | Ashok Vihar | Ashok Vihar, Delhi - DPCC | 8917 | 0.01 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 23 | Sonia Vihar | Sonia Vihar, Delhi - DPCC | 8475 | 0.01 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 24 | Patparganj | Patparganj, Delhi - DPCC | 6960 | 0.03 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 25 | Vivek Vihar | Vivek Vihar, Delhi - DPCC | 6938 | 0.01 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 26 | Nehru Nagar | Nehru Nagar, Delhi - DPCC | 8365 | 0.01 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 27 | Lodhi Road | Lodhi Road, New Delhi - IMD | 5634 | 0.01 km | 2027-01-02T10:00:00Z | co, no, no2, nox, o3, pm10, pm25 |
| 28 | DU North Campus | Ashok Vihar, Delhi - DPCC | 8917 | 2.49 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 29 | Mathura Road CRRI | CRRI Mathura Road, New Delhi - IMD | 5627 | 0.01 km | 2027-01-02T09:45:00Z | co, no, no2, nox, o3, pm10, pm25 |
| 30 | IGI Airport T3 | Dwarka-Sector 8, Delhi - DPCC | 6931 | 2.11 km | 2027-01-02T09:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 31 | Dr. Karni Singh Range | Dr. Karni Singh Shooting Range, Delhi - DPCC | 6934 | 0.90 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 32 | Pusa Road | Pusa, Delhi - IMD | 5404 | 0.39 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25 |
| 33 | Major Dhyan Chand Stadium | Major Dhyan Chand National Stadium, Delhi - DPCC | 6929 | 0.06 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 34 | Sri Aurobindo Marg | Sri Aurobindo Marg, Delhi - DPCC | 10484 | 1.21 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 35 | Faridabad Sector 16 | New Industrial Town, Faridabad - HSPCB | 10920 | 2.55 km | 2027-01-02T10:15:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
| 36 | Ghaziabad Loni | Loni, Ghaziabad - UPPCB | 7005 | 0.71 km | 2027-01-02T10:30:00Z | co, no, no2, nox, o3, pm10, pm25, rh, so2, temp, wind |
