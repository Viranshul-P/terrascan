"""Step 10.2a: train / val blocks and their tier-2 reference labels (agreement of two public maps).

    python -m src.atlas_labels split      # data/splits/atlas_blocks.csv
    python -m src.atlas_labels labels     # one label GeoTIFF per train/val block, resumable
    python -m src.atlas_labels summary    # class counts per split -> results/atlas_labels.json
    python -m src.atlas_labels points     # random check points (10.2b), data/splits/

Labels are TIER 2 (noisy reference, CLAUDE.md): a pixel is labelled only where ESA WorldCover
2021 and Impact Observatory's 2021 map agree after mapping both to the 8 atlas classes. They are
for training and model choice only, never treated as truth.
"""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import planetary_computer
import pystac_client
import rasterio
import shapely
from pyproj import Transformer
from rasterio.enums import Resampling
from shapely.geometry import shape

from src.atlas_composite import block_grid, block_lonlat, blocks_table, read_band
from src.atlas_grid import read_json, read_yaml, to_crs
from src.imagery import STAC_URL

NO_LABEL = 255


def split_blocks(blocks, split_cfg, seed):
    """Seeded train / val split by groups of blocks, with a one-block gap.

    Whole groups (group_blocks x group_blocks) go to val, so val is far from most train blocks;
    train blocks touching a val block (8 neighbours) are dropped. Returns block_id, split.
    """
    rng = np.random.default_rng(seed)
    cand = blocks[blocks.frac_inside >= split_cfg["min_frac_inside"]].copy()
    size = split_cfg["group_blocks"]
    cand["group"] = (cand.row // size).astype(str) + "_" + (cand.col // size).astype(str)
    groups = sorted(cand.group.unique())
    val_groups = set(rng.choice(groups, round(len(groups) * split_cfg["val_share"]),
                                replace=False))
    val = cand[cand.group.isin(val_groups)]
    near_val = {(r + dr, c + dc) for r, c in zip(val.row, val.col)
                for dr in (-1, 0, 1) for dc in (-1, 0, 1)}
    train = cand[~cand.group.isin(val_groups)
                 & ~pd.Series(list(zip(cand.row, cand.col)), index=cand.index).isin(near_val)]
    train = train.sample(min(split_cfg["n_train"], len(train)), random_state=seed)
    val = val.sample(min(split_cfg["n_val"], len(val)), random_state=seed)
    return pd.concat([train.assign(split="train"), val.assign(split="val")])[
        ["block_id", "split"]].reset_index(drop=True)


def class_lookup(mapping, classes):
    """256-entry table: source value -> bit mask of the atlas classes it could mean."""
    lut = np.zeros(256, dtype=np.uint8)
    for value, names in mapping.items():
        for name in names:
            lut[int(value)] |= 1 << classes.index(name)
    return lut


def agreement(worldcover, io, wc_lut, io_lut):
    """Atlas class index where both maps allow exactly one shared class, else NO_LABEL."""
    shared = wc_lut[worldcover] & io_lut[io]
    label = np.full(shared.shape, NO_LABEL, dtype=np.uint8)
    for i in range(8):
        label[shared == 1 << i] = i
    return label


def read_reference(source, bbox, year, grid):
    """One reference map on the block grid (mode resampling), mosaicked over its tiles; 0 = none."""
    catalog = pystac_client.Client.open(STAC_URL, modifier=planetary_computer.sign_inplace)
    items = catalog.search(collections=[source["collection"]], bbox=bbox, datetime=year).items()
    out = None
    for item in items:
        # native_m = the grid's own pixel size, so the full-resolution map is read (no overview)
        part = read_band(item.assets[source["asset"]].href, grid[1].a, grid, Resampling.mode)
        out = part if out is None else np.where(out == 0, part, out)
    if out is None:
        raise RuntimeError(f"no {source['collection']} item for {bbox} in {year}")
    return out


def label_path(cfg, block_id):
    return Path(cfg["label_dir"]) / f"{block_id}.tif"


def save_label(path, label, grid):
    crs, transform, size = grid
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with rasterio.open(tmp, "w", driver="GTiff", width=size, height=size, count=1, dtype="uint8",
                       crs=crs, transform=transform, nodata=NO_LABEL, compress="deflate",
                       tiled=True, blockxsize=256, blockysize=256) as dst:
        dst.write(label, 1)
    tmp.replace(path)


def label_block(block, cfg):
    """Write one block's label file; returns how many pixels each map had and how many agreed."""
    grid, bbox = block_grid(block, cfg), block_lonlat(block, cfg)
    year = cfg["reference_year"]
    wc = read_reference(cfg["worldcover"], bbox, year, grid)
    io = read_reference(cfg["impact_observatory"], bbox, year, grid)
    classes = cfg["classes"]
    wc_lut = class_lookup(cfg["worldcover"]["map"], classes)
    io_lut = class_lookup(cfg["impact_observatory"]["map"], classes)
    label = agreement(wc, io, wc_lut, io_lut)
    save_label(label_path(cfg, block["block_id"]), label, grid)
    both = (wc_lut[wc] > 0) & (io_lut[io] > 0)
    return {"block_id": block["block_id"], "px_both_mapped": int(both.sum()),
            "px_agree": int((label != NO_LABEL).sum())}


def labels(cfg, workers=8):
    split = pd.read_csv(cfg["split_csv"])
    blocks = blocks_table(cfg).set_index("block_id", drop=False).loc[split.block_id]
    todo = [b for _, b in blocks.iterrows() if not label_path(cfg, b["block_id"]).exists()]
    print(f"{len(blocks) - len(todo)} of {len(blocks)} label blocks done", flush=True)
    log = Path(cfg["label_dir"]) / "manifest.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(workers) as pool, open(log, "a", encoding="utf-8") as f:
        for n, row in enumerate(pool.map(lambda b: label_block(b, cfg), todo), start=1):
            f.write(json.dumps(row) + "\n")
            f.flush()
            print(f"{n}/{len(todo)} {row['block_id']}", flush=True)


def summary(cfg):
    """Pixel count per class and split, and the agreement rate of the two maps."""
    split = pd.read_csv(cfg["split_csv"])
    rows = {}
    for line in (Path(cfg["label_dir"]) / "manifest.jsonl").read_text("utf-8").splitlines():
        row = json.loads(line)
        rows[row["block_id"]] = row
    out = {"made_by": "src/atlas_labels.py summary", "config": "configs/atlas.yaml",
           "tier": "2 (noisy reference: agreement of ESA WorldCover 2021 and Impact Observatory "
                   "2021; never ground truth)", "classes": cfg["classes"], "splits": {}}
    for name, part in split.groupby("split"):
        counts = np.zeros(len(cfg["classes"]), dtype=np.int64)
        for block_id in part.block_id:
            with rasterio.open(label_path(cfg, block_id)) as src:
                counts += np.bincount(src.read(1).ravel(), minlength=256)[:len(counts)]
        both = sum(rows[b]["px_both_mapped"] for b in part.block_id)
        agree = sum(rows[b]["px_agree"] for b in part.block_id)
        out["splits"][name] = {
            "blocks": len(part), "labelled_px": int(counts.sum()),
            "agreement_rate": round(agree / both, 4),
            "px_per_class": dict(zip(cfg["classes"], counts.tolist())),
            "share_per_class": dict(zip(cfg["classes"],
                                        np.round(counts / counts.sum(), 4).tolist())),
        }
    Path(cfg["label_results"]).write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out, indent=1))


def draw_points(area, n, seed):
    """n points spread uniformly over area (grid-CRS shapely geometry), by seeded rejection."""
    rng = np.random.default_rng(seed)
    west, south, east, north = area.bounds
    xs, ys = [], []
    while len(xs) < n:
        x, y = rng.uniform(west, east, 4 * n), rng.uniform(south, north, 4 * n)
        keep = shapely.contains_xy(area, x, y)
        xs.extend(x[keep]), ys.extend(y[keep])
    return np.array(xs[:n]), np.array(ys[:n])


def locate(xs, ys, blocks, cfg):
    """Block id and pixel (row, col) inside it of each grid-CRS point.

    A block's top-left corner is x0 + col * size, y0 - row * size (atlas_grid.make_blocks).
    Raises KeyError for a point outside every block.
    """
    g = cfg["grid"]
    size = g["block_px"] * g["pixel_m"]
    first = blocks.iloc[0]
    x0, y0 = first.x_min - first.col * size, first.y_max + first.row * size
    down, right = y0 - ys, xs - x0  # metres from the grid's north-west corner
    by_rc = blocks.set_index(["row", "col"]).block_id
    ids = [by_rc.loc[(r, c)] for r, c in zip(down // size, right // size)]
    px_row = (down % size // g["pixel_m"]).astype(int)
    px_col = (right % size // g["pixel_m"]).astype(int)
    return ids, px_row, px_col


def points(cfg):
    state = shape(read_json(Path(cfg["boundary"]["out_dir"]) / "gujarat.geojson")
                  ["features"][0]["geometry"])
    xs, ys = draw_points(to_crs(state, cfg["grid"]["crs"]), cfg["check_points"]["n"], cfg["seed"])
    ids, px_row, px_col = locate(xs, ys, blocks_table(cfg), cfg)
    to_lonlat = Transformer.from_crs(cfg["grid"]["crs"], "EPSG:4326", always_xy=True)
    lon, lat = to_lonlat.transform(xs, ys)
    table = pd.DataFrame({"point_id": [f"p{i:04d}" for i in range(len(xs))], "x": xs.round(1),
                          "y": ys.round(1), "lon": np.round(lon, 6), "lat": np.round(lat, 6),
                          "block_id": ids, "px_row": px_row, "px_col": px_col})
    table.to_csv(cfg["check_points"]["csv"], index=False)
    print(f"{len(table)} points in {table.block_id.nunique()} blocks")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/atlas.yaml")
    parser.add_argument("cmd", choices=["split", "labels", "summary", "points"])
    args = parser.parse_args()
    cfg = read_yaml(args.config)
    if args.cmd == "split":
        split = split_blocks(blocks_table(cfg), cfg["split"], cfg["seed"])
        split.to_csv(cfg["split_csv"], index=False)
        print(split.split.value_counts().to_dict())
    elif args.cmd == "points":
        points(cfg)
    elif args.cmd == "labels":
        labels(cfg)
    else:
        summary(cfg)


if __name__ == "__main__":
    main()
