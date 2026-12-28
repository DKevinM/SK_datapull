#!/usr/bin/env python3
"""Write "forecast unavailable" versions of the SK 3-hour forecast files (Kevin 2026-12-28).

Same idea as Alberta's (AB_AQHI_Forecast/scripts/publish_forecast_unavailable.py, 2026-12-26):
when the forecast can't be made from current readings, publish empty files that say so, rather
than leave an old forecast up or make one from frozen readings. SK_Air_Map shows a note.

  publish_forecast_unavailable_sk.py DATA_DIR "reason"

Standard library only, so it still runs if the grid script itself is broken.
"""
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

FORECAST_GEOJSON = ("sk_forecast_3h_blend.geojson", "regina_forecast_3h_blend.geojson")
DEBUG_CSV = "station_forecast_3h_debug.csv"
DEBUG_COLS = ["station", "lat", "lon", "datetime", "forecast_valid_utc", "reading_age_h",
              "AQHI", "AQHI_dec", "aqhi_forecast", "forecast_method", "generated_utc"]


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def publish(data_dir, reason):
    data_dir = Path(data_dir)
    now = _now()
    for name in FORECAST_GEOJSON:
        p = data_dir / name
        since = now
        try:
            old = json.loads(p.read_text())
            if old.get("unavailable") and old.get("since_utc"):
                since = old["since_utc"]            # keep the time of the first failure
        except Exception:
            pass
        p.write_text(json.dumps({"type": "FeatureCollection", "unavailable": True, "reason": reason,
                                 "since_utc": since, "checked_utc": now, "generated_utc": now,
                                 "features": []}, separators=(",", ":")))
    with (data_dir / DEBUG_CSV).open("w", newline="") as f:
        csv.writer(f).writerow(DEBUG_COLS)
    print(f"SK forecast marked unavailable: {reason}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("usage: publish_forecast_unavailable_sk.py DATA_DIR reason")
    publish(sys.argv[1], sys.argv[2])
