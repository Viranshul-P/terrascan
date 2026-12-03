"""Step 10.1: a cloud-free dry-season Sentinel-2 composite for each 10 x 10 km atlas block.

    python -m src.atlas_composite run --year 2026      # every block, resumable (manifest.jsonl)
    python -m src.atlas_composite run --year 2026 --sample 30   # seeded random blocks, to time it
    python -m src.atlas_composite summary              # cost + coverage -> results/atlas_cost.json
    python -m src.atlas_composite block r019_c046 --year 2026   # one block

For one block and one season:
  1. search_block: every Sentinel-2 L2A scene touching the block (any tile or orbit), < max_cloud.
  2. pick_scenes: one scene per date; whole-block scenes first, then the clearest.
  3. submit_scene: each band warped onto the block's UTM 43N grid (bilinear; SCL nearest), all
     reads in parallel. 10 m bands are read from their 2x overview on the 20 m grid.
  4. scene_mask: keep a pixel if its SCL class is not cloud / shadow / cirrus / no data and every
     band is > 0.
  5. remove_offset (per scene, from the processing baseline), then the per-pixel median.
Writes a uint16 GeoTIFF per block: the bands (reflectance x 10000) and the clear-scene count.
"""

import argparse
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import planetary_computer
import pystac_client
import rasterio
from rasterio.enums import Resampling
from rasterio.merge import merge
from rasterio.transform import from_origin
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from shapely.geometry import box, shape

from src.atlas_grid import read_yaml
from src.composite import median_composite
from src.imagery import COLLECTION, STAC_URL, remove_offset

# GDAL settings for Cloud-Optimised GeoTIFFs over HTTP: no directory listing, merged ranges.
GDAL_OPTS = {"GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR", "GDAL_HTTP_MULTIRANGE": "YES",
             "GDAL_HTTP_MERGE_CONSECUTIVE_RANGES": "YES", "GDAL_HTTP_MAX_RETRY": "4",
             "GDAL_HTTP_RETRY_DELAY": "2"}
# Native pixel size of each Sentinel-2 L2A asset, metres (ESA product spec).
NATIVE_M = {"B02": 10, "B03": 10, "B04": 10, "B08": 10, "B05": 20, "B06": 20, "B07": 20,
            "B8A": 20, "B11": 20, "B12": 20, "SCL": 20}
# Neighbouring blocks share the files' ~10 km internal chunks; GDAL's shared download cache
# (default 16 MB) is raised so a neighbour reuses them (measured 2026-12-01: ~35-49 s -> ~25 s
# per block). Read once, at GDAL's first download, so it is set in main() before any read.
CURL_CACHE_BYTES = "1500000000"


def blocks_table(cfg):
    return pd.read_csv(Path(cfg["boundary"]["out_dir"]) / "blocks.csv")


def block_grid(block, cfg):
    """(crs, transform, size) of one block row from blocks.csv."""
    g = cfg["grid"]
    transform = from_origin(block["x_min"], block["y_max"], g["pixel_m"], g["pixel_m"])
    return g["crs"], transform, g["block_px"]


def block_lonlat(block, cfg):
    """[west, south, east, north] of the block in lon/lat."""
    size_m = cfg["grid"]["block_px"] * cfg["grid"]["pixel_m"]
    x, y = block["x_min"], block["y_max"]
    return list(transform_bounds(cfg["grid"]["crs"], "EPSG:4326", x, y - size_m, x + size_m, y))


def search_block(bbox, window, max_cloud):
    catalog = pystac_client.Client.open(STAC_URL, modifier=planetary_computer.sign_inplace)
    search = catalog.search(collections=[COLLECTION], bbox=bbox, datetime=window,
                            query={"eo:cloud_cover": {"lt": max_cloud}})
    return list(search.items())


def pick_scenes(items, bbox, max_scenes):
    """One scene per date (a pass appears once per overlapping tile, and re-processed copies exist).

    Per date the best copy: covers most of the block, then lowest cloud, then newest processing.
    Dates are ranked the same way; the first max_scenes kept. Coverage, not just "covers it all
    or not": a block on a tile edge may have no whole copy, and a cloud-free sliver must not win.
    """
    area = box(*bbox)

    def rank(item):
        covered = shape(item.geometry).intersection(area).area / area.area
        return (-round(covered, 2), item.properties["eo:cloud_cover"])

    best = {}
    newest_first = sorted(items, key=lambda i: i.properties["s2:generation_time"], reverse=True)
    for item in newest_first:  # on a tie the newer copy, seen first, stays
        date = item.properties["datetime"][:10]
        if date not in best or rank(item) < rank(best[date]):
            best[date] = item
    return sorted(best.values(), key=rank)[:max_scenes]


def overview_level(native_m, target_m):
    """Overview to read: None = full resolution, 0 = first (2x coarser) overview, 1 = 4x, ...

    Only used when the target grid is coarser than the band (10 m bands on the 20 m atlas grid).
    """
    factor = round(target_m / native_m)
    return None if factor < 2 else int(np.log2(factor)) - 1


def read_band(href, native_m, grid, resampling):
    """One band warped onto the block grid. Pixels outside the scene come back as 0."""
    crs, transform, size = grid
    level = overview_level(native_m, transform.a)
    with rasterio.Env(**GDAL_OPTS), rasterio.open(href, overview_level=level) as src, WarpedVRT(
            src, crs=crs, transform=transform, width=size, height=size, resampling=resampling,
            src_nodata=0, nodata=0) as vrt:
        return vrt.read(1)


def scene_mask(bands, scl, bad):
    """True where the pixel is clear: SCL not in bad and every band has data (> 0)."""
    return ~np.isin(scl, bad) & (bands > 0).all(axis=-1)


def submit_scene(item, grid, band_names, pool):
    """Start reading every band and the SCL of one scene; returns the futures (band list, scl)."""
    jobs = [pool.submit(read_band, item.assets[b].href, NATIVE_M[b], grid, Resampling.bilinear)
            for b in band_names]
    scl = pool.submit(read_band, item.assets["SCL"].href, NATIVE_M["SCL"], grid,
                      Resampling.nearest)
    return jobs, scl


def build_block(block, year, cfg, pool):
    """Composite (H, W, bands) uint16, clear-scene count (H, W) and the scenes used."""
    grid = block_grid(block, cfg)
    bbox = block_lonlat(block, cfg)
    found = search_block(bbox, cfg["seasons"][year], cfg["max_cloud"])
    items = pick_scenes(found, bbox, cfg["max_scenes"])
    if not items:
        raise RuntimeError(f"no scenes for block {block['block_id']} in {year}")
    values, masks, scenes = [], [], []
    futures = [submit_scene(item, grid, cfg["bands"], pool) for item in items]  # all at once
    for item, (jobs, scl_job) in zip(items, futures):
        bands, scl = np.stack([j.result() for j in jobs], axis=-1), scl_job.result()
        mask = scene_mask(bands, scl, cfg["scl_bad"])
        values.append(remove_offset(bands, item))
        masks.append(mask)
        scenes.append({"id": item.id, "cloud": round(item.properties["eo:cloud_cover"], 2),
                       "clear_frac": round(float(mask.mean()), 4)})
    composite, has_data = median_composite(values, masks)
    count = np.sum(masks, axis=0).astype(np.uint16)
    composite = np.rint(np.clip(composite, 0, 65535)).astype(np.uint16)
    composite[~has_data] = 0
    return composite, count, scenes


def save_block(path, composite, count, grid, band_names):
    """Write the block GeoTIFF via a temporary file, so a crash never leaves a half-written one."""
    crs, transform, size = grid
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    data = np.concatenate([composite, count[..., None]], axis=-1).transpose(2, 0, 1)
    with rasterio.open(tmp, "w", driver="GTiff", width=size, height=size, count=data.shape[0],
                       dtype="uint16", crs=crs, transform=transform, compress="deflate",
                       predictor=2, tiled=True, blockxsize=256, blockysize=256) as dst:
        dst.write(data)
        for i, name in enumerate([*band_names, "clear_count"], start=1):
            dst.set_band_description(i, name)
    tmp.replace(path)


def block_path(cfg, block_id, year):
    return Path(cfg["composite_dir"]) / year / f"{block_id}.tif"


def read_window(cfg, blocks, year, left, top, size_px, n_bands):
    """(size, size, n_bands) uint16 of the composites with top-left corner (left, top), mosaicked
    over every block it touches; 0 = no data or block not built. Corners on pixel edges, so no
    resampling happens.
    """
    pixel, block_m = cfg["grid"]["pixel_m"], cfg["grid"]["block_px"] * cfg["grid"]["pixel_m"]
    right, bottom = left + size_px * pixel, top - size_px * pixel
    near = blocks[(blocks.x_min < right) & (blocks.x_min + block_m > left)
                  & (blocks.y_max > bottom) & (blocks.y_max - block_m < top)]
    files = [p for p in (block_path(cfg, b, year) for b in near.block_id) if p.exists()]
    if not files:
        return np.zeros((size_px, size_px, n_bands), dtype=np.uint16)
    data, _ = merge(files, bounds=(left, bottom, right, top), indexes=list(range(1, n_bands + 1)),
                    nodata=0)
    return data[:, :size_px, :size_px].transpose(1, 2, 0)


def manifest_path(cfg, year):
    return Path(cfg["composite_dir"]) / year / "manifest.jsonl"


def do_block(block, year, cfg, pool, tries=3):
    """Build and save one block; returns its manifest row (with "error" if every try failed)."""
    start = time.time()
    for attempt in range(1, tries + 1):
        try:
            composite, count, scenes = build_block(block, year, cfg, pool)
            path = block_path(cfg, block["block_id"], year)
            save_block(path, composite, count, block_grid(block, cfg), cfg["bands"])
            return {"block_id": block["block_id"], "seconds": round(time.time() - start, 1),
                    "mb_on_disk": round(path.stat().st_size / 1e6, 3), "tries": attempt,
                    "scenes": scenes, "frac_no_clear_scene": round(float((count == 0).mean()), 4)}
        except Exception as error:  # network hiccups: retry, then record it and move on
            last = f"{type(error).__name__}: {error}"
            time.sleep(5 * attempt)
    return {"block_id": block["block_id"], "error": last, "tries": tries}


def net_mb_received():
    """MB this laptop has received on all network adapters so far (Windows adapter counters).

    The 64-bit adapter counters, not `netstat -e`: netstat's counter is 32-bit and wrapped
    around during a 2-minute run (2026-12-03), giving a negative download.
    shortcut: counts the whole laptop, not just this program, and works on Windows only; fine
    for the cost estimate on this machine, use a per-process counter if run elsewhere.
    """
    command = "(Get-NetAdapterStatistics | Measure-Object ReceivedBytes -Sum).Sum"
    out = subprocess.run(["powershell", "-NoProfile", "-Command", command],
                         capture_output=True, text=True, check=True).stdout
    return int(out.strip()) / 1e6


def run(cfg, year, workers, sample=None, blocks_csv=None):
    """Every block of one year not on disk yet, `workers` blocks at a time. Safe to restart.

    sample: only this many random blocks (seeded), to measure the cost before the full run.
    blocks_csv: only the blocks listed in this CSV's block_id column (e.g. the train/val split).
    """
    blocks = blocks_table(cfg)
    if blocks_csv:
        blocks = blocks[blocks.block_id.isin(pd.read_csv(blocks_csv).block_id)]
    if sample:
        blocks = blocks.sample(sample, random_state=cfg["seed"])
    todo = [b for _, b in blocks.iterrows()
            if not block_path(cfg, b["block_id"], year).exists()]
    print(f"{year}: {len(blocks) - len(todo)} of {len(blocks)} blocks done, {len(todo)} to go",
          flush=True)
    manifest = manifest_path(cfg, year)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    start, mb_start = time.time(), net_mb_received()
    with ThreadPoolExecutor(cfg["threads"]) as pool, ThreadPoolExecutor(workers) as block_pool, \
            open(manifest, "a", encoding="utf-8") as log:
        jobs = [block_pool.submit(do_block, b, year, cfg, pool) for b in todo]
        for n, job in enumerate(jobs, start=1):
            row = job.result()
            log.write(json.dumps(row) + "\n")
            log.flush()
            hours_left = (time.time() - start) / n * (len(todo) - n) / 3600
            status = row.get("seconds", "ERROR " + row.get("error", ""))
            print(f"{year} {n}/{len(todo)} {row['block_id']} {status} | ~{hours_left:.1f} h left",
                  flush=True)
    if todo:  # one row per run: wall time and download for the whole batch of blocks
        run_row = {"year": year, "blocks": len(todo), "workers": workers,
                   "wall_seconds": round(time.time() - start, 1),
                   "mb_received_laptop": round(net_mb_received() - mb_start, 1)}
        with open(Path(cfg["composite_dir"]) / "runs.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(run_row) + "\n")


def rgb_preview(composite):
    """B04/B03/B02 scaled 0..3000 -> 0..1 for a picture."""
    return np.clip(composite[..., [2, 1, 0]] / 3000, 0, 1)


def read_manifest(cfg, year):
    """Latest row per block (a block retried in a later run replaces its earlier error)."""
    path = manifest_path(cfg, year)
    rows = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            rows[row["block_id"]] = row
    return rows


def year_summary(rows):
    """Cost and coverage numbers for one year's manifest rows."""
    ok = [r for r in rows.values() if "error" not in r]
    return {
        "blocks_done": len(ok), "blocks_failed": len(rows) - len(ok),
        "mean_seconds_per_block": round(float(np.mean([r["seconds"] for r in ok])), 1),
        "gb_on_disk": round(sum(r["mb_on_disk"] for r in ok) / 1000, 2),
        "mean_scenes_per_block": round(float(np.mean([len(r["scenes"]) for r in ok])), 2),
        "blocks_with_pixels_never_clear": sum(r["frac_no_clear_scene"] > 0 for r in ok),
        "worst_frac_never_clear": max(r["frac_no_clear_scene"] for r in ok),
    }


def extrapolate(runs, n_blocks, n_years, years):
    """Hours, GB downloaded and GB on disk for every block of every year, from the measured runs.

    Uses the totals of all runs (wall time and download per finished block), so it already
    includes the parallel workers. A straight line: assumes later blocks cost the same.
    """
    blocks = sum(r["blocks"] for r in runs)
    done = [y for y in years.values() if y["blocks_done"]]
    if not blocks or not done:
        return None
    sec = sum(r["wall_seconds"] for r in runs) / blocks
    mb = sum(r["mb_received_laptop"] for r in runs) / blocks
    disk_mb = sum(y["gb_on_disk"] * 1000 for y in done) / sum(y["blocks_done"] for y in done)
    total = n_blocks * n_years
    return {"measured_blocks": blocks, "wall_seconds_per_block": round(sec, 1),
            "mb_downloaded_per_block": round(mb, 1), "mb_on_disk_per_block": round(disk_mb, 2),
            "hours_one_year": round(sec * n_blocks / 3600, 1),
            "hours_all_years": round(sec * total / 3600, 1),
            "gb_downloaded_all_years": round(mb * total / 1000),
            "gb_on_disk_all_years": round(disk_mb * total / 1000, 1),
            "note": "Straight-line estimate from the sample runs; download counts the whole "
                    "laptop's network during the runs (Windows adapter counters), so it is an "
                    "upper bound."}


def summary(cfg):
    """Cost and coverage per year from the run manifests, plus a picture sheet of random blocks."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out = {"made_by": "src/atlas_composite.py summary", "config": "configs/atlas.yaml",
           "n_blocks_statewide": len(blocks_table(cfg)), "years": {}}
    finished = {}
    for year in cfg["seasons"]:
        rows = read_manifest(cfg, year)
        ok = {b for b, r in rows.items() if "error" not in r}
        if ok:
            finished[year] = ok
            out["years"][year] = year_summary(rows)
    runs_file = Path(cfg["composite_dir"]) / "runs.jsonl"
    runs = []
    if runs_file.exists():
        runs = [json.loads(x) for x in runs_file.read_text(encoding="utf-8").splitlines()]
    out["runs"] = runs
    out["full_run_estimate"] = extrapolate(runs, out["n_blocks_statewide"], len(cfg["seasons"]),
                                           out["years"])
    Path(cfg["cost_results"]).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out, indent=1))
    if not finished:
        return

    in_all = sorted(set.intersection(*finished.values()))
    n = min(cfg["sheet_blocks"], len(in_all))
    picked = sorted(pd.Series(in_all).sample(n, random_state=cfg["seed"]))
    years = list(finished)
    fig, axes = plt.subplots(len(years), n, figsize=(2.6 * n, 2.8 * len(years)), squeeze=False)
    for yi, year in enumerate(years):
        for bi, block_id in enumerate(picked):
            with rasterio.open(block_path(cfg, block_id, year)) as src:
                bands = src.read(list(range(1, len(cfg["bands"]) + 1))).transpose(1, 2, 0)
            axes[yi, bi].imshow(rgb_preview(bands))
            axes[yi, bi].set_title(f"{block_id} {year}", fontsize=8)
            axes[yi, bi].set_axis_off()
    Path(cfg["sheet_path"]).parent.mkdir(parents=True, exist_ok=True)
    fig.tight_layout()
    fig.savefig(cfg["sheet_path"], dpi=100)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/atlas.yaml")
    sub = parser.add_subparsers(dest="cmd", required=True)
    every = sub.add_parser("run")
    every.add_argument("--year", required=True)
    every.add_argument("--workers", type=int, default=3)
    every.add_argument("--sample", type=int, help="only this many random blocks (seeded)")
    every.add_argument("--blocks-csv", help="only the blocks in this CSV (block_id column)")
    sub.add_parser("summary")
    one = sub.add_parser("block")
    one.add_argument("block_id")
    one.add_argument("--year", required=True)
    args = parser.parse_args()
    cfg = read_yaml(args.config)
    os.environ.setdefault("CPL_VSIL_CURL_CACHE_SIZE", CURL_CACHE_BYTES)
    if args.cmd == "run":
        run(cfg, args.year, args.workers, args.sample, args.blocks_csv)
    elif args.cmd == "summary":
        summary(cfg)
    else:
        block = blocks_table(cfg).set_index("block_id", drop=False).loc[args.block_id]
        with ThreadPoolExecutor(cfg["threads"]) as pool:
            print(json.dumps(do_block(block, args.year, cfg, pool), indent=1))


if __name__ == "__main__":
    main()
