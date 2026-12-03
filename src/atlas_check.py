"""Step 10.2b: picture sheets for labelling the random check points by eye (tier 1C).

    python -m src.atlas_check sheets      # imagery/atlas/check_sheets/sheet_NN.png, 10 points each
    python -m src.atlas_check reference   # public maps' class per point (run AFTER labelling)

Each row is one point: 2018 and 2026 true colour (1.3 km around the point), 2026 false colour
(near infrared as red, so plants are bright red), and a 5 km true-colour view for context. The
point's 20 m pixel is outlined. The sheets show imagery only: no model output and no reference
map, so the labels made from them are blind (CLAUDE.md tier 1C).
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import planetary_computer
import pystac_client
import rasterio
from pyproj import Transformer
from shapely.geometry import Point, shape

from src.atlas_composite import blocks_table, read_window
from src.atlas_grid import read_yaml
from src.imagery import STAC_URL

YEARS = ["2018", "2026"]
CHIP_PX, CONTEXT_PX, PER_SHEET = 64, 256, 10


def chip(cfg, blocks, year, x, y, size_px):
    """(size, size, bands) uint16 with the pixel whose top-left corner is (x, y) at [size // 2,
    size // 2]; mosaicked over the blocks, 0 = no data.
    """
    pixel = cfg["grid"]["pixel_m"]
    left, top = x - size_px // 2 * pixel, y + size_px // 2 * pixel
    return read_window(cfg, blocks, year, left, top, size_px, len(cfg["bands"]))


def true_colour(c):
    return np.clip(c[..., [2, 1, 0]] / 3000, 0, 1)  # B04, B03, B02


def false_colour(c):
    return np.clip(c[..., [3, 2, 1]] / [5000, 3000, 3000], 0, 1)  # B08, B04, B03


def pixel_corner(point, cfg):
    """The grid-CRS top-left corner of the 20 m pixel the point falls in."""
    pixel = cfg["grid"]["pixel_m"]
    return point.block_x_min + point.px_col * pixel, point.block_y_max - point.px_row * pixel


def sheets(cfg):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Rectangle

    blocks = blocks_table(cfg)
    points = pd.read_csv(cfg["check_points"]["csv"]).merge(
        blocks[["block_id", "x_min", "y_max"]].rename(
            columns={"x_min": "block_x_min", "y_max": "block_y_max"}), on="block_id")
    out = Path(cfg["check_points"]["sheet_dir"])
    out.mkdir(parents=True, exist_ok=True)
    for first in range(0, len(points), PER_SHEET):
        part = points.iloc[first:first + PER_SHEET]
        fig, axes = plt.subplots(len(part), 4, figsize=(8, 2.1 * len(part)), squeeze=False)
        for ax_row, point in zip(axes, part.itertuples()):
            x, y = pixel_corner(point, cfg)
            near = {yr: chip(cfg, blocks, yr, x, y, CHIP_PX) for yr in YEARS}
            wide = chip(cfg, blocks, "2026", x, y, CONTEXT_PX)
            panels = [(true_colour(near["2018"]), "2018"), (true_colour(near["2026"]), "2026"),
                      (false_colour(near["2026"]), "2026 NIR"), (true_colour(wide), "2026, 5 km")]
            for ax, (image, title) in zip(ax_row, panels):
                ax.imshow(image, interpolation="nearest")
                size = image.shape[0]
                ax.add_patch(Rectangle((size // 2 - 0.5, size // 2 - 0.5), 1, 1, fill=False,
                                       edgecolor="yellow" if size == CHIP_PX else "red", lw=1))
                ax.set_title(f"{point.point_id} {title}", fontsize=7)
                ax.set_axis_off()
            # the 1.3 km chip's outline inside the 5 km view
            off = CONTEXT_PX // 2 - CHIP_PX // 2 - 0.5
            ax_row[3].add_patch(Rectangle((off, off), CHIP_PX, CHIP_PX, fill=False,
                                          edgecolor="white", lw=0.6))
        fig.tight_layout()
        fig.savefig(out / f"sheet_{first // PER_SHEET:02d}.png", dpi=90)
        plt.close(fig)
        print(f"sheet {first // PER_SHEET:02d}", flush=True)


REFERENCE_MAPS = [("worldcover", "2021"), ("impact_observatory", "2018"),
                  ("impact_observatory", "2023")]  # IO's newest year; 2026 has none


def sample_points(source, year, lon, lat):
    """The source map's raw value at each lon/lat point (0 where no tile covers it)."""
    catalog = pystac_client.Client.open(STAC_URL, modifier=planetary_computer.sign_inplace)
    bbox = [min(lon), min(lat), max(lon), max(lat)]
    items = list(catalog.search(collections=[source["collection"]], bbox=bbox,
                                datetime=year).items())
    values = np.zeros(len(lon), dtype=np.uint8)
    for item in items:
        inside = [i for i, (x, y) in enumerate(zip(lon, lat))
                  if values[i] == 0 and shape(item.geometry).contains(Point(x, y))]
        if not inside:
            continue
        with rasterio.open(item.assets[source["asset"]].href) as src:
            to_src = Transformer.from_crs("EPSG:4326", src.crs, always_xy=True)
            xs, ys = to_src.transform(lon[inside], lat[inside])
            values[inside] = [v[0] for v in src.sample(zip(xs, ys))]
    return values


def reference(cfg):
    """Raw class of each public map at each check point -> check_points.reference_csv.

    Run only after the tier-1C labels exist, so the labeller never sees these values.
    """
    if not Path(cfg["check_points"]["labels_csv"]).exists():
        raise SystemExit("label the check points first (blind), then sample the reference maps")
    points = pd.read_csv(cfg["check_points"]["csv"])
    out = points[["point_id"]].copy()
    for name, year in REFERENCE_MAPS:
        out[f"{name}_{year}"] = sample_points(cfg[name], year, points.lon.to_numpy(),
                                              points.lat.to_numpy())
    out.to_csv(cfg["check_points"]["reference_csv"], index=False)
    print(out.describe().T[["count", "min", "max"]])


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/atlas.yaml")
    parser.add_argument("cmd", choices=["sheets", "reference"])
    args = parser.parse_args()
    cfg = read_yaml(args.config)
    sheets(cfg) if args.cmd == "sheets" else reference(cfg)


if __name__ == "__main__":
    main()
