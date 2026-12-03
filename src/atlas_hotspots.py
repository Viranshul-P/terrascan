"""Step 10.5: the biggest places where land turned into a class between two years.

    python -m src.atlas_hotspots --years 2018 2026

For each change type in the config (e.g. "anything -> Built-up"), the block maps are summarised
into 200 m cells (10 x 10 pixels): the share of each cell's pixels that changed that way. Cells
with at least `min_share` changed are joined with their 8 neighbours into hotspots, ranked by the
changed km². Captions are written later, by hand, only after a source about the place has been
opened (PLAN.md 10.5); this file holds only what the maps say.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import rasterio
from pyproj import Transformer
from scipy import ndimage

from src.atlas_areas import block_km2
from src.atlas_composite import blocks_table
from src.atlas_grid import read_yaml
from src.atlas_labels import NO_LABEL
from src.atlas_predict import map_path


def changed_into(before, after, to_class):
    """True where a pixel became to_class (it was a different class, both years have data)."""
    return (after == to_class) & (before != to_class) & (before != NO_LABEL)


def cell_shares(mask, cell_px):
    """Share of True pixels in each cell_px x cell_px cell (H and W divisible by cell_px)."""
    h, w = mask.shape
    return mask.reshape(h // cell_px, cell_px, w // cell_px, cell_px).mean(axis=(1, 3))


def find_hotspots(share, cell_km2, min_share, min_cells):
    """Groups of touching cells (8 neighbours) with share >= min_share, biggest change first.

    share: (rows, cols) changed share per cell; cell_km2: same-shaped true cell area.
    Returns dicts with the changed km², cell count and the group's cell box (r0, c0, r1, c1).
    """
    groups, n = ndimage.label(share >= min_share, structure=np.ones((3, 3)))
    out = []
    for i, box in enumerate(ndimage.find_objects(groups), start=1):
        cells = groups[box] == i
        if cells.sum() < min_cells:
            continue
        km2 = float((share[box] * cell_km2[box])[cells].sum())
        out.append({"changed_km2": round(km2, 3), "cells": int(cells.sum()),
                    "cell_box": [box[0].start, box[1].start, box[0].stop, box[1].stop]})
    return sorted(out, key=lambda h: -h["changed_km2"])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/atlas.yaml")
    parser.add_argument("--years", nargs=2, required=True)
    args = parser.parse_args()
    cfg = read_yaml(args.config)
    h_cfg, (first, last) = cfg["hotspots"], args.years
    cell, size = h_cfg["cell_px"], cfg["grid"]["block_px"]
    per_block = size // cell
    pixel_m = cfg["grid"]["pixel_m"]

    blocks = blocks_table(cfg)
    rows, cols = blocks.row.max() + 1, blocks.col.max() + 1
    types = h_cfg["types"]
    share = {t: np.zeros((rows * per_block, cols * per_block)) for t in types}
    cell_km2 = np.zeros((rows * per_block, cols * per_block))
    used = 0
    for _, b in blocks.iterrows():
        paths = [map_path(cfg, y, b["block_id"]) for y in (first, last)]
        if not all(p.exists() for p in paths):
            continue
        maps = []
        for p in paths:
            with rasterio.open(p) as src:
                maps.append(src.read(1))
        r0, c0 = b["row"] * per_block, b["col"] * per_block
        window = (slice(r0, r0 + per_block), slice(c0, c0 + per_block))
        cell_km2[window] = block_km2(b, cfg) / per_block ** 2
        for t, to_name in types.items():
            mask = changed_into(maps[0], maps[1], cfg["classes"].index(to_name))
            share[t][window] = cell_shares(mask, cell)
        used += 1

    # cell (row, col) of the statewide grid -> lon/lat of its centre
    first_block = blocks.iloc[0]
    x0 = first_block.x_min - first_block.col * size * pixel_m
    y0 = first_block.y_max + first_block.row * size * pixel_m
    to_lonlat = Transformer.from_crs(cfg["grid"]["crs"], "EPSG:4326", always_xy=True)
    cell_m = cell * pixel_m

    out = {"made_by": "src/atlas_hotspots.py", "config": "configs/atlas.yaml",
           "from": first, "to": last, "blocks_used": used, "cell_m": cell_m,
           "min_share": h_cfg["min_share"], "min_cells": h_cfg["min_cells"],
           "kind": "MAPPED change (map mistakes included); captions added only after a source "
                   "about the place was opened", "types": {}}
    for t, to_name in types.items():
        found = find_hotspots(share[t], cell_km2, h_cfg["min_share"], h_cfg["min_cells"])
        for h in found[:h_cfg["top_n"]]:
            r0, c0, r1, c1 = h.pop("cell_box")
            xs = x0 + np.array([c0, c1]) * cell_m
            ys = y0 - np.array([r1, r0]) * cell_m
            lon, lat = to_lonlat.transform(xs, ys)
            h["bbox_lonlat"] = [round(float(v), 5) for v in (lon[0], lat[0], lon[1], lat[1])]
            h["centre_lonlat"] = [round(float(np.mean(lon)), 5), round(float(np.mean(lat)), 5)]
        out["types"][t] = {"to_class": to_name, "n_found": len(found),
                           "top": found[:h_cfg["top_n"]]}
    Path(h_cfg["results"]).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print({t: [h["changed_km2"] for h in v["top"][:5]] for t, v in out["types"].items()})


if __name__ == "__main__":
    main()
