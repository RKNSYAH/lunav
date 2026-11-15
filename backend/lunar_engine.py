from datetime import datetime, timedelta, timezone
from math import degrees, radians, sin, cos, sqrt, isfinite
from lamberthub import izzo2015
import launch_sites as ls
import spiceypy as spice
import numpy as np
import requests as req
import terrain
from pathlib import Path

KERNEL_DIR = Path(__file__).resolve().parent / "kernel"
KERNELS_TO_LOAD = [
    "lsk/naif0012.tls",
    "pck/pck00011.tpc",
    "pck/gm_de440.tpc",
    "fk/moon_de440_250416.tf",
    "pck/moon_pa_de440_200625.bpc",
    "spk/de440s.bsp",
]

def initialize_spice_kernels():
    """Load SPICE kernels for lunar navigation calculations."""
    for kernel in KERNELS_TO_LOAD:
        kernel_path = KERNEL_DIR / kernel

        if not kernel_path.is_file():
            raise FileNotFoundError(
                f"SPICE kernel not found: {kernel_path}"
            )

        spice.furnsh(str(kernel_path))

def solve_lambert(earth_gm_km3_s2, departure_position_km, approach_j2000_km, tof_seconds):
    return izzo2015(earth_gm_km3_s2, departure_position_km, approach_j2000_km, tof_seconds)


def estimate_parking_insertion(liftoff_et, launch_fixed, launch_lon, earth_gm_km3_s2, *, ascent_seconds, altitude_km, heading_deg):
    
    insertion_et = liftoff_et + ascent_seconds
    # Calculate the position of the launch site in J2000 frame at liftoff

    pad_radius = np.linalg.norm(launch_fixed)
    up = launch_fixed / pad_radius

    orbit_radius = altitude_km + pad_radius

    lon = radians(launch_lon)
    east = np.array([-sin(lon), cos(lon), 0.0])
    north = np.cross(up, east)

    heading_rad = radians(heading_deg)
    tangent = cos(heading_rad) * north + sin(heading_rad) * east
    circular_speed_km_s = sqrt(earth_gm_km3_s2 / orbit_radius)

    rotation = spice.pxform("IAU_EARTH", "J2000", insertion_et)
    position_km = rotation @ (orbit_radius * up)
    velocity_km_s = rotation @ (circular_speed_km_s * tangent)

    return insertion_et, np.concatenate((position_km, velocity_km_s))


def retrieve_launch_site_coordinates(launch_site_id):
    """Retrieve the latitude and longitude of a launch site based on its ID.

    Args:
        launch_site_id: The identifier for the launch site.
    :return:
        A tuple containing the latitude and longitude of the launch site in degrees.
    """
    launch_site = ls.launch_sites.get(launch_site_id)
    if launch_site is None:
        raise ValueError(f"Launch site ID '{launch_site_id}' not found.")
    
    return launch_site["latitude"], launch_site["longitude"]

def find_flight_opportunities(launch_site_id, landing_site, mission_profile):
    """Find feasible launch windows from the selected Earth pad to a lunar site.

    Args:
        launch_site_id: ID of the selected Earth launchpad.
        landing_site: Lunar (latitude, longitude) in degrees.
        mission_profile: Mission parameters, including the search horizon,
            candidate flight durations, and feasibility constraints.

    Returns:
        A flat list with one entry per feasible (liftoff, coast, duration)
        combination, ordered by liftoff time. Each entry holds the liftoff
        and arrival times as UTC ISO strings, the parking-orbit coast in
        seconds, the transfer duration in hours, and the TLI delta-v in km/s.
        Returns an empty list if no combination passes within the search horizon.
    """

    _, earth_radii = spice.bodvrd("EARTH", "RADII", 3)
    _, moon_radii = spice.bodvrd("MOON", "RADII", 3)

    launch_lat, launch_lon = retrieve_launch_site_coordinates(launch_site_id)
    landing_lat, landing_lon = landing_site
    f = (earth_radii[0] - earth_radii[2]) / earth_radii[0]  # Flattening factor

    # Calculate the launch site position in the Earth-fixed frame
    launch_site = spice.georec(radians(launch_lon), radians(launch_lat), 0.0, earth_radii[0], f)
    landing_site_km = spice.latrec(moon_radii[0], radians(landing_lon), radians(landing_lat))

    now = datetime.now(timezone.utc)
    grid_start = now.replace(minute=(now.minute // 30) * 30, second=0, microsecond=0)
    if grid_start < now:
        grid_start += timedelta(minutes=30)
    
    now_et = spice.str2et(grid_start.strftime("%Y-%m-%d %H:%M:%S UTC"))

    search = mission_profile["search"]
    horizon_seconds = search["days"] * 24 * 3600
    step_seconds = search["step_minutes"] * 60
    approach_altitude_km = mission_profile["transfer"]["approach_altitude_km"]
    max_tli_delta_v = mission_profile.get("max_tli_delta_v", 3.2)
    
    site_radius = np.linalg.norm(landing_site_km)
    site_up = landing_site_km / site_radius
    approach_moon_km = landing_site_km + approach_altitude_km * site_up

    gm_earth_km3_s2 = spice.bodvrd("EARTH", "GM", 1)[1][0]
    gm_moon_km3_s2 = spice.bodvrd("MOON", "GM", 1)[1][0]

    approach_cache = {}
    opportunities = []

    for offset_seconds in range(0, horizon_seconds + 1, step_seconds):
        liftoff_et = now_et + offset_seconds

        insertion_et, insertion_state = estimate_parking_insertion(
            liftoff_et,
            launch_site,
            launch_lon,
            gm_earth_km3_s2,
            ascent_seconds=300,
            altitude_km=200,
            heading_deg=90.0
        )

        for coast_seconds in (0, 900, 1800, 2700):
            tli_et = insertion_et + coast_seconds
            state_at_tli = spice.prop2b(gm_earth_km3_s2, insertion_state, coast_seconds)

            departure_position = state_at_tli[:3]
            departure_velocity = state_at_tli[3:]

            for duration_hours in mission_profile["transfer"]["duration_hours"]:
                tof_seconds = duration_hours * 3600
                arrival_et = tli_et + tof_seconds

                cached = approach_cache.get(arrival_et)
                if cached is None:
                    moon_state, _ = spice.spkezr("MOON", arrival_et, "J2000", "NONE", "EARTH")
                    rotation = spice.pxform("MOON_ME", "J2000", arrival_et)
                    cached = (moon_state, moon_state[:3] + rotation @ approach_moon_km)
                    approach_cache[arrival_et] = cached

                moon_state, approach_moon_frame = cached

                try:
                    v_departure, v_arrival = solve_lambert(gm_earth_km3_s2, departure_position, approach_moon_frame, tof_seconds)
                except (ValueError, RuntimeError):
                    # No usable Lambert solution (180 degree transfer or non-convergence)
                    continue

                tli_delta_v = float(np.linalg.norm(v_departure - departure_velocity))
                if tli_delta_v > max_tli_delta_v:
                    continue

                # Moon relative arrival velocity
                v_arrival_rel = v_arrival - moon_state[3:]
                r_rel = approach_moon_frame - moon_state[:3]
                v_inf = float(np.linalg.norm(v_arrival_rel))
                inbound = float(np.dot(r_rel, v_arrival_rel)) < 0.0

                b = np.linalg.norm(np.cross(r_rel, v_arrival_rel)) / v_inf
                a = gm_moon_km3_s2 / v_inf**2
                periapsis_altitude_km = float(sqrt(a * a + b * b) - a - moon_radii[0])


                transfer_state = np.concatenate((departure_position, v_departure))
                trajectory_points = []
                min_moon_distance_km = float("inf")

                sample_step_seconds = 10 * 60
                sample_count = np.ceil(tof_seconds / sample_step_seconds) + 1
                for elapsed_seconds in np.linspace(0, tof_seconds, int(sample_count)):
                    state = spice.prop2b(gm_earth_km3_s2, transfer_state, elapsed_seconds)
                    trajectory_points.append((tli_et + elapsed_seconds, state.tolist()))
                    moon_position, _ = spice.spkpos("MOON", tli_et + elapsed_seconds, "J2000", "NONE", "EARTH")
                    min_moon_distance_km = min(min_moon_distance_km, float(np.linalg.norm(state[:3] - moon_position)))

                moon_collision = min_moon_distance_km < moon_radii[0]
                feasibility = "feasible" if inbound and not moon_collision else "infeasible"

                opportunities.append({
                    "liftoff_utc": spice.et2utc(liftoff_et, "ISOC", 1),
                    "arrival_utc": spice.et2utc(arrival_et, "ISOC", 1),
                    "coast_seconds": coast_seconds,
                    "duration_hours": duration_hours,
                    "tli_delta_v": tli_delta_v,
                    "arrival_v_inf_km_s": v_inf,
                    "periapsis_altitude_km": periapsis_altitude_km,
                    "moon_collision": moon_collision,
                    "feasibility": feasibility,
                    "trajectory": trajectory_points
                })

    return opportunities

def get_flight_trajectory(spacecraft_id, et):
    """Return the position and velocity of a spacecraft at a given ephemeris time.

    Args:
        spacecraft_id: The NAIF ID of the spacecraft.
        et: The ephemeris time in seconds past J2000.
    
    :return:
        A list containing the position (x, y, z) in kilometers and velocity (vx, vy, vz) in kilometers per second.
    """

    trajectory = []

    for time in et:
        # Get the state vector (position and velocity) of the spacecraft relative to Earth
        state_vector, _ = spice.spkezr(str(spacecraft_id), time, "J2000", "NONE", "EARTH")
        trajectory.append((time, state_vector.tolist()))

    return trajectory

def site_angle(target, et, lat, long, height=0.0) -> tuple:
    """
    Calculate the elevation angle and azimuth angle of a target body (e.g., the Moon) 
    as seen from a specific site on the Moon's surface.

    :param target: The name of the target body (e.g., "EARTH").
    :param et: The ephemeris time (ET) at which to calculate the elevation angle
    :param lat: The latitude of the site in degrees.
    :param long: The longitude of the site in degrees.
    :param height: The height of the site above the Moon's surface in meters (default is 0.0).

    :return:
    - The elevation angle in degrees.
    - The azimuth angle in degrees.
    """

    lat, lon = radians(lat), radians(long)
    _, radii = spice.bodvrd("MOON", "RADII", 3)
    re = radii[0]  # Equatorial radius of the Moon
    f = (radii[0] - radii[2]) / radii[0]  # Flattening factor
    site = spice.georec(lon, lat, height / 1000.0, re, f) # mean radius of the moon into account for height above the surface

    out, _ = spice.azlcpo(
        "ELLIPSOID", target, et, "NONE",
        False, True, site, "MOON", "MOON_ME" 
    )

    azimuth = degrees(out[1]) % 360.0
    elevation = degrees(out[2])
    return azimuth, elevation


def _check_body_visibility(
    target, et, lat, lon, observer_height_m=0.0, *, max_distance_m=terrain.MAX_DISTANCE_M
):
    """Check if a target is visible from a site on the Moon's surface.

    Args:
        target: The name of the target body (e.g., "EARTH").
        et: The ephemeris time in seconds past J2000.
        lat: The latitude of the site in degrees.
        lon: The longitude of the site in degrees.
        observer_height_m: The height above the local terrain in meters.
        max_distance_m: The terrain search distance in meters.

    Returns:
        Target angles and visibility of its centre within the search distance.
        Visibility is None if the DEM does not provide enough terrain data.
        Partial body discs, eclipses and surface irradiance are not included.
    """
    terrain.validate_observer(lat, lon, observer_height_m, max_distance_m)
    if not isfinite(et):
        raise ValueError("Ephemeris time must be finite.")
    dem = terrain.get_terrain()
    ground = dem.elevation_at(lat, lon)
    observation = {
        "target": target,
        "azimuth_deg": None,
        "elevation_deg": None,
        "ground_elevation_m": ground,
        "observer_height_m": observer_height_m,
    }
    if ground is None:
        return {
            **observation,
            "visible": None,
            "horizon_elevation_deg": None,
            "coverage_complete": False,
            "covered_distance_m": 0.0,
            "max_distance_m": max_distance_m,
            "reason": "observer_elevation_unavailable",
        }

    # Check that SPICE and the DEM use the same Moon radius
    _, radii = spice.bodvrd("MOON", "RADII", 3)
    if not np.allclose(np.asarray(radii) * 1000.0, dem.radius_m, rtol=0, atol=0.001):
        raise terrain.TerrainDataError("SPICE lunar radii do not match the DEM reference sphere.")
    azimuth, elevation = site_angle(
        target, et, lat, lon, height=ground + observer_height_m
    )
    return {
        **observation,
        "azimuth_deg": azimuth,
        "elevation_deg": elevation,
        **dem.check_visibility(
            lat, lon, azimuth, elevation, observer_height_m,
            max_distance_m=max_distance_m,
        ),
    }


def check_earth_visibility(
    et, lat, lon, observer_height_m=0.0, *, max_distance_m=terrain.MAX_DISTANCE_M
):
    """Check Earth's centre against the local lunar terrain horizon."""
    return _check_body_visibility(
        "EARTH", et, lat, lon, observer_height_m, max_distance_m=max_distance_m
    )


def check_sunlight(
    et, lat, lon, observer_height_m=0.0, *, max_distance_m=terrain.MAX_DISTANCE_M
):
    """Check direct Sun-centre visibility, not irradiance or partial-disc light."""
    return _check_body_visibility(
        "SUN", et, lat, lon, observer_height_m, max_distance_m=max_distance_m
    )


def validate_site_angles(azimuth, elevation, et, lat, lon):
    """
    Validate the calculated landing site against jpl horizons data.

    :param azimuth: The azimuth angle in degrees.
    :param elevation: The elevation angle in degrees.
    :param et: The ephemeris time (ET) at which to validate the landing site.
    :param lat: The latitude of the landing site in degrees.
    :param lon: The longitude of the landing site in degrees.

    :return:
        A boolean indicating whether the landing site is valid (True) or not (False).
    """

    error_margin = 0.01  # degrees

    utc_time = spice.et2utc(et, "ISOC", 1)
    utc_stop = spice.et2utc(et + 3600, "ISOC", 1)
    params = {
        "format": "json",
        "MAKE_EPHEM": "'YES'",
        "EPHEM_TYPE": "'OBSERVER'",
        "COMMAND": "'399'",            # Earth
        "CENTER": "'coord@301'",       # Lunar surface
        "COORD_TYPE": "'GEODETIC'",
        "SITE_COORD": f"'{lon},{lat},0'",
        "START_TIME": f"'{utc_time}'",
        "STOP_TIME": f"'{utc_stop}'",
        "STEP_SIZE": "'1h'",
        "QUANTITIES": "'4'",
        "CSV_FORMAT": "'YES'",
        "OBJ_DATA": "'NO'"
    }

    url = "https://ssd.jpl.nasa.gov/api/horizons.api"

    res = req.get(url, params, timeout=30)
    data = res.json()['result']

    if "$$SOE" not in data or "$$EOE" not in data:
        raise ValueError(data)

    table = data.split("$$SOE")[1].split("$$EOE")[0]
    for line in table.splitlines():
        if line.strip() == "":
            continue
        parts = line.split(",")
        jpl_az = float(parts[3])
        jpl_el = float(parts[4])
        break  # Only take the first sample for validation

    az_error = abs((jpl_az - azimuth + 180) % 360 - 180)
    el_error = abs(jpl_el - elevation)

    return az_error <= error_margin and el_error <= error_margin


def get_moon_orientation(et):
    """Return 721 hourly Moon orientation samples over 30 days.

    Args:
        et: Starting ephemeris time in seconds past J2000.

    Returns:
        A list of (sample_et, rotation_matrix) pairs. Each 3x3 matrix
        transforms vectors from the Moon-fixed MOON_ME frame to J2000.
        Both the start and end times are included.
    """
    rotations = []

    for time in range(30 * 24 + 1):
        et_day = et + time * 3600
        # Get the transformation matrix from MOON to J2000 frame
        moon_orientation = spice.pxform("MOON_ME", "J2000", et_day)
        rotations.append((spice.et2utc(et_day, "ISOC", 1), moon_orientation.tolist()))

    return rotations

def get_moon_positions(et):
    """Return 721 hourly Moon position samples over 30 days.

    Args:
        et: Starting ephemeris time in seconds past J2000.

    Returns:
        A list of (sample_et, position_km) pairs. Each position is
        the Moon's centre relative to Earth's centre, expressed in J2000.
        Both the start and end times are included.
    """
    positions = []
    # 721 Coordinates of the Moon relative to an observer on Earth for the next 30 days
    for time in range(30 * 24 + 1):
        et_day = et + time * 3600
        moon_coord, _ = spice.spkpos("MOON", et_day, "J2000", "NONE", "EARTH")
        positions.append((spice.et2utc(et_day, "ISOC", 1), moon_coord.tolist()))

    return positions

