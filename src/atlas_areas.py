"""Step 10.4b: mapped km² per district, class and year, and the change between two years.

    python -m src.atlas_areas --years 2018 2026

Counts the pixels of the block maps (src/atlas_predict.py) inside each district (districts =
geoBoundaries ADM2 2021, so the state total is the sum of the districts). A pixel's area is its
block's true (geodesic) area / pixels per block: the UTM 43N grid overstates areas in the far
west, outside zone 43. These are MAPPED areas: the map's mistakes are still in them; the
error-adjusted areas with ± ranges come from the check points (src/atlas_area.py).
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio
from pyproj import Geod, Transformer
from rasterio.features import rasterize
from shapely.geometry import box, shape

from src.atlas_composite import block_grid, blocks_table
from src.atlas_grid import read_json, read_yaml, to_crs
from src.atlas_labels import NO_LABEL
from src.atlas_predict import map_path

LONLAT = "EPSG:4326"


def block_km2(block, cfg):
    """True area of one block in km², from its corners turned into lon/lat (edges densified)."""
    size = cfg["grid"]["block_px"] * cfg["grid"]["pixel_m"]
    square = box(block["x_min"], block["y_max"] - size, block["x_min"] + size, block["y_max"])
    xs, ys = np.array(square.segmentize(size / 20).exterior.coords).T
    lon, lat = Transformer.from_crs(cfg["grid"]["crs"], LONLAT, always_xy=True).transform(xs, ys)
    return abs(Geod(ellps="WGS84").polygon_area_perimeter(lon, lat)[0]) / 1e6


def district_raster(shapes_utm, grid):
    """uint8 raster on the block grid: 0 = in no district, i + 1 = district i."""
    crs, transform, size = grid
    pairs = [(geom, i + 1) for i, geom in enumerate(shapes_utm)]
    return rasterize(pairs, out_shape=(size, size), transform=transform, fill=0, dtype="uint8")


def count_pairs(first, second, n_a, n_b):
    """(n_a, n_b) counts of value pairs, for same-shaped int arrays (values < n_a and < n_b)."""
    idx = first.astype(np.int64).ravel() * n_b + second.ravel()
    return np.bincount(idx, minlength=n_a * n_b).reshape(n_a, n_b)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/atlas.yaml")
    parser.add_argument("--years", nargs="+", required=True, help="first and last = change pair")
    args = parser.parse_args()
    cfg = read_yaml(args.config)
    years, classes = args.years, cfg["classes"]
    n_cls = len(classes) + 1  # last column = no data (NO_LABEL)
    features = read_json(Path(cfg["boundary"]["out_dir"]) / "districts.geojson")["features"]
    names = [f["properties"]["shapeName"] for f in features]
    shapes_utm = [to_crs(shape(f["geometry"]), cfg["grid"]["crs"]) for f in features]
    n_d = len(names) + 1

    blocks = blocks_table(cfg)
    have = blocks[[all(map_path(cfg, y, b).exists() for y in years) for b in blocks.block_id]]
    per_year = {y: np.zeros((n_d, n_cls)) for y in years}  # km²
    change = np.zeros((n_d, n_cls, n_cls))                  # km², first year -> last year
    for _, block in have.iterrows():
        grid = block_grid(block, cfg)
        districts = district_raster(shapes_utm, grid)
        if not districts.any():
            continue
        px_km2 = block_km2(block, cfg) / grid[2] ** 2
        maps = {}
        for y in years:
            with rasterio.open(map_path(cfg, y, block["block_id"])) as src:
                m = src.read(1)
            maps[y] = np.where(m == NO_LABEL, n_cls - 1, m)
            per_year[y] += count_pairs(districts, maps[y], n_d, n_cls) * px_km2
        pair = maps[years[0]].astype(np.int64) * n_cls + maps[years[-1]]
        change += count_pairs(districts, pair, n_d, n_cls * n_cls).reshape(n_d, n_cls, n_cls) \
            * px_km2

    cols = [*classes, "no_data"]
    out = {"made_by": "src/atlas_areas.py", "config": "configs/atlas.yaml",
           "kind": "MAPPED km² (map mistakes included; see error-adjusted areas)",
           "blocks_used": int(len(have)), "blocks_statewide": int(len(blocks)),
           "years": {}, "change": {"from": years[0], "to": years[-1], "classes": cols}}
    for y in years:
        table = pd.DataFrame(per_year[y][1:], index=names, columns=cols).round(2)
        out["years"][y] = {"gujarat": table.sum().round(1).to_dict(),
                           "districts": table.to_dict(orient="index")}
    out["change"]["gujarat_km2"] = change[1:].sum(0).round(2).tolist()
    out["change"]["districts_km2"] = {n: change[i + 1].round(3).tolist()
                                      for i, n in enumerate(names)}
    path = Path(cfg["mapped_areas"])
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps({y: out["years"][y]["gujarat"] for y in years}, indent=1))


if __name__ == "__main__":
    main()
