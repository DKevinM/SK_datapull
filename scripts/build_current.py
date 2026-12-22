import requests
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import math
import pandas as pd
import numpy as np

# =========================================================
# RATE-LIMITED FETCH
# =========================================================
# The province's ArcGIS org enforces a shared per-minute request quota
# across all these station endpoints (6000 request units/min). Hitting
# 6+ endpoints back-to-back can trip a 429 on whichever request lands
# last, which silently dropped that station's data for the whole run.
# A short delay between requests plus a retry-with-backoff on 429
# (honoring the API's own "retry after 60 sec" guidance) fixes that.

REQUEST_DELAY_SECONDS = 3
RATE_LIMIT_RETRY_SECONDS = 65
MAX_RETRIES = 3


def fetch_json(url, params, label):
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = requests.get(url, params=params, timeout=60)
        except requests.RequestException as ex:
            # One source being down shouldn't stop the map: the others still carry it.
            print(f"FAILED ({type(ex).__name__}): {label}")
            return None
        try:
            data = r.json()
        except ValueError:
            print(f"FAILED (bad JSON): {label}")
            return None

        if isinstance(data, dict) and data.get("error", {}).get("code") == 429:
            print(f"Rate limited on {label} (attempt {attempt}/{MAX_RETRIES}); "
                  f"waiting {RATE_LIMIT_RETRY_SECONDS}s before retrying...")
            if attempt < MAX_RETRIES:
                time.sleep(RATE_LIMIT_RETRY_SECONDS)
                continue
            print(f"FAILED (still rate-limited after {MAX_RETRIES} attempts): {label}")
            return None

        return data
    return None


# =========================================================
# CURRENT STATION GEOMETRY
# =========================================================

CURRENT_API = "https://services3.arcgis.com/zcv98lgAl8xQ04cW/ArcGIS/rest/services/Hourly_Ambient_Air_Quality/FeatureServer/0/query"

# =========================================================
# HISTORICAL RAW TABLES
# =========================================================

RAW_APIS = {
    "Regina":
        "https://services3.arcgis.com/zcv98lgAl8xQ04cW/ArcGIS/rest/services/Regina_Ambient_Air_Quality_Raw/FeatureServer/0/query",

    "Saskatoon":
        "https://services3.arcgis.com/zcv98lgAl8xQ04cW/ArcGIS/rest/services/Saskatoon_Ambient_Air_Quality_Raw/FeatureServer/0/query",

    "Prince Albert":
        "https://services3.arcgis.com/zcv98lgAl8xQ04cW/ArcGIS/rest/services/Prince_Albert_Ambient_Air_Quality_Raw/FeatureServer/0/query",
    
    "Estevan":
        "https://services3.arcgis.com/zcv98lgAl8xQ04cW/ArcGIS/rest/services/Estevan_Historical_Ambient_Air_Quality_Raw/FeatureServer/0/query",

    "Swift Current":
        "https://services3.arcgis.com/zcv98lgAl8xQ04cW/ArcGIS/rest/services/Swift_Current_Ambient_Air_Quality_Raw/FeatureServer/0/query",

    "Buffalo Narrows":
        "https://services3.arcgis.com/zcv98lgAl8xQ04cW/ArcGIS/rest/services/Buffalo_Narrows_Ambient_Air_Quality_Raw/FeatureServer/0/query"
}

OUTPUT = Path("data/current_map.geojson")

# Fresh hourly readings (2026-12-21). The *_Raw tables above update once a day (~06:40 UTC), so on their own
# the "current" map was up to a day old. The province's Hourly layer (CURRENT_API) is about an hour behind but
# holds only the newest hour; collect_sk_hourly.py saves it every 15 min. Checked over 66 station-hours: same
# hour labels and same values as the Raw tables (Raw just rounds wind to whole numbers).
HOURLY_CSV = Path("/opt/airquality/data/sk_hourly/sk_hourly.csv")

# A station whose newest AQHI is older than this isn't "current" and is left off the map.
MAX_AGE_HOURS = 6

# =========================================================
# TIME WINDOW
# =========================================================

now_utc = datetime.now(timezone.utc)
cutoff = now_utc - timedelta(hours=36)

start_ms = int(cutoff.timestamp() * 1000)

# =========================================================
# CLEANER
# =========================================================

def clean_val(x):
    try:
        x = float(x)

        if x <= -999:
            return None

        return round(x, 1)

    except:
        return None

# =========================================================
# AQHI
# =========================================================

def calc_aqhi(pm25, no2, o3):

    try:

        if None in [pm25, no2, o3]:
            return None

        aqhi = (10/10.4) * (
            100 * (
                math.exp(0.000871 * no2) +
                math.exp(0.000537 * o3) +
                math.exp(0.000487 * pm25) - 3
            )
        )

        aqhi = round(aqhi)

        return max(1, min(10, aqhi))

    except:
        return None

# =========================================================
# GET CURRENT GEOMETRY
# =========================================================

print("\n=== PULLING CURRENT STATIONS ===")

current_data = fetch_json(
    CURRENT_API,
    {
        "where": "1=1",
        "outFields": "*",
        "returnGeometry": "true",
        "outSR": "4326",
        "f": "geojson"
    },
    "station geometry"
)

station_geometry = {}

if current_data and "features" in current_data:
    for f in current_data["features"]:

        p = f["properties"]

        station_geometry[p["COMMUNITY"]] = f["geometry"]

print("Current geometry stations:", len(station_geometry))

# =========================================================
# PULL RAW HISTORICAL DATA
# =========================================================

rows = []


def add_row(station, when, a, source):
    pm25, no2, o3 = clean_val(a.get("PM2_5")), clean_val(a.get("NO2")), clean_val(a.get("O3"))
    rows.append({
        "station": station,
        "datetime": when,
        "PM25": pm25, "NO2": no2, "O3": o3,
        "WS": clean_val(a.get("WS")), "WD": clean_val(a.get("WD")),
        "TEMP": clean_val(a.get("TEMP")), "RH": clean_val(a.get("RH")),
        "AQHI": calc_aqhi(pm25, no2, o3),
        "source": source,
    })


for i, (station, api) in enumerate(RAW_APIS.items()):

    if i > 0:
        time.sleep(REQUEST_DELAY_SECONDS)

    print(f"\n=== PULLING {station} ===")

    data = fetch_json(
        api,
        {
            "where": "1=1",
            "outFields": "*",
            "orderByFields": "DATETIME DESC",
            "resultRecordCount": 2000,
            "f": "json"
        },
        station
    )

    if not data or "features" not in data:
        print("FAILED:", station)
        if data:
            print(json.dumps(data, indent=2)[:3000])
        continue

    print("Rows returned:", len(data["features"]))

    for f in data["features"]:

        a = f["attributes"]
        add_row(station, datetime.fromtimestamp(a["DATETIME"] / 1000, timezone.utc), a, "raw")

# Our saved hourly readings, then the live newest hour (covers us if the collector has stopped).
if HOURLY_CSV.exists():
    saved = pd.read_csv(HOURLY_CSV)
    for a in saved[saved["COMMUNITY"].isin(RAW_APIS)].to_dict("records"):
        add_row(a["COMMUNITY"], pd.Timestamp(a["datetime_utc"]).to_pydatetime(), a, "hourly")
        if a["COMMUNITY"] not in station_geometry and pd.notna(a.get("lon")) and pd.notna(a.get("lat")):
            station_geometry[a["COMMUNITY"]] = {"type": "Point", "coordinates": [a["lon"], a["lat"]]}
else:
    print("Saved hourly readings not found:", HOURLY_CSV)

for f in (current_data or {}).get("features", []):
    a = f["properties"]
    if a.get("DATETIME") and a.get("COMMUNITY") in RAW_APIS:
        add_row(a["COMMUNITY"], datetime.fromtimestamp(a["DATETIME"] / 1000, timezone.utc), a, "live")

# =========================================================
# DATAFRAME
# =========================================================

df = pd.DataFrame(rows)

if len(df) == 0:
    raise SystemExit("NO HISTORICAL DATA RETURNED")

df = df[df["datetime"] >= cutoff]
    
print("\n=== RAW DATAFRAME CHECK ===")
print("Total rows:", len(df))
print("Stations:", df["station"].nunique())

# =========================================================
# ONE ROW PER STATION-HOUR, NO MISSING HOURS
# =========================================================
# Where sources overlap: Raw table first, then live, then our saved copy. Every station gets a full run of
# hours, so a lag of 3 rows really is 3 hours ago even when an hour is missing.

VALUE_COLS = ["PM25", "NO2", "O3", "WS", "WD", "TEMP", "RH", "AQHI"]

df["datetime"] = pd.to_datetime(df["datetime"], utc=True).dt.floor("h")
df[VALUE_COLS] = df[VALUE_COLS].apply(pd.to_numeric, errors="coerce")
df["rank"] = df["source"].map({"raw": 0, "live": 1, "hourly": 2})
df = df.sort_values(["station", "datetime", "rank"]).drop_duplicates(["station", "datetime"])
print("Rows used by source:", df["source"].value_counts().to_dict())

df = pd.concat([
    g.set_index("datetime")[VALUE_COLS].asfreq("h").assign(station=name).reset_index()
    for name, g in df.groupby("station")
], ignore_index=True)
df["geometry"] = df["station"].map(station_geometry)

# =========================================================
# AQHI FROM 3-HOUR AVERAGES (official method)
# =========================================================
# Each gas is averaged over the last 3 hours (at least 2 of the 3 needed), then put through the formula.
# Same rule as build_training_dataset.py. The gas readings shown stay the 1-hour values.

avg3 = df.groupby("station")[["PM25", "NO2", "O3"]].transform(lambda c: c.rolling(3, min_periods=2).mean())
aqhi3 = (1000 / 10.4) * (np.exp(0.000871 * avg3["NO2"]) + np.exp(0.000537 * avg3["O3"])
                         + np.exp(0.000487 * avg3["PM25"]) - 3)
df["AQHI"] = aqhi3.round().clip(1, 10)
# The forecast model was trained on AQHI to one decimal (clipped 1-11), not whole numbers; it can't see a
# climb starting without the decimals (rescore 2026-12-22). The map still shows the whole number.
df["AQHI_dec"] = aqhi3.clip(1, 11).round(1)

# =========================================================
# LAGS
# =========================================================
# A gap of up to 3 hours is carried forward for the lags only; the reading shown is always a real one.

df["AQHI_held"] = df.groupby("station")["AQHI"].ffill(limit=3)
for h in [1, 2, 3, 6, 12, 24]:
    df[f"AQHI_lag{h}"] = df.groupby("station")["AQHI_held"].shift(h)
df["AQHI_dec_held"] = df.groupby("station")["AQHI_dec"].ffill(limit=3)
for h in [1, 2, 3, 6, 12, 24]:
    df[f"AQHI_dec_lag{h}"] = df.groupby("station")["AQHI_dec_held"].shift(h)

# =========================================================
# CHANGES
# =========================================================

df["AQHI_change_1h"] = df["AQHI"] - df["AQHI_lag1"]
df["AQHI_change_3h"] = df["AQHI"] - df["AQHI_lag3"]
df["AQHI_dec_change_1h"] = df["AQHI_dec"] - df["AQHI_dec_lag1"]
df["AQHI_dec_change_3h"] = df["AQHI_dec"] - df["AQHI_dec_lag3"]

# =========================================================
# TEMPORAL
# =========================================================

df["hour"] = df["datetime"].dt.hour
df["doy"]  = df["datetime"].dt.dayofyear

df["sin_hour"] = np.sin(2*np.pi*df["hour"]/24)
df["cos_hour"] = np.cos(2*np.pi*df["hour"]/24)

df["sin_doy"] = np.sin(2*np.pi*df["doy"]/365)
df["cos_doy"] = np.cos(2*np.pi*df["doy"]/365)

# =========================================================
# LATEST
# =========================================================
# Newest hour with a real AQHI. A station with no AQHI in the last MAX_AGE_HOURS is left off, by name.

all_stations = set(RAW_APIS)
df = df.dropna(subset=["AQHI"])
df = df[df["datetime"] >= now_utc - timedelta(hours=MAX_AGE_HOURS)]
df = df[df["geometry"].notna()]

latest = df.sort_values(["station", "datetime"]).groupby("station").tail(1).drop(columns=["AQHI_held", "AQHI_dec_held"])

for station in sorted(all_stations - set(latest["station"])):
    print(f"Skipping {station}; no AQHI in the last {MAX_AGE_HOURS} h")

print("\nLatest rows:", len(latest))

# =========================================================
# GUARD: DON'T PUBLISH AN EMPTY RESULT
# =========================================================
# Mirrors AB_AQHI_Forecast's validate_features(): if every station's data is
# too stale/incomplete to produce a feature row, fail loudly here rather
# than writing an empty geojson. run_sk_site_update.sh's `set -e` then stops
# before the git add/commit/push, so the last known-good current_map.geojson
# stays published instead of being overwritten with an empty FeatureCollection.
if len(latest) == 0:
    raise SystemExit(
        "No station has a complete current-conditions feature row "
        f"(no AQHI in the last {MAX_AGE_HOURS} h, or upstream fetch failure). "
        "Refusing to overwrite the published output."
    )

# =========================================================
# SAVE FEATURES
# =========================================================

latest.to_csv("data/current_features.csv", index=False)

# =========================================================
# BUILD GEOJSON
# =========================================================

features = []

for _, row in latest.iterrows():

    feature = {

        "type": "Feature",

        "geometry": row["geometry"],

        "properties": {

            "station": row["station"],

            "AQHI": row["AQHI"],

            "PM25": row["PM25"],
            "NO2": row["NO2"],
            "O3": row["O3"],

            "WS": row["WS"],
            "WD": row["WD"],
            "TEMP": row["TEMP"],
            "RH": row["RH"],

            "AQHI_lag1": row["AQHI_lag1"],
            "AQHI_lag2": row["AQHI_lag2"],
            "AQHI_lag3": row["AQHI_lag3"],
            "AQHI_lag6": row["AQHI_lag6"],

            "AQHI_change_1h": row["AQHI_change_1h"],
            "AQHI_change_3h": row["AQHI_change_3h"],

            "sin_hour": row["sin_hour"],
            "cos_hour": row["cos_hour"],
            "sin_doy": row["sin_doy"],
            "cos_doy": row["cos_doy"],

            "updated": row["datetime"].isoformat()
        }
    }

    features.append(feature)

# A missing value must be null: json.dump would write NaN, which browsers refuse to read.
for feature in features:
    p = feature["properties"]
    for k, v in p.items():
        if isinstance(v, float) and not math.isfinite(v):
            p[k] = None

geojson = {
    "type": "FeatureCollection",
    "features": features
}

OUTPUT.parent.mkdir(parents=True, exist_ok=True)

with open(OUTPUT, "w") as f:
    json.dump(geojson, f, allow_nan=False)

print("\nMap features:", len(features))
