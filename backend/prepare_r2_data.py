"""One-time/offline indexing of existing R2 objects. Never run on a web dyno.

Run from the repository root:
  uv run --group preprocessing python backend/prepare_r2_data.py --env-file backend/.env --publish

Writes derived, versioned objects, then atomically publishes catalog/active.json.
Source objects are never deleted or rewritten. Downloads are preprocessing only.
"""

import argparse
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pyproj import CRS
import rasterio
from rasterio.shutil import copy as raster_copy
from rasterio.transform import from_origin
from shapely import from_wkb
from shapely.geometry import mapping

from data_access.config import BASE, settings
from data_access.storage import client, open_raster, put_json, read_bytes, request

RAW = "raw/geology/Unified_Geologic_Map_of_the_Moon_GIS/Lunar_GIS/"
CONVERTER = "indexed-v1"


def inventory(prefix):
    return [
        obj for page in client().get_paginator("list_objects_v2").paginate(
            Bucket=settings().bucket, Prefix=prefix,
        ) for obj in page.get("Contents", [])
    ]


def upload(path, key, content_type="application/octet-stream"):
    client().upload_file(str(path), settings().bucket, key,
                         ExtraArgs={"ContentType": content_type})
    info = request("head_object", Key=key)
    return {"key": key, "size": info["ContentLength"], "etag": info["ETag"],
            "sha256": sha256(path.read_bytes()).hexdigest()}


def download(obj, target):
    """Streaming, checksum-validated local preprocessing cache."""
    digest = target.with_suffix(target.suffix + ".etag")
    if target.exists() and digest.exists() and digest.read_text() == obj["ETag"]:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    response = request("get_object", Key=obj["Key"], IfMatch=obj["ETag"])
    body = response["Body"]
    with body, target.open("wb") as out:
        for chunk in body.iter_chunks(chunk_size=1024 * 1024):
            out.write(chunk)
    if target.stat().st_size != obj["Size"]:
        raise ValueError("Incomplete preprocessing download.")
    digest.write_text(obj["ETag"])


def prepare(output, publish):
    geology = [o for o in inventory("geology/Lunar_GIS/Shapefiles/GeoUnits-") if o["Key"].endswith(".parquet")]
    geology.sort(key=lambda o: o["Key"])
    terrain_objects = {o["Key"]: o for o in inventory("terrain/")}
    hydrogen_obj = request("head_object", Key="hydrogen/figure6.txt")
    if not geology:
        raise ValueError("GeoUnits GeoParquet source is missing.")
    definition_names = ["Unified_Geologic_Map_of_the_Moon_DOMU_descriptions.csv", "GeologyUnit_colors.csv"]
    definition_bytes = [read_bytes(RAW + "Symbol_LayerDefinitions/" + name) for name in definition_names]
    identity = [CONVERTER, [(o["Key"], o["ETag"]) for o in geology], hydrogen_obj["ETag"],
                [sha256(b).hexdigest() for b in definition_bytes],
                [(k, v["ETag"]) for k, v in sorted(terrain_objects.items())]]
    version = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
    prefix = "derived/" + version
    output = output / version
    output.mkdir(parents=True, exist_ok=True)
    manifest = {"schema_version": 1, "version": version, "terrain": [], "overlays": {}}
    for name, key, transform in [
        ("south-pole-30m", "terrain/south-pole-30m.tif", None),
        ("ldem-240m", "terrain/ldem-240m.tif", None),
        ("sldem2015", "terrain/sldem2015.tif", [0.5, 0.0]),
    ]:
        if key not in terrain_objects:
            print("Unavailable terrain (coverage remains unknown):", name)
            continue
        obj = terrain_objects[key]
        with open_raster(key=key) as src:
            crs = CRS.from_wkt(src.crs.to_wkt())
            if (src.count != 1 or abs(crs.ellipsoid.semi_major_metre - 1737400) > .001
                or src.tags(ns="IMAGE_STRUCTURE").get("LAYOUT") != "COG"):
                raise ValueError("Terrain is not a supported lunar COG.")
            # SLDEM DN -> metres is an explicit source convention, not inferred
            # from a GeoTIFF conversion which may have preserved raw DN.
            manifest["terrain"].append({
                "id": name, "key": key, "etag": obj["ETag"], "size": obj["Size"],
                "elevation_transform": transform, "crs": src.crs.to_wkt(),
                "bounds": list(src.bounds), "resolution": list(src.res),
                "reference_radius_m": 1737400, "units": "m",
            })
    if not manifest["terrain"]:
        raise ValueError("No terrain is available.")

    descriptions = {row["Unit"]: row for row in csv.DictReader(io.StringIO(definition_bytes[0].decode("utf-8-sig")))}
    colors = {row["unit"]: row["color_hex"] for row in csv.DictReader(io.StringIO(definition_bytes[1].decode("utf-8-sig")))}
    index = {"schema_version": 1, "complete": True, "feature_count": 0, "files": [],
             "descriptions": descriptions, "colors": colors, "sources": identity[1]}
    source_paths = []
    next_id = 0
    for obj in geology:
        path = output / Path(obj["Key"]).name
        download(obj, path)
        source_paths.append(path)
        table = pq.read_table(path)
        geo = json.loads(table.schema.metadata[b"geo"])
        crs = geo["columns"]["geometry"]["crs"]
        if "crs" in index and index["crs"] != crs:
            raise ValueError("Mixed geology CRS.")
        index["crs"] = crs
        start = int(path.stem.rsplit("-", 1)[1])
        if start != next_id:
            raise ValueError("Source geology chunks are incomplete or out of sequence.")
        next_id += table.num_rows
        index["feature_count"] += table.num_rows
        table = table.append_column("source_id", pa.array(range(start, next_id), type=pa.int32()))
        bbox = table["bbox"].to_pylist()
        # Spatially cluster within source chunks. Keep original IDs for exact
        # paint/overlap precedence after spatial reads.
        order = sorted(range(table.num_rows), key=lambda i: (
            int((bbox[i]["ymin"] + bbox[i]["ymax"]) / 120000),
            (bbox[i]["xmin"] + bbox[i]["xmax"]),
        ))
        table = table.take(pa.array(order))
        for offset in range(0, table.num_rows, 128):
            part = table.slice(offset, 128)
            target = output / f"units-{start:05d}-{offset:04d}.parquet"
            pq.write_table(part, target, compression="zstd", row_group_size=8)
            file = upload(target, f"{prefix}/geology/{target.name}") if publish else {"key": target.name, "size": target.stat().st_size}
            p = pq.ParquetFile(target)
            file["groups"] = []
            for group in range(p.num_row_groups):
                values = p.read_row_group(group, columns=["bbox"])["bbox"].to_pylist()
                file["groups"].append({
                    "count": len(values),
                    "bbox": [min(b["xmin"] for b in values), min(b["ymin"] for b in values),
                             max(b["xmax"] for b in values), max(b["ymax"] for b in values)],
                })
            file["row_groups"] = p.num_row_groups
            index["files"].append(file)
        print("Indexed", path.name, table.num_rows, "features", flush=True)
    index_path = output / "geology-index.json"
    index_path.write_text(json.dumps(index, separators=(",", ":")), encoding="utf-8")
    if publish:
        manifest["geology"] = upload(index_path, prefix + "/geology/index.json", "application/json")

    hydrogen_path = output / "figure6.txt"
    download({"Key": "hydrogen/figure6.txt", "ETag": hydrogen_obj["ETag"], "Size": hydrogen_obj["ContentLength"]}, hydrogen_path)
    header = hydrogen_path.read_text().splitlines()[:3]
    if "MAPLON" not in header[2] or "MAPLAT" not in header[2] or "HMAP" not in header[2]:
        raise ValueError("Unrecognized Figure 6 source schema.")
    rows = np.loadtxt(hydrogen_path)
    lons, lats = np.unique(rows[:, 0]), np.unique(rows[:, 1])
    if (rows.shape != (720 * 360, 3) or not np.isfinite(rows).all()
        or not np.array_equal(lons, np.arange(-179.75, 180, .5))
        or not np.array_equal(lats, np.arange(-89.75, 90, .5))):
        raise ValueError("Unexpected hydrogen grid.")
    grid = np.full((360, 720), np.nan, dtype=np.float64)
    grid[np.searchsorted(lats, rows[:, 1]), np.searchsorted(lons, rows[:, 0])] = rows[:, 2]
    if not np.isfinite(grid).all():
        raise ValueError("Duplicate or missing hydrogen cells.")
    intermediate, cog = output / "hydrogen-source.tif", output / "hydrogen.tif"
    with rasterio.open(intermediate, "w", driver="GTiff", width=720, height=360, count=1,
                       dtype="float64", crs="+proj=longlat +R=1737400 +no_defs",
                       transform=from_origin(-180, 90, .5, .5), nodata=np.nan) as dst:
        dst.write(grid[::-1], 1)
        dst.set_band_unit(1, "ppm")
    raster_copy(str(intermediate), str(cog), driver="COG", compress="DEFLATE",
                blocksize=128, overviews="NONE")
    with rasterio.open(cog) as src:
        np.testing.assert_array_equal(src.read(1)[::-1], grid)
    spec = {
        "width": 720, "height": 360, "lon_start": -179.75, "lat_start": -89.75,
        "spacing": .5, "range_ppm": [float(grid.min()), float(grid.max())],
        "source": "Lawrence et al. (2022), Figure 6 HMAP", "units": "ppm",
        "interpretation": "Neutron-derived, calibrated bulk hydrogen abundance; not a local ice measurement.",
        "systematic_uncertainty_ppm_approx": 10,
        "source_doi": "10.48732/GRC2-4B57", "source_etag": hydrogen_obj["ETag"],
    }
    if publish:
        spec.update(upload(cog, prefix + "/hydrogen/figure6.tif", "image/tiff"))
    manifest["hydrogen"] = spec

    import landing_analysis as analysis

    def original_records(bbox=None):
        for path in source_paths:
            p = pq.ParquetFile(path)
            for batch in p.iter_batches(batch_size=32, columns=["FIRST_Unit", "geometry"]):
                for row in batch.to_pylist():
                    yield row["FIRST_Unit"], mapping(from_wkb(row["geometry"]))

    with patch.object(analysis, "geology_records", original_records), \
         patch.object(analysis, "geology_definitions", return_value=(descriptions, colors)), \
         patch.object(analysis, "hydrogen_grid", return_value=(lons, lats, grid)):
        for layer in ("geology", "hydrogen"):
            png = output / (layer + ".png")
            png.write_bytes(analysis.render_global_overlay(layer))
            if publish:
                manifest["overlays"][layer] = upload(png, prefix + "/" + layer + ".png", "image/png")
            print("Rendered", layer, flush=True)
    manifest_path = output / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    if publish:
        put_json(prefix + "/manifest.json", manifest)
        put_json(settings().manifest_key, manifest)
        print("Published dataset catalog", version)
    return manifest_path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file")
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--output", type=Path, default=BASE / "r2_processed" / "indexed")
    args = parser.parse_args()
    if args.env_file:
        from dotenv import load_dotenv
        load_dotenv(args.env_file)
    prepare(args.output, args.publish)
