from datetime import datetime, timedelta, timezone
from functools import lru_cache
from math import degrees, radians, sin, cos, sqrt, isfinite
from lamberthub import izzo2015
import launch_sites as ls
import spiceypy as spice
import numpy as np
import requests as req
import terrain
from pathlib import Path
from synchronization import spice_lock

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
    _moon_position_at.cache_clear()
    for kernel in KERNELS_TO_LOAD:
        kernel_path = KERNEL_DIR / kernel

        if not kernel_path.is_file():
            raise FileNotFoundError(
                f"SPICE kernel not found: {kernel_path}"
            )

        spice.furnsh(str(kernel_path))


@lru_cache(maxsize=16384)
def _moon_position_at(et):
    return spice.spkpos("MOON", et, "J2000", "NONE", "EARTH")[0]


def solve_lambert(earth_gm_km3_s2, departure_position_km, approach_j2000_km, tof_seconds):
    return izzo2015(earth_gm_km3_s2, departure_position_km, approach_j2000_km, tof_seconds)


def _minimum_tli_delta_v(mu, departure_position, parking_velocity, arrival_position):
    """Lower bound from two-body energy and the plane through both endpoints."""
    x1, y1, z1 = map(float, departure_position)
    x2, y2, z2 = map(float, arrival_position)
    vx, vy, vz = map(float, parking_velocity)
    r1_squared = x1 * x1 + y1 * y1 + z1 * z1
    r2_squared = x2 * x2 + y2 * y2 + z2 * z2
    nx, ny, nz = y1 * z2 - z1 * y2, z1 * x2 - x1 * z2, x1 * y2 - y1 * x2
    normal_squared = nx * nx + ny * ny + nz * nz
    if normal_squared <= 1e-24 * r1_squared * r2_squared:
        return 0.0

    normal_speed_squared = (vx * nx + vy * ny + vz * nz)**2 / normal_squared
    plane_speed = sqrt(max(0.0, vx * vx + vy * vy + vz * vz - normal_speed_squared))
    # Energy conservation requires v1² >= 2*mu*(1/r1 - 1/r2).
    minimum_speed = sqrt(max(0.0, 2 * mu * (1 / sqrt(r1_squared) - 1 / sqrt(r2_squared))))
    # Minimize the burn over all in-plane velocities at least this fast.
    return sqrt(normal_speed_squared + max(0.0, minimum_speed - plane_speed)**2)


def estimate_parking_insertion(
    liftoff_et, launch_fixed, launch_lon, earth_gm_km3_s2, *,
    ascent_seconds, altitude_km, heading_deg, rotation=None,
):
    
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

    if rotation is None:
        rotation = spice.pxform("IAU_EARTH", "J2000", insertion_et)
    position_km = rotation @ (orbit_radius * up)
    velocity_km_s = rotation @ (circular_speed_km_s * tangent)

    return insertion_et, np.concatenate((position_km, velocity_km_s))


def sample_launch_sequence(liftoff_et, launch_fixed, insertion_et, insertion_state, coast_seconds, earth_gm_km3_s2):
    """Return J2000 (ET, state) samples from liftoff up to, but excluding, TLI.

    Ascent is schematic: rise above the rotating pad, then assume an impulsive
    parking-orbit insertion. Coast uses the same two-body orbit as the search.
    Positions are km and velocities are km/s.
    """
    ascent_seconds = insertion_et - liftoff_et
    insertion_fixed = spice.pxform("J2000", "IAU_EARTH", insertion_et) @ insertion_state[:3]
    rise = insertion_fixed - launch_fixed
    samples = []

    # ponytail: radial ascent is only a visual estimate; replace with powered flight dynamics when needed.
    for elapsed in np.linspace(0, ascent_seconds, int(np.ceil(ascent_seconds / 30)) + 1)[:-1]:
        fraction = elapsed / ascent_seconds
        height_fraction = fraction**2 * (3 - 2 * fraction)
        rise_speed = 6 * fraction * (1 - fraction) / ascent_seconds
        fixed_state = np.concatenate((launch_fixed + height_fraction * rise, rise_speed * rise))
        et = float(liftoff_et + elapsed)
        state = spice.sxform("IAU_EARTH", "J2000", et) @ fixed_state
        samples.append((et, state.tolist()))

    for elapsed in np.arange(0, coast_seconds, 30):
        state = spice.prop2b(earth_gm_km3_s2, insertion_state, float(elapsed))
        samples.append((float(insertion_et + elapsed), state.tolist()))

    return samples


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

def flight_search_start():
    now = datetime.now(timezone.utc)
    start = now.replace(minute=(now.minute // 30) * 30, second=0, microsecond=0)
    return start + timedelta(minutes=30) if start < now else start


def find_flight_opportunities(
    launch_site_id, landing_site, mission_profile, *, diagnostics=None,
    start_utc=None, feasible_only=False,
):
    """Find transfer candidates from the selected Earth pad to a lunar site.

    Args:
        launch_site_id: ID of the selected Earth launchpad.
        landing_site: Lunar (latitude, longitude) in degrees.
        mission_profile: Mission parameters, including the search horizon,
            launch headings in degrees clockwise from north, transfer durations,
            and feasibility constraints. Headings default to due east (90 degrees).
        diagnostics: Optional dict populated with counts by first rejection reason.
            Proven delta-v lower bounds are rejected before attempting Lambert.
        start_utc: Optional fixed UTC search start; defaults to the next half hour.
        feasible_only: Skip rejected trajectories while retaining rejection counts.

    Returns:
        A flat list with one entry per (liftoff, heading, coast, duration)
        combination passing the TLI limit (only feasible entries if feasible_only),
        ordered by liftoff time. Each entry holds the liftoff
        and arrival times as UTC ISO strings, the parking-orbit coast in
        seconds, heading in degrees, transfer duration in hours, TLI delta-v
        in km/s, feasibility flag, and Earth-centred J2000 trajectory in km and km/s.
        Trajectories include schematic ascent, parking coast, and lunar transfer;
        duration_hours describes only the transfer from TLI to lunar approach.
    """

    headings = tuple(float(value) for value in mission_profile.get("launch", {}).get("headings_deg", [90]))
    if not headings or any(not isfinite(value) or not 0 <= value < 360 for value in headings):
        raise ValueError("Launch headings must be a non-empty list of finite degrees in [0, 360).")

    _, earth_radii = spice.bodvrd("EARTH", "RADII", 3)
    _, moon_radii = spice.bodvrd("MOON", "RADII", 3)

    launch_lat, launch_lon = retrieve_launch_site_coordinates(launch_site_id)
    landing_lat, landing_lon = landing_site
    f = (earth_radii[0] - earth_radii[2]) / earth_radii[0]  # Flattening factor

    # Calculate the launch site position in the Earth-fixed frame
    launch_site = spice.georec(radians(launch_lon), radians(launch_lat), 0.0, earth_radii[0], f)
    landing_site_km = spice.latrec(moon_radii[0], radians(landing_lon), radians(landing_lat))

    grid_start = start_utc if start_utc is not None else flight_search_start()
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
    counts = dict.fromkeys((
        "attempted", "lambert_failed", "delta_v_exceeded",
        "outbound_arrival", "moon_collision", "feasible",
    ), 0)

    for offset_seconds in range(0, horizon_seconds + 1, step_seconds):
        liftoff_et = now_et + offset_seconds
        insertion_rotation = spice.pxform("IAU_EARTH", "J2000", liftoff_et + 300)
        zero_coast_solutions = {}

        for heading_deg in headings:
            insertion_et, insertion_state = estimate_parking_insertion(
                liftoff_et,
                launch_site,
                launch_lon,
                gm_earth_km3_s2,
                ascent_seconds=300,
                altitude_km=200,
                heading_deg=heading_deg,
                rotation=insertion_rotation,
            )

            for coast_seconds in (0, 900, 1800, 2700):
                launch_sequence = None
                tli_et = insertion_et + coast_seconds
                state_at_tli = spice.prop2b(gm_earth_km3_s2, insertion_state, coast_seconds)

                departure_position = state_at_tli[:3]
                departure_velocity = state_at_tli[3:]

                for duration_hours in mission_profile["transfer"]["duration_hours"]:
                    counts["attempted"] += 1
                    tof_seconds = duration_hours * 3600
                    arrival_et = tli_et + tof_seconds

                    cached = approach_cache.get(arrival_et)
                    if cached is None:
                        moon_state, _ = spice.spkezr("MOON", arrival_et, "J2000", "NONE", "EARTH")
                        rotation = spice.pxform("MOON_ME", "J2000", arrival_et)
                        cached = (moon_state, moon_state[:3] + rotation @ approach_moon_km)
                        approach_cache[arrival_et] = cached

                    moon_state, approach_moon_frame = cached

                    # Keep 1 mm/s slack at the limit for floating-point roundoff.
                    if _minimum_tli_delta_v(
                        gm_earth_km3_s2, departure_position, departure_velocity,
                        approach_moon_frame,
                    ) > max_tli_delta_v + 1e-6:
                        counts["delta_v_exceeded"] += 1
                        continue

                    if coast_seconds == 0 and duration_hours in zero_coast_solutions:
                        v_departure, v_arrival = zero_coast_solutions[duration_hours]
                    else:
                        try:
                            v_departure, v_arrival = solve_lambert(
                                gm_earth_km3_s2, departure_position, approach_moon_frame, tof_seconds
                            )
                        except ValueError:
                            counts["lambert_failed"] += 1
                            continue
                        if coast_seconds == 0:
                            zero_coast_solutions[duration_hours] = (v_departure, v_arrival)

                    if v_arrival is None or v_departure is None:
                        counts["lambert_failed"] += 1
                        continue

                    tli_delta_v = float(np.linalg.norm(v_departure - departure_velocity))
                    if tli_delta_v > max_tli_delta_v:
                        counts["delta_v_exceeded"] += 1
                        continue

                    # Moon relative arrival velocity
                    v_arrival_rel = v_arrival - moon_state[3:]
                    r_rel = approach_moon_frame - moon_state[:3]
                    v_inf = float(np.linalg.norm(v_arrival_rel))
                    inbound = float(np.dot(r_rel, v_arrival_rel)) < 0.0

                    if feasible_only and not inbound:
                        counts["outbound_arrival"] += 1
                        continue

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
                        moon_position = _moon_position_at(float(tli_et + elapsed_seconds))
                        min_moon_distance_km = min(min_moon_distance_km, float(np.linalg.norm(state[:3] - moon_position)))
                        if feasible_only and min_moon_distance_km < moon_radii[0]:
                            break

                    # SPICE radii are NumPy scalars; response flags must be Python bools.
                    moon_collision = bool(min_moon_distance_km < moon_radii[0])
                    feasibility = "feasible" if inbound and not moon_collision else "infeasible"
                    if not inbound:
                        counts["outbound_arrival"] += 1
                    elif moon_collision:
                        counts["moon_collision"] += 1
                    else:
                        counts["feasible"] += 1

                    if feasible_only and feasibility != "feasible":
                        continue
                    if launch_sequence is None:
                        launch_sequence = sample_launch_sequence(
                            liftoff_et, launch_site, insertion_et, insertion_state,
                            coast_seconds, gm_earth_km3_s2,
                        )

                    opportunities.append({
                        "liftoff_utc": spice.et2utc(liftoff_et, "ISOC", 1),
                        "parking_insertion_utc": spice.et2utc(insertion_et, "ISOC", 1),
                        "tli_utc": spice.et2utc(tli_et, "ISOC", 1),
                        "arrival_utc": spice.et2utc(arrival_et, "ISOC", 1),
                        "ascent_model": "schematic_radial",
                        "ascent_seconds": float(insertion_et - liftoff_et),
                        "heading_deg": heading_deg,
                        "coast_seconds": coast_seconds,
                        "duration_hours": duration_hours,
                        "tli_delta_v": tli_delta_v,
                        "arrival_v_inf_km_s": v_inf,
                        "periapsis_altitude_km": periapsis_altitude_km,
                        "moon_collision": moon_collision,
                        "feasibility": feasibility,
                        "trajectory": [
                            (et, state.copy()) for et, state in launch_sequence
                        ] + trajectory_points
                    })

    if diagnostics is not None:
        diagnostics.update(counts)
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

    # Only SPICE calls share this lock. Terrain sampling above and horizon
    # calculations below may run concurrently for independent landing sites.
    with spice_lock:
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

# if __name__ == "__main__":
#     initialize_spice_kernels()

#     test_opportunity = {
#         "launch_site_id": "CCAFS_LC40",
#         "landing_site": [36.86926548497088, 129.00395064036613]
#     }

#     mission_profile = {
#         "search": {
#             "days": 30,
#             "step_minutes": 30,
#         },
#         "transfer": {
#             "duration_hours": [72, 84, 96],
#             "approach_altitude_km": 100,
#         },
#     }
#     opportunities = find_flight_opportunities(
#         test_opportunity["launch_site_id"], 
#         test_opportunity["landing_site"],
#         mission_profile
#     )

#     feasible = [op for op in opportunities if op["feasibility"] == "feasible"]

#     print(f"Found {len(feasible)} feasible flight opportunities.")
#     print(f"Found {opportunities} flight opportunities.")
