
import os
import re
import shutil
import logging
import math
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import boto3
import numpy as np
import pandas as pd
import geopandas as gpd
import pyogrio
import rasterio

from botocore.config import Config
from boto3.s3.transfer import TransferConfig
from rasterio.shutil import copy as raster_copy
from rasterio.windows import Window


# ==================================================
# CONFIGURATION
# ==================================================

BASE = Path(__file__).resolve().parent
SOURCE = BASE / "data"
OUTPUT = BASE / "r2_processed"

BUCKET = os.getenv("R2_BUCKET", "lunav-data")
ENDPOINT = os.getenv("R2_ENDPOINT")
ACCESS_KEY = os.getenv("R2_ACCESS_KEY_ID")
SECRET_KEY = os.getenv("R2_SECRET_ACCESS_KEY")

TERRAIN_FILES = {
    "LDEM_60S_240MPP_ADJ.tiff": "ldem-240m",
    "SLDEM2015_128_60S_60N_000_360.JP2": "sldem2015",
    "moon-trek-lola-south-pole-30m.tif": "south-pole-30m",
}

GEOLOGY_DIR = (
    SOURCE / "Unified_Geologic_Map_of_the_Moon_GIS"
)

HYDROGEN_DIR = SOURCE / "hydrogen_map"

GEOLOGY_CHUNK_SIZE = 2000
HYDROGEN_CHUNK_SIZE = 50000
SAMPLE_SIZE = 256

OUTPUT.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)

log = logging.getLogger("LUNAV-R2")


# ==================================================
# R2 CLIENT
# ==================================================

if not all([ENDPOINT, ACCESS_KEY, SECRET_KEY]):
    raise RuntimeError(
        "Missing R2_ENDPOINT, R2_ACCESS_KEY_ID, "
        "or R2_SECRET_ACCESS_KEY"
    )

s3 = boto3.client(
    "s3",
    endpoint_url=ENDPOINT,
    aws_access_key_id=ACCESS_KEY,
    aws_secret_access_key=SECRET_KEY,
    region_name="auto",
    config=Config(
        retries={
            "max_attempts": 5,
            "mode": "standard",
        },
        s3={"addressing_style": "path"},
    ),
)

TRANSFER_CONFIG = TransferConfig(
    multipart_threshold=16 * 1024 * 1024,
    multipart_chunksize=16 * 1024 * 1024,
    max_concurrency=4,
    use_threads=True,
)


# ==================================================
# R2 UPLOAD
# ==================================================

def upload(path: Path):
    if not path.is_file():
        raise FileNotFoundError(path)

    key = path.relative_to(OUTPUT).as_posix()
    size = path.stat().st_size

    # Skip files already uploaded with the same size.
    # Size equality does not prove content equality.
    try:
        remote = s3.head_object(
            Bucket=BUCKET,
            Key=key,
        )

        if remote["ContentLength"] == size:
            log.info("Already uploaded: %s", key)
            return

    except s3.exceptions.ClientError as exc:
        status = exc.response["ResponseMetadata"][
            "HTTPStatusCode"
        ]

        if status != 404:
            raise

    log.info(
        "Uploading %s (%.2f MB)",
        key,
        size / (1024 * 1024),
    )

    content_type = {
        ".tif": "image/tiff",
        ".tiff": "image/tiff",
        ".parquet": "application/octet-stream",
        ".txt": "text/plain",
    }.get(
        path.suffix.lower(),
        "application/octet-stream",
    )

    s3.upload_file(
        str(path),
        BUCKET,
        key,
        ExtraArgs={
            "ContentType": content_type,
        },
        Config=TRANSFER_CONFIG,
    )

    log.info("Uploaded: %s", key)


# ==================================================
# RASTER VALIDATION
# ==================================================

def nodata_equal(a, b):
    if a is None or b is None:
        return a is None and b is None

    try:
        if math.isnan(a) and math.isnan(b):
            return True
    except TypeError:
        pass

    return a == b


def sample_windows(src):
    size = SAMPLE_SIZE

    positions = [
        (0, 0),
        (
            max(0, src.width // 2 - size // 2),
            max(0, src.height // 2 - size // 2),
        ),
        (
            max(0, src.width - size),
            max(0, src.height - size),
        ),
        (src.width // 4, src.height // 4),
        (
            src.width * 3 // 4,
            src.height * 3 // 4,
        ),
    ]

    seen = set()

    for col, row in positions:
        col = min(max(0, col), src.width - 1)
        row = min(max(0, row), src.height - 1)

        window = Window(
            col_off=col,
            row_off=row,
            width=min(size, src.width - col),
            height=min(size, src.height - row),
        )

        key = (col, row)

        if key not in seen:
            seen.add(key)
            yield window


def validate_raster(source: Path, target: Path):
    with rasterio.open(source) as original, \
         rasterio.open(target) as converted:

        if original.shape != converted.shape:
            raise ValueError(
                f"Dimensions changed: {source.name}"
            )

        if original.count != converted.count:
            raise ValueError(
                f"Band count changed: {source.name}"
            )

        if original.dtypes != converted.dtypes:
            raise ValueError(
                f"Pixel data types changed: {source.name}"
            )

        if original.crs != converted.crs:
            raise ValueError(
                f"CRS changed: {source.name}\n"
                f"Original: {original.crs}\n"
                f"Converted: {converted.crs}"
            )

        if not np.allclose(
            tuple(original.transform),
            tuple(converted.transform),
            rtol=0,
            atol=1e-9,
        ):
            raise ValueError(
                f"Geotransform changed: {source.name}\n"
                f"Original: {original.transform}\n"
                f"Converted: {converted.transform}"
            )

        if not nodata_equal(
            original.nodata,
            converted.nodata,
        ):
            log.warning(
                "Nodata metadata differs for %s: "
                "original=%s converted=%s",
                source.name,
                original.nodata,
                converted.nodata,
            )

        # Compare actual elevation values and validity
        # masks from several regions of the raster.
        for window in sample_windows(original):
            a = original.read(
                window=window,
                masked=True,
            )

            b = converted.read(
                window=window,
                masked=True,
            )

            mask_a = np.ma.getmaskarray(a)
            mask_b = np.ma.getmaskarray(b)

            if not np.array_equal(mask_a, mask_b):
                raise ValueError(
                    f"Raster validity masks differ: "
                    f"{source.name}, window={window}"
                )

            valid = ~mask_a

            if not np.array_equal(
                a.data[valid],
                b.data[valid],
                equal_nan=True,
            ):
                raise ValueError(
                    f"Elevation values changed: "
                    f"{source.name}, window={window}"
                )

        log.info(
            "Raster validated: %s | %s x %s | CRS=%s",
            source.name,
            converted.width,
            converted.height,
            converted.crs,
        )


# ==================================================
# TERRAIN -> CLOUD OPTIMIZED GEOTIFF
# ==================================================

def process_terrain():
    log.info("Processing terrain rasters")

    directory = OUTPUT / "terrain"
    directory.mkdir(parents=True, exist_ok=True)

    for filename, name in TERRAIN_FILES.items():
        source = SOURCE / filename
        target = directory / f"{name}.tif"

        if not source.is_file():
            log.warning("Missing raster: %s", source)
            continue

        # Reuse existing output only after validation.
        if target.exists():
            try:
                validate_raster(source, target)
            except Exception:
                log.warning(
                    "Existing output invalid; rebuilding %s",
                    target.name,
                )
                target.unlink()

        if not target.exists():
            log.info("Converting %s", filename)

            temporary = target.with_name(
                target.stem + ".partial.tif"
            )

            if temporary.exists():
                temporary.unlink()

            try:
                raster_copy(
                    str(source),
                    str(temporary),
                    driver="COG",
                    compress="DEFLATE",
                    blocksize=512,
                    overview_resampling="AVERAGE",
                    num_threads="ALL_CPUS",
                    bigtiff="IF_SAFER",
                )

                validate_raster(source, temporary)

                temporary.replace(target)

            finally:
                if temporary.exists():
                    temporary.unlink()

        upload(target)


# ==================================================
# GEOLOGY -> GEOPARQUET
# ==================================================

def process_geology():
    log.info("Processing geological shapefiles")

    directory = OUTPUT / "geology"
    directory.mkdir(parents=True, exist_ok=True)

    if not GEOLOGY_DIR.exists():
        log.warning("Geology directory missing")
        return

    shapefiles = sorted(
        GEOLOGY_DIR.rglob("*.shp")
    )

    if not shapefiles:
        log.warning("No shapefiles found")
        return

    for shp in shapefiles:
        log.info("Processing %s", shp.name)

        relative = shp.relative_to(GEOLOGY_DIR)

        target_dir = (
            directory / relative.parent
        )

        target_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        info = pyogrio.read_info(str(shp))
        count = info.get("features")

        if count is None or count < 0:
            raise ValueError(
                f"Unknown feature count: {shp}"
            )

        log.info(
            "%s contains %s features",
            shp.name,
            count,
        )

        for start in range(
            0,
            count,
            GEOLOGY_CHUNK_SIZE,
        ):
            target = (
                target_dir
                / f"{shp.stem}-{start:08d}.parquet"
            )

            if not target.exists():
                gdf = pyogrio.read_dataframe(
                    str(shp),
                    skip_features=start,
                    max_features=GEOLOGY_CHUNK_SIZE,
                )

                if gdf.empty:
                    continue

                # Preserve the original lunar CRS.
                # Never reinterpret lunar coordinates
                # using an Earth-based CRS.
                gdf.to_parquet(
                    target,
                    index=False,
                    compression="zstd",
                    write_covering_bbox=True,
                )

                log.info(
                    "%s | rows=%s",
                    target.name,
                    len(gdf),
                )

                del gdf

            # Verify output is readable before upload.
            gdf_check = gpd.read_parquet(target)

            if gdf_check.empty:
                raise ValueError(
                    f"Empty GeoParquet: {target}"
                )

            del gdf_check

            upload(target)


# ==================================================
# HYDROGEN DATA
# ==================================================

LAT_NAMES = {
    "lat",
    "latitude",
    "lat_deg",
    "latitude_deg",
}

LON_NAMES = {
    "lon",
    "long",
    "longitude",
    "lon_deg",
    "longitude_deg",
}


def detect_hydrogen_format(source: Path):
    with source.open(
        "r",
        encoding="utf-8-sig",
        errors="replace",
    ) as file:
        first_line = next(
            (
                line.strip()
                for line in file
                if line.strip()
                and not line.lstrip().startswith("#")
            ),
            "",
        )

    if not first_line:
        return None

    delimiter = (
        ","
        if "," in first_line
        else r"\s+"
    )

    columns = [
        col.strip().lower()
        for col in re.split(
            r"[,\s]+",
            first_line,
        )
    ]

    has_latitude = bool(
        set(columns) & LAT_NAMES
    )

    has_longitude = bool(
        set(columns) & LON_NAMES
    )

    if has_latitude and has_longitude:
        return delimiter

    return None


def process_hydrogen():
    log.info("Processing hydrogen data")

    directory = OUTPUT / "hydrogen"
    directory.mkdir(parents=True, exist_ok=True)

    if not HYDROGEN_DIR.exists():
        log.warning("Hydrogen directory missing")
        return

    files = sorted(
        HYDROGEN_DIR.rglob("*.txt")
    )

    for source in files:
        log.info(
            "Processing hydrogen file: %s",
            source.name,
        )

        relative = source.relative_to(
            HYDROGEN_DIR
        )

        target_dir = (
            directory / relative.parent
        )

        target_dir.mkdir(
            parents=True,
            exist_ok=True,
        )

        delimiter = detect_hydrogen_format(source)

        if delimiter is None:
            # Unknown dataset structure.
            # Preserve the original instead of making
            # assumptions about coordinate columns.
            target = target_dir / source.name

            if not target.exists():
                shutil.copy2(source, target)

            log.warning(
                "Unknown hydrogen schema: %s. "
                "Uploading original text.",
                source.name,
            )

            upload(target)
            continue

        try:
            reader = pd.read_csv(
                source,
                sep=delimiter,
                comment="#",
                chunksize=HYDROGEN_CHUNK_SIZE,
                on_bad_lines="error",
            )

            for index, chunk in enumerate(reader):
                target = (
                    target_dir
                    / f"{source.stem}-{index:05d}.parquet"
                )

                if not target.exists():
                    chunk.to_parquet(
                        target,
                        engine="pyarrow",
                        compression="zstd",
                        index=False,
                    )

                upload(target)

        except Exception:
            log.exception(
                "Failed to convert %s",
                source.name,
            )
            raise

def upload_raw_geology():
    """Upload the complete original USGS geology dataset to R2."""

    source_dir = (
        SOURCE / "Unified_Geologic_Map_of_the_Moon_GIS"
    )

    if not source_dir.is_dir():
        raise FileNotFoundError(
            f"Geology directory not found: {source_dir}"
        )

    files = sorted(
        path for path in source_dir.rglob("*")
        if path.is_file()
    )

    log.info(
        "Uploading complete USGS geology archive: %d files",
        len(files),
    )

    total_bytes = sum(path.stat().st_size for path in files)

    log.info(
        "Total size: %.2f MB",
        total_bytes / (1024 * 1024),
    )

    uploaded = 0
    skipped = 0

    for index, path in enumerate(files, start=1):
        relative = path.relative_to(source_dir).as_posix()

        key = (
            "raw/geology/"
            "Unified_Geologic_Map_of_the_Moon_GIS/"
            f"{relative}"
        )

        size = path.stat().st_size

        try:
            remote = s3.head_object(
                Bucket=BUCKET,
                Key=key,
            )

            if remote["ContentLength"] == size:
                skipped += 1
                log.info(
                    "[%d/%d] Skipped: %s",
                    index,
                    len(files),
                    key,
                )
                continue

        except s3.exceptions.ClientError as exc:
            status = exc.response[
                "ResponseMetadata"
            ]["HTTPStatusCode"]

            if status not in (404,):
                raise

        log.info(
            "[%d/%d] Uploading: %s (%.2f MB)",
            index,
            len(files),
            key,
            size / (1024 * 1024),
        )

        s3.upload_file(
            str(path),
            BUCKET,
            key,
            ExtraArgs={
                "ContentType": "application/octet-stream",
            },
            Config=TRANSFER_CONFIG,
        )

        uploaded += 1

    log.info(
        "USGS archive complete: %d uploaded, %d skipped",
        uploaded,
        skipped,
    )


# ==================================================
# MAIN
# ==================================================

def main():
    log.info("Starting LUNAV R2 migration")

    process_terrain()

    # Optimized geology files for spatial analysis
    process_geology()

    # Complete original USGS GIS directory
    upload_raw_geology()

    process_hydrogen()

    log.info("All migrations completed")

if __name__ == "__main__":
    main()
