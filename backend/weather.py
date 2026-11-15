"""Surface-weather advisories, independent of orbital feasibility."""

import csv
import io
import os
from datetime import datetime, timezone
from math import isclose, isfinite
from dotenv import load_dotenv

import requests


BASE_URL = "https://api.meteomatics.com"
MODEL = "ecmwf-ifs"
PARAMETERS = {
    "wind_speed_10m:ms": "wind_m_s",
    "wind_gusts_10m_1h:ms": "gust_m_s",
    "precip_1h:mm": "precip_mm_1h",
    "t_2m:C": "temperature_c",
}
LIMITS = {
    "wind_m_s": ("LAUNCH_WEATHER_MAX_WIND_M_S", "Wind", "m/s"),
    "gust_m_s": ("LAUNCH_WEATHER_MAX_GUST_M_S", "Gusts (1h)", "m/s"),
    "precip_mm_1h": ("LAUNCH_WEATHER_MAX_PRECIP_MM_1H", "Precipitation (1h)", "mm"),
}


def utc(value):
    date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return date.replace(tzinfo=timezone.utc) if date.tzinfo is None else date.astimezone(timezone.utc)


def advisory(readings, limits):
    if limits is None:
        return "not_assessed", ["Weather risk limits are not configured for this vehicle/site."]
    reasons = [
        f"{LIMITS[key][1]} {readings[key]:g} {LIMITS[key][2]} exceeds configured limit "
        f"{limit:g} {LIMITS[key][2]}."
        for key, limit in limits.items()
        if readings[key] is not None and readings[key] > limit
    ]
    if reasons:
        return "delay_risk", reasons
    if any(value is None for value in readings.values()):
        return "not_assessed", ["Forecast is incomplete; weather risk cannot be assessed."]
    return "within_limits", ["Wind, gusts and precipitation are within configured surface limits."]


def get_launch_weather(liftoff_times, latitude, longitude):
    """Batch unique UTC liftoffs; provider/config failures never remove flights."""
    results = {
        time: {
            "status": "not_assessed",
            "reasons": ["Meteomatics credentials are not configured on the backend."],
            "readings": dict.fromkeys(PARAMETERS.values()),
            "fetched_at": None,
        }
        for time in dict.fromkeys(liftoff_times)
    }
    load_dotenv()
    username = os.getenv("METEOMATICS_USERNAME")
    password = os.getenv("METEOMATICS_PASSWORD")

    print(username, password)
    if not results or not username or not password:
        return results

    try:
        limits = {key: float(os.environ[env]) for key, (env, _, _) in LIMITS.items()}
        if any(not isfinite(value) or value < 0 for value in limits.values()):
            limits = None
    except (KeyError, ValueError):
        limits = None

    for result in results.values():
        result["reasons"] = ["Weather service unavailable. Search again to retry."]

    try:
        with requests.Session() as session:
            session.auth = (username, password)
            response = session.get(
                f"{BASE_URL}/get_time_range",
                params={"source": MODEL, "parameters": ",".join(PARAMETERS)},
                timeout=(3, 10),
            )
            response.raise_for_status()
            ranges = {
                row["parameter"]: (utc(row["min_date"]), utc(row["max_date"]))
                for row in csv.DictReader(io.StringIO(response.text), delimiter=";")
            }
            start = max(ranges[param][0] for param in PARAMETERS)
            stop = min(ranges[param][1] for param in PARAMETERS)
            times = []
            for time, result in results.items():
                date = utc(time)
                if start <= date <= stop:
                    times.append((time, date))
                else:
                    result["reasons"] = ["Forecast not available for this departure time."]

            # Keep URLs bounded and reuse a liftoff's forecast across transfer variants.
            for offset in range(0, len(times), 48):
                batch = times[offset:offset + 48]
                dates = ",".join(date.isoformat().replace("+00:00", "Z") for _, date in batch)
                response = session.get(
                    f"{BASE_URL}/{dates}/{','.join(PARAMETERS)}/{latitude},{longitude}/json",
                    params={"source": MODEL},
                    timeout=(3, 10),
                )
                response.raise_for_status()
                payload = response.json()
                if payload["status"] != "OK":
                    raise ValueError("Weather response unsuccessful")
                readings = {date: dict.fromkeys(PARAMETERS.values()) for _, date in batch}
                for parameter in payload["data"]:
                    key = PARAMETERS.get(parameter["parameter"])
                    if key is None:
                        continue
                    coordinates = parameter["coordinates"]
                    if (
                        len(coordinates) != 1
                        or not isclose(coordinates[0]["lat"], latitude, abs_tol=0.0001)
                        or not isclose(coordinates[0]["lon"], longitude, abs_tol=0.0001)
                    ):
                        raise ValueError("Expected one launch location")
                    for sample in coordinates[0]["dates"]:
                        date, value = utc(sample["date"]), sample["value"]
                        if (
                            date in readings and type(value) in (int, float) and isfinite(value)
                            and value not in (-999, -888, -777, -666)
                            and (key == "temperature_c" or value >= 0)
                        ):
                            readings[date][key] = value
                fetched_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
                for time, date in batch:
                    status, reasons = advisory(readings[date], limits)
                    results[time] = {
                        "status": status, "reasons": reasons,
                        "readings": readings[date], "fetched_at": fetched_at,
                    }
    except (
        requests.RequestException, ValueError, KeyError, TypeError,
        AttributeError, IndexError, OverflowError,
    ):
        # Do not return provider errors: they can contain account details or request URLs.
        pass
    return results


if __name__ == "__main__":
    latitude, longitude = 28.5721, -80.6480  # Kennedy Space Center

    liftoff_utc = "2024-06-01T12:00:00Z"

    weather = get_launch_weather([liftoff_utc], latitude, longitude)