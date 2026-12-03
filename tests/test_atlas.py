"""Phase 10 (Gujarat Land Atlas) helpers. No network: scenes and shapes are made up here."""

import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import rasterio
import torch
from shapely.geometry import Point, box, mapping

from src.atlas_composite import (
    block_grid,
    extrapolate,
    overview_level,
    pick_scenes,
    read_manifest,
    save_block,
    scene_mask,
    year_summary,
)
from src.atlas_grid import districts_inside, make_blocks, pick_state, to_crs
from src.atlas_labels import (
    NO_LABEL,
    agreement,
    class_lookup,
    draw_points,
    locate,
    split_blocks,
)
from src.composite import median_composite

CFG = {"grid": {"crs": "EPSG:32643", "pixel_m": 20, "block_px": 500}}


def feature(name, geom):
    return {"type": "Feature", "properties": {"shapeName": name}, "geometry": mapping(geom)}


def test_make_blocks_aligned_and_touching_only():
    # An L-shaped area: the top-right 10 km cell is empty and must be left out (no buffer).
    area = box(0, 0, 20_000, 10_000).union(box(0, 10_000, 10_000, 20_000))
    blocks = make_blocks(area, 10_000, buffer_m=0)
    assert set(blocks.block_id) == {"r000_c000", "r001_c000", "r001_c001"}
    assert (blocks.x_min % 10_000 == 0).all() and (blocks.y_max % 10_000 == 0).all()
    assert blocks.set_index("block_id").loc["r000_c000", "y_max"] == 20_000  # row 0 = north
    assert (blocks.frac_inside == 1).all()


def test_make_blocks_fraction_inside_and_buffer():
    area = box(2_500, 3_500, 7_500, 6_500)  # 5 x 3 km in the middle of one block
    blocks = make_blocks(area, 10_000, buffer_m=3_000)
    # The 3 km buffer stays inside the block's row but reaches the blocks west and east of it.
    assert blocks.x_min.tolist() == [-10_000, 0, 10_000]
    assert blocks.frac_inside.tolist() == [0, 0.15, 0]


def test_pick_state_and_districts():
    states = {"features": [feature("Gujarat", box(0, 0, 10, 10)),
                           feature("Goa", box(20, 0, 21, 1))]}
    state = pick_state(states, "Gujarat")
    districts = {"features": [feature("in", box(1, 1, 2, 2)), feature("out", box(20, 0, 21, 1)),
                              feature("edge", box(9, 0, 10.5, 1))]}  # centre still inside
    names = [f["properties"]["shapeName"] for f in districts_inside(districts, box(0, 0, 10, 10))]
    assert state["properties"]["shapeName"] == "Gujarat" and names == ["in", "edge"]


def test_to_crs_uses_utm_metres():
    # 75 E is the centre of UTM zone 43: easting 500 km there.
    x, _ = to_crs(box(74.999, 22.999, 75.001, 23.001), "EPSG:32643").centroid.coords[0]
    assert abs(x - 500_000) < 1


def test_overview_level():
    assert overview_level(10, 10) is None
    assert overview_level(20, 20) is None
    assert overview_level(10, 20) == 0  # first overview = 2x coarser
    assert overview_level(10, 40) == 1


def test_scene_mask_drops_cloud_shadow_and_empty_pixels():
    bands = np.ones((2, 2, 6), dtype=np.uint16)
    bands[1, 1, 3] = 0  # one band without data
    scl = np.array([[4, 9], [3, 5]])  # vegetation, cloud high, shadow, bare
    mask = scene_mask(bands, scl, bad=[0, 1, 3, 8, 9, 10])
    assert mask.tolist() == [[True, False], [False, False]]


def scene(item_id, date, cloud, geom, generated="2026-01-01"):
    props = {"datetime": date + "T05:00:00Z", "eo:cloud_cover": cloud,
             "s2:generation_time": generated}
    return SimpleNamespace(id=item_id, properties=props, geometry=mapping(geom))


def test_pick_scenes_one_per_date_whole_block_first():
    bbox = [0, 0, 1, 1]
    full, half = box(-1, -1, 2, 2), box(0.5, -1, 2, 2)
    items = [
        scene("d1_tileA", "2026-01-01", 5, full),
        scene("d1_tileB", "2026-01-01", 1, half),        # clearer, but does not cover the block
        scene("d2_old", "2026-01-11", 0, full, "2026-01-12"),
        scene("d2_new", "2026-01-11", 0, full, "2026-03-01"),  # re-processed copy wins the tie
        scene("d3_partial", "2026-01-21", 0, half),
    ]
    picked = [i.id for i in pick_scenes(items, bbox, max_scenes=3)]
    assert picked == ["d2_new", "d1_tileA", "d3_partial"]
    assert [i.id for i in pick_scenes(items, bbox, max_scenes=1)] == ["d2_new"]


def test_pick_scenes_more_coverage_beats_a_clear_sliver():
    bbox = [0, 0, 1, 1]
    items = [scene("sliver", "2026-01-01", 0, box(0.99, 0, 2, 1)),
             scene("half", "2026-01-11", 5, box(0.5, 0, 2, 1))]
    assert [i.id for i in pick_scenes(items, bbox, max_scenes=2)] == ["half", "sliver"]


def test_median_composite_many_bands():
    a = np.full((2, 2, 6), 100.0)
    b = np.full((2, 2, 6), 300.0)
    c = np.full((2, 2, 6), 200.0)
    masks = [np.ones((2, 2), bool)] * 3
    masks[2] = np.array([[True, True], [True, False]])
    out, has = median_composite([a, b, c], masks)
    assert out.shape == (2, 2, 6) and has.all()
    assert out[0, 0, 5] == 200 and out[1, 1, 0] == 200  # median of 3, and mean of 2 = 200


def test_save_block_round_trip(tmp_path):
    block = pd.Series({"block_id": "r000_c000", "x_min": 250_000.0, "y_max": 2_550_000.0})
    grid = block_grid(block, {**CFG, "grid": {**CFG["grid"], "block_px": 4}})
    composite = np.arange(4 * 4 * 2, dtype=np.uint16).reshape(4, 4, 2)
    count = np.full((4, 4), 3, dtype=np.uint16)
    path = tmp_path / "2026" / "r000_c000.tif"
    save_block(path, composite, count, grid, ["B04", "B08"])
    with rasterio.open(path) as src:
        assert src.descriptions == ("B04", "B08", "clear_count")
        assert src.transform.c == 250_000 and src.transform.f == 2_550_000 and src.res == (20, 20)
        assert (src.read(1) == composite[..., 0]).all() and (src.read(3) == 3).all()
    assert not list(tmp_path.rglob("*.tmp"))


def test_manifest_latest_row_wins_and_summary(tmp_path):
    cfg = {"composite_dir": str(tmp_path)}
    (tmp_path / "2026").mkdir()
    good = {"block_id": "a", "seconds": 20.0, "mb_on_disk": 2.0, "tries": 1, "scenes": [1, 2],
            "frac_no_clear_scene": 0.0}
    rows = [{"block_id": "a", "error": "timeout", "tries": 3}, good,
            {"block_id": "b", "error": "timeout", "tries": 3}]
    (tmp_path / "2026" / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    latest = read_manifest(cfg, "2026")
    assert latest["a"] == good
    s = year_summary(latest)
    assert s["blocks_done"] == 1 and s["blocks_failed"] == 1 and s["gb_on_disk"] == 0.0


def test_extrapolate_straight_line():
    runs = [{"blocks": 10, "wall_seconds": 100.0, "mb_received_laptop": 500.0},
            {"blocks": 10, "wall_seconds": 300.0, "mb_received_laptop": 1500.0}]
    years = {"2026": {"blocks_done": 20, "gb_on_disk": 0.05}}
    est = extrapolate(runs, n_blocks=360, n_years=9, years=years)
    assert est["wall_seconds_per_block"] == 20 and est["mb_downloaded_per_block"] == 100
    assert est["hours_one_year"] == 2 and est["hours_all_years"] == 18
    assert est["gb_downloaded_all_years"] == 324 and est["mb_on_disk_per_block"] == 2.5
    assert extrapolate([], 360, 9, years) is None


CLASSES = ["Water", "Trees", "Mangroves", "Wetland", "Cropland", "Built-up", "Bare", "Rangeland"]


def test_agreement_uses_could_mean_sets():
    wc_lut = class_lookup({10: ["Trees"], 95: ["Mangroves"], 40: ["Cropland"]}, CLASSES)
    io_lut = class_lookup({2: ["Trees", "Mangroves"], 5: ["Cropland"]}, CLASSES)
    wc = np.array([[10, 95, 40, 40, 70]])
    io = np.array([[2, 2, 5, 2, 5]])
    # trees/trees, mangroves/"trees" (IO has no mangroves), crop/crop, crop vs trees, unmapped
    assert agreement(wc, io, wc_lut, io_lut).tolist() == [[1, 2, 4, NO_LABEL, NO_LABEL]]


def test_split_blocks_whole_groups_and_gap():
    rows = [{"block_id": f"r{r}_c{c}", "row": r, "col": c, "frac_inside": 1.0}
            for r in range(20) for c in range(20)]
    cfg = {"min_frac_inside": 0.5, "group_blocks": 5, "val_share": 0.25, "n_train": 1000,
           "n_val": 1000}
    split = split_blocks(pd.DataFrame(rows), cfg, seed=42).merge(pd.DataFrame(rows))
    val, train = split[split.split == "val"], split[split.split == "train"]
    assert len(val) == 4 * 25  # 4 of 16 groups, whole
    for _, t in train.iterrows():  # no train block touches a val block
        assert ((val.row - t.row).abs().gt(1) | (val.col - t.col).abs().gt(1)).all()


def test_draw_points_inside_and_locate_pixels():
    area = box(0, 0, 20_000, 10_000).union(box(0, 10_000, 10_000, 20_000))
    xs, ys = draw_points(area, 200, seed=1)
    assert len(xs) == 200 and all(area.contains(Point(x, y)) for x, y in zip(xs, ys))
    blocks = make_blocks(area, 10_000, buffer_m=0)
    cfg = {"grid": {"pixel_m": 20, "block_px": 500}}
    ids, rows, cols = locate(np.array([5, 19_999.0]), np.array([19_990.0, 1]), blocks, cfg)
    assert ids == ["r000_c000", "r001_c001"]
    assert rows.tolist() == [0, 499] and cols.tolist() == [0, 499]


def test_random_crops_keep_labels_aligned_with_pixels():
    from src.atlas_train import random_crops
    rng = np.random.default_rng(0)
    x = rng.integers(1, 5000, (3, 6, 40, 40)).astype(np.uint16)
    y = (x[:, 0] % 7).astype(np.uint8)  # label is a function of the pixel, so it must follow it
    xb, yb = random_crops(x, y, n=20, size=16, rng=rng)
    assert xb.shape == (20, 6, 16, 16) and yb.shape == (20, 16, 16)
    assert torch.equal(xb[:, 0] % 7, yb)


def test_confusion_and_scores_skip_unlabelled():
    from src.atlas_train import confusion, scores
    target = np.array([0, 0, 1, 1, NO_LABEL])
    pred = np.array([0, 1, 1, 1, 0])
    m = confusion(pred, target, 2)
    assert m.tolist() == [[1, 1], [0, 2]]
    s = scores(m, ["a", "b"])
    assert s["agreement"] == 0.75 and s["f1_per_class"] == {"a": round(2 / 3, 4), "b": 0.8}


def test_band_stats_ignore_empty_pixels_and_pad():
    from src.atlas_train import band_stats, pad_to
    x = np.zeros((1, 2, 2, 2), dtype=np.uint16)
    x[0, :, 0, :] = [[1000, 3000], [2000, 2000]]  # row 1 has no data
    mean, std = band_stats(x)
    assert np.allclose(mean, [0.2, 0.2]) and np.allclose(std, [0.1, 0.0])
    assert pad_to(torch.zeros(1, 2, 500, 500)).shape[-2:] == (512, 512)


def test_chip_puts_the_point_pixel_in_the_middle(tmp_path):
    from src.atlas_check import chip
    cfg = {"grid": {"pixel_m": 20, "block_px": 8, "crs": "EPSG:32643"}, "bands": ["B02"],
           "composite_dir": str(tmp_path)}
    blocks = pd.DataFrame([{"block_id": "r000_c000", "x_min": 0.0, "y_max": 160.0},
                           {"block_id": "r000_c001", "x_min": 160.0, "y_max": 160.0}])
    for i, b in blocks.iterrows():  # pixel value = 100 * global column + row + 1
        cols = np.arange(8) + 8 * i
        values = (100 * cols[None, :] + np.arange(8)[:, None] + 1).astype(np.uint16)
        save_block(tmp_path / "2026" / f"{b.block_id}.tif", values[..., None],
                   np.ones((8, 8), np.uint16), block_grid(b, cfg), ["B02"])
    # pixel at global column 8 (first of the 2nd block), row 3: top-left corner (160, 100)
    c = chip(cfg, blocks, "2026", 160.0, 100.0, 4)
    assert c[2, 2, 0] == 100 * 8 + 3 + 1   # crosses the block edge, point pixel at [2, 2]
    assert c[0, 0, 0] == 100 * 6 + 1 + 1


class BandZeroIsWater(torch.nn.Module):
    """Fake 2-class model: class 0 where band 0 is bright, else class 1 (no learning)."""

    def forward(self, x):
        return torch.cat([x[:, :1], -x[:, :1]], 1)


def test_predict_block_keeps_the_middle_aligned(tmp_path):
    from src.atlas_predict import predict_block
    cfg = {"grid": {"pixel_m": 20, "block_px": 8, "crs": "EPSG:32643"}, "bands": ["B02"],
           "composite_dir": str(tmp_path)}
    blocks = pd.DataFrame([{"block_id": "r000_c000", "x_min": 0.0, "y_max": 160.0}])
    values = np.full((8, 8, 1), 1000, np.uint16)
    values[2, 5] = 9000  # one bright pixel
    count = np.ones((8, 8), np.uint16)
    count[7, 7] = 0  # never clear
    save_block(tmp_path / "2026" / "r000_c000.tif", values, count, block_grid(blocks.iloc[0], cfg),
               ["B02"])
    classes, conf = predict_block(BandZeroIsWater(), blocks.iloc[0], cfg, blocks, "2026",
                                  [0.5], [0.1], torch.device("cpu"))
    assert classes.shape == (8, 8) and classes[2, 5] == 0 and classes[0, 0] == 1
    assert classes[7, 7] == NO_LABEL and conf[7, 7] == 0 and conf[2, 5] == 100


def test_class_weights_commonest_is_one_and_capped():
    from src.atlas_train import class_weights
    y = np.array([0] * 400 + [1] * 100 + [2] * 1 + [NO_LABEL] * 50, dtype=np.uint8)
    w = class_weights(y, 4, cap=10)
    assert w[0] == 1 and np.isclose(w[1], 2) and w[2] == 10 and w[3] == 10  # 20 and absent capped


def test_block_km2_true_area_shrinks_away_from_zone_centre():
    from src.atlas_areas import block_km2
    cfg = {"grid": {"crs": "EPSG:32643", "pixel_m": 20, "block_px": 500}}
    centre = block_km2({"x_min": 495_000.0, "y_max": 2_550_000.0}, cfg)  # 75 E
    west = block_km2({"x_min": 100_000.0, "y_max": 2_550_000.0}, cfg)    # about 71 E
    assert abs(centre - 100 / 0.9996 ** 2) < 0.01  # grid metres = 0.9996 true metres at 75 E
    assert west < centre - 0.3  # the grid stretches away from 75 E, so true area is smaller


def test_district_raster_and_pair_counts():
    from src.atlas_areas import count_pairs, district_raster
    grid = ("EPSG:32643", rasterio.transform.from_origin(0, 40, 10, 10), 4)
    d = district_raster([box(0, 20, 20, 40), box(20, 0, 40, 20)], grid)
    assert d.tolist() == [[1, 1, 0, 0], [1, 1, 0, 0], [0, 0, 2, 2], [0, 0, 2, 2]]
    m = np.array([[0, 1, 1, 1], [0, 0, 1, 1], [1, 1, 1, 0], [1, 1, 1, 1]])
    assert count_pairs(d, m, 3, 2).tolist() == [[0, 8], [3, 1], [1, 3]]  # row 0 = no district


def test_changed_into_cell_shares_and_hotspots():
    from src.atlas_hotspots import cell_shares, changed_into, find_hotspots
    before = np.array([[4, 4, 5, NO_LABEL], [4, 4, 4, 4]])
    after = np.array([[5, 4, 5, 5], [5, 5, 4, 4]])
    mask = changed_into(before, after, 5)  # already built-up and no-data pixels do not count
    assert mask.tolist() == [[True, False, False, False], [True, True, False, False]]
    assert cell_shares(mask, 2).tolist() == [[0.75, 0.0]]
    share = np.zeros((6, 6))
    share[0:2, 0:2] = 0.5   # 4 touching cells
    share[2, 2] = 1.0       # touches the group diagonally, so it joins it
    share[5, 5] = 1.0       # alone: smaller than min_cells
    found = find_hotspots(share, np.full((6, 6), 0.04), min_share=0.25, min_cells=4)
    assert len(found) == 1 and found[0]["cells"] == 5
    assert np.isclose(found[0]["changed_km2"], (4 * 0.5 + 1.0) * 0.04)
    assert found[0]["cell_box"] == [0, 0, 3, 3]


def test_share_ci_and_reference_hits():
    from src.atlas_evaluate import reference_hits, share_ci
    s = share_ci([True] * 8 + [False] * 2)
    assert s["share"] == 0.8 and np.isclose(s["ci95"], round(1.96 * np.sqrt(0.16 / 9), 4))
    io_map = {2: ["Trees", "Mangroves"], 5: ["Cropland"]}
    hits = reference_hits(np.array([2, 2, 5, 5]), np.array([2, 4, 4, 1]), io_map, CLASSES)
    assert hits.tolist() == [True, False, True, False]  # IO Trees counts for a mangrove point
