"""Step 10.1: the Gujarat boundary, its districts, and the statewide grid of 10 x 10 km blocks.

    python -m src.atlas_grid --config configs/atlas.yaml

Downloads the geoBoundaries India state and district files once (URLs in the config), keeps
Gujarat and the districts whose centre lies in it, and cuts a UTM 43N grid into square blocks.
A block is kept if it touches Gujarat (plus a small buffer). Writes data/atlas/gujarat.geojson,
districts.geojson, blocks.csv and a summary in results/atlas_grid.json.
"""

import argparse
import json
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
import yaml
from pyproj import Geod, Transformer
from shapely.geometry import box, shape

LONLAT = "EPSG:4326"


def read_yaml(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def download_once(url, folder):
    """Save url into folder (skip if already there). Returns the file path."""
    path = Path(folder) / url.rsplit("/", 1)[-1]
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        # The default Python agent gets HTTP 403 from this server; a plain client name works.
        request = urllib.request.Request(url, headers={"User-Agent": "terrascan-atlas"})
        with urllib.request.urlopen(request, timeout=300) as response:
            path.write_bytes(response.read())
    return path


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def pick_state(states, name):
    """The one state feature whose shapeName is name."""
    found = [f for f in states["features"] if f["properties"]["shapeName"] == name]
    if len(found) != 1:
        raise ValueError(f"expected one state called {name}, found {len(found)}")
    return found[0]


def districts_inside(districts, state_shape):
    """District features whose representative point lies inside the state."""
    return [f for f in districts["features"]
            if state_shape.contains(shape(f["geometry"]).representative_point())]


def to_crs(geom, crs):
    """A lon/lat shapely geometry in another CRS."""
    project = Transformer.from_crs(LONLAT, crs, always_xy=True).transform
    return shapely.transform(geom, lambda xy: np.column_stack(project(xy[:, 0], xy[:, 1])))


def block_id(row, col):
    return f"r{row:03d}_c{col:03d}"


def make_blocks(area, size_m, buffer_m):
    """Square blocks on a grid aligned to multiples of size_m that touch area grown by buffer_m.

    area: shapely geometry in the grid CRS. Returns a DataFrame: block_id, row, col, x_min, y_max
    (the block's top-left corner, metres) and frac_inside (share of the block inside area).
    Rows count down from the north edge, columns from the west edge: (0, 0) is the north-west.
    """
    grown = area.buffer(buffer_m)
    west, south, east, north = grown.bounds
    x0 = (west // size_m) * size_m
    y0 = -((-north) // size_m) * size_m  # north edge rounded up
    rows, cols = int(-((south - y0) // size_m)), int(-((x0 - east) // size_m))
    out = []
    for r in range(rows):
        for c in range(cols):
            x_min, y_max = x0 + c * size_m, y0 - r * size_m
            cell = box(x_min, y_max - size_m, x_min + size_m, y_max)
            if cell.intersection(grown).area > 0:  # real overlap, not just a shared edge
                frac = round(cell.intersection(area).area / cell.area, 4)
                out.append({"block_id": block_id(r, c), "row": r, "col": c, "x_min": x_min,
                            "y_max": y_max, "frac_inside": frac})
    return pd.DataFrame(out)


def feature_collection(features):
    return json.dumps({"type": "FeatureCollection", "features": features})


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/atlas.yaml")
    cfg = read_yaml(parser.parse_args().config)
    b, g = cfg["boundary"], cfg["grid"]

    states = read_json(download_once(b["states_url"], b["download_dir"]))
    districts = read_json(download_once(b["districts_url"], b["download_dir"]))
    state = pick_state(states, b["state_name"])
    state_shape = shape(state["geometry"])
    inside = districts_inside(districts, state_shape)

    out = Path(b["out_dir"])
    out.mkdir(parents=True, exist_ok=True)
    (out / "gujarat.geojson").write_text(feature_collection([state]), encoding="utf-8")
    (out / "districts.geojson").write_text(feature_collection(inside), encoding="utf-8")

    area = to_crs(state_shape, g["crs"])
    blocks = make_blocks(area, g["block_px"] * g["pixel_m"], g["buffer_m"])
    blocks.to_csv(out / "blocks.csv", index=False)
    geodesic_m2 = abs(Geod(ellps="WGS84").geometry_area_perimeter(state_shape)[0])
    summary = {
        "made_by": "src/atlas_grid.py", "config": "configs/atlas.yaml",
        "state": b["state_name"],
        "state_area_km2_geodesic": round(geodesic_m2 / 1e6),
        "state_area_km2_in_grid_crs": round(area.area / 1e6),
        "districts": len(inside), "blocks": len(blocks),
        "blocks_fully_inside": int((blocks.frac_inside == 1).sum()),
        "bounds_lonlat": [round(v, 3) for v in state_shape.bounds],
        "note": "Boundary: geoBoundaries IND ADM1 (DataMeet, 2011). Grid CRS areas are a little "
                "too large in the far west (outside UTM zone 43); use the geodesic area.",
    }
    Path("results/atlas_grid.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
