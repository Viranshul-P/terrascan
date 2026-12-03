"""Steps 10.3/10.4: score the atlas maps and the public maps on the blind check points.

    python -m src.atlas_evaluate

Check labels are TIER 1C: labelled by eye by the author's AI assistant (Claude), blind to every
model and map, from the 20 m composites. A label is a class name, `unclear` (could not tell) or
`not_blind` (the labeller had seen a map of that spot before labelling); only classes are scored.
The points are a simple random sample of Gujarat, so a
plain share of points is an unbiased estimate (overall accuracy, share of land that changed).
Areas use the error-adjusted estimator (src/atlas_area.py) with the mapped km² as strata weights.
Writes results/atlas_check.json (accuracy, baselines, change) and results/atlas_areas.json.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio

from src.atlas_area import error_adjusted
from src.atlas_grid import read_yaml
from src.atlas_labels import NO_LABEL, class_lookup
from src.atlas_predict import map_path

YEARS = ["2018", "2026"]
# (reference map, its year) scored against each check year; same year where one exists.
BASELINES = {"2018": [("impact_observatory", "2018"), ("worldcover", "2021")],
             "2026": [("impact_observatory", "2023"), ("worldcover", "2021")]}


def share_ci(hits):
    """Share of True in a simple random sample, with a 95% range (normal approximation)."""
    hits = np.asarray(hits, dtype=float)
    p, n = hits.mean(), len(hits)
    half = 1.96 * np.sqrt(p * (1 - p) / (n - 1))
    return {"share": round(float(p), 4), "ci95": round(float(half), 4), "n_points": int(n)}


def map_values(cfg, points, year):
    """Our map's class at each point (NO_LABEL if the block map is missing)."""
    out = np.full(len(points), NO_LABEL, dtype=np.int64)
    for block_id, part in points.groupby("block_id"):
        path = map_path(cfg, year, block_id)
        if path.exists():
            with rasterio.open(path) as src:
                band = src.read(1)
            out[points.index.get_indexer(part.index)] = band[part.px_row, part.px_col]
    return out


def reference_hits(raw, check, mapping, classes):
    """True where the reference map's class could mean the checked class (IO Trees counts as
    right for a mangrove point, because IO has no mangrove class: generous to IO)."""
    lut = class_lookup(mapping, classes)
    return (lut[raw] >> check) & 1 == 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default="configs/atlas.yaml")
    cfg = read_yaml(parser.parse_args().config)
    classes = cfg["classes"]
    cp = cfg["check_points"]
    points = pd.read_csv(cp["csv"]).merge(pd.read_csv(cp["labels_csv"]), on="point_id")
    ref = pd.read_csv(cp["reference_csv"])
    points = points.merge(ref, on="point_id").reset_index(drop=True)
    train_blocks = set(pd.read_csv(cfg["split_csv"]).block_id)
    mapped = json.loads(Path(cfg["mapped_areas"]).read_text(encoding="utf-8"))

    check = {"made_by": "src/atlas_evaluate.py", "labels": "tier 1C: by eye by the author's AI "
             "assistant, blind to every model and map; not human, not ground truth",
             "n_points_drawn": int(len(points)), "years": {}}
    areas = {"made_by": "src/atlas_evaluate.py", "method": "error-adjusted (Olofsson et al. 2014, "
             "map classes as strata, simple random check sample)", "unit": "km2", "years": {}}
    clear = {}
    for year in YEARS:
        label = points[f"label_{year}"]
        ok = label.isin(classes)
        clear[year] = ok
        truth = label[ok].map(classes.index).to_numpy()
        ours = map_values(cfg, points, year)[ok.to_numpy()]
        has_map = ours != NO_LABEL
        outside = ~points.block_id[ok].isin(train_blocks).to_numpy()
        result = {
            "points_labelled": int(ok.sum()),
            "points_not_scored": label[~ok].value_counts().to_dict(),  # unclear / not_blind
            "atlas_overall_accuracy": share_ci(ours[has_map] == truth[has_map]),
            "atlas_overall_accuracy_outside_training_blocks":
                share_ci((ours == truth)[has_map & outside]),
            "check_class_counts": dict(zip(classes, np.bincount(truth, minlength=8).tolist())),
            "baselines": {},
        }
        for name, ref_year in BASELINES[year]:
            raw = points.loc[ok, f"{name}_{ref_year}"].to_numpy()
            covered = raw > 0
            hits = reference_hits(raw[covered], truth[covered], cfg[name]["map"], classes)
            result["baselines"][f"{name}_{ref_year}"] = share_ci(hits)
        check["years"][year] = result

        map_km2 = [mapped["years"][year]["gujarat"][c] for c in classes]
        est = error_adjusted(map_km2, ours[has_map], truth[has_map], len(classes))
        areas["years"][year] = {
            c: {"mapped_km2": round(map_km2[i], 1), "adjusted_km2": round(float(est["area"][i]), 1),
                "ci95_km2": round(float(est["area_ci95"][i]), 1),
                "users_accuracy": round(float(est["users_accuracy"][i]), 4),
                "producers_accuracy": round(float(est["producers_accuracy"][i]), 4),
                "map_class_points": int(est["points_per_map_class"][i])}
            for i, c in enumerate(classes)}

    both = clear["2018"] & clear["2026"]
    changed = points.label_2018[both] != points.label_2026[both]
    m18, m26 = (map_values(cfg, points, y)[both.to_numpy()] for y in YEARS)
    check["change"] = {
        "real_share_changed_by_check_labels": share_ci(changed),
        "mapped_share_changed_at_the_points": share_ci(m18 != m26),
        "note": "with a few hundred points, change is a small share, so its range is wide",
    }
    Path(cfg["check_results"]).write_text(json.dumps(check, indent=1), encoding="utf-8")
    Path(cfg["area_results"]).write_text(json.dumps(areas, indent=1), encoding="utf-8")
    print(json.dumps(check, indent=1))


if __name__ == "__main__":
    main()
