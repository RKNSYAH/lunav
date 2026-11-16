"""Manifest-first GeoParquet queries in the original lunar projected CRS."""

from pyproj import CRS
from pyproj.exceptions import CRSError

from .config import DataAccessError
from .storage import RangeFile, catalog, read_json
from synchronization import serialized_lru

def intersects(a, b):
    return a[0] <= b[2] and a[2] >= b[0] and a[1] <= b[3] and a[3] >= b[1]


@serialized_lru(maxsize=1)
def index():
    spec = catalog()["geology"]
    value = read_json(spec["key"], etag=spec["etag"])
    try:
        crs = CRS.from_user_input(value["crs"])
        expected = CRS.from_proj4("+proj=eqc +lat_ts=0 +lon_0=0 +R=1737400 +units=m")
        if not crs.equals(expected, ignore_axis_order=True):
            raise ValueError("Unsupported lunar geological projection.")
        files = value["files"]
        if (value["schema_version"] != 1 or not value["complete"] or not files
            or sum(group["count"] for f in files for group in f["groups"]) != value["feature_count"]
            or any(len(f["groups"]) != f["row_groups"] for f in files)):
            raise ValueError("Incomplete spatial index.")
    except (KeyError, TypeError, ValueError, CRSError):
        raise DataAccessError("incomplete_index", "The geological spatial index is incomplete or incompatible.") from None
    return value


def definitions():
    value = index()
    return value["descriptions"], value["colors"]


def records(bounds):
    """Yield selected original features, in source order, preserving polygon holes.

    Only candidate objects and row groups are opened. Output is bounded by the
    regional window; the runtime never scans the raw archive.
    """
    import pyarrow.parquet as pq
    import pyarrow.compute as pc
    from shapely import from_wkb
    from shapely.geometry import mapping

    selected = []
    total_bytes = 0
    for file in index()["files"]:
        groups = [i for i, group in enumerate(file["groups"]) if intersects(group["bbox"], bounds)]
        if not groups:
            continue
        try:
            with RangeFile(file["key"], file["size"], file["etag"]) as source:
                parquet = pq.ParquetFile(source, pre_buffer=False)
                if parquet.num_row_groups != file["row_groups"]:
                    raise DataAccessError("incomplete_index", "Geological index does not match its data.")
                for group in groups:
                    if parquet.metadata.row_group(group).num_rows != file["groups"][group]["count"]:
                        raise DataAccessError("incomplete_index", "Geological row counts differ from the spatial index.")
                    table = parquet.read_row_group(
                        group, columns=["source_id", "FIRST_Unit", "geometry", "bbox"], use_threads=False,
                    )
                    xmin, ymin, xmax, ymax = (pc.struct_field(table["bbox"], name) for name in ("xmin", "ymin", "xmax", "ymax"))
                    if any(column.null_count for column in (xmin, ymin, xmax, ymax)):
                        raise DataAccessError("corrupt_data", "The geological dataset has missing bounding boxes.")
                    matches = pc.less_equal(xmin, bounds[2])
                    matches = pc.and_(matches, pc.greater_equal(xmax, bounds[0]))
                    matches = pc.and_(matches, pc.less_equal(ymin, bounds[3]))
                    matches = pc.and_(matches, pc.greater_equal(ymax, bounds[1]))
                    for record in table.filter(matches).drop(["bbox"]).to_pylist():
                        total_bytes += len(record["geometry"])
                        if total_bytes > 24 * 1024 * 1024:
                            raise DataAccessError("query_limit", "The geological query exceeds the geometry budget.")
                        selected.append(record)
        except DataAccessError:
            raise
        except (OSError, ValueError, KeyError):
            raise DataAccessError("corrupt_data", "The geological dataset could not be decoded.") from None
    for record in sorted(selected, key=lambda row: row["source_id"]):
        try:
            geometry = mapping(from_wkb(record["geometry"]))
        except Exception:
            raise DataAccessError("corrupt_data", "A geological feature has invalid geometry.") from None
        yield record["FIRST_Unit"], geometry
