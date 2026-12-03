# Product

<!-- impeccable:product-schema 1 -->

Rewritten by Claude on 2026-12-03 for Phase 10 (Gujarat Land Atlas), from the user's direction of 2026-12-01
("a bold, creative, fun-to-use website"; friends called the old site vague and basic). It replaces the 5.3a brief
(Apple-like restraint, four cities). Under CLAUDE.md "Who does what", Claude made every choice below.

## Platform

web

## Stack
Vite + React + TypeScript + MapLibre GL, in `web/`. Plain CSS with custom properties, no Tailwind (kept from 5.3a).
Map data as PMTiles / static files (step 10.6); large files on Hugging Face if the site host can't hold them. Free
tiers only. No live API is needed for the atlas.

## Users
First: recruiters and engineers who give the site 30 to 60 seconds and judge whether the work is real. Second:
people from Gujarat who want to see their own district change.

## Product Purpose
The Gujarat Land Atlas: a land-cover map of the whole state at 20 m, for every dry season from 2018 to 2026, made by
the project's own segmentation model, checked against a random statewide sample, with areas per district given as
honest ± ranges. Success: after one minute a visitor remembers "every field, town and salt flat in Gujarat, mapped
year by year, and it tells you how sure it is".

## Positioning
Global 10 m land-cover maps already exist (ESA WorldCover, Impact Observatory, Dynamic World), so the atlas never
claims to be the first or the best. What it adds: one state, every year in one consistent series, areas with
error-adjusted ranges from a random check sample, and the change made easy to explore.

## Personality
Bold and playful, not corporate. The map is the hero and fills the screen. Big type, strong colour, motion that
explains (time scrubbing, flying to a hotspot). Fun to poke at: a time scrubber, "spot the change" game, district
cards to flip through. The fun never costs honesty: every number shows its range and its source file.

## Capabilities and Constraints
- Opens on the whole of Gujarat. A time scrubber 2018 to 2026 (the years that are finished).
- Fly to change hotspots (10.5), each with a short caption checked against an opened source.
- District cards: km² per class per year with ± ranges where the check sample allows it.
- "Spot the change" game built from real hotspots.
- One honest line above the fold: what the map is, its resolution (20 m), and how it was checked.
- Chapter 1, the origin story: the first EuroSAT classifier, measured on Indian land, and why it failed
  (numbers from `results/india_after.json`).
- Every number is read from data files generated from `results/`, never typed into the UI.
- Pixels are 20 m, never described as 10 m. Labels that trained the model are "reference maps that agree", never
  "ground truth". Check labels are "labelled by eye by the author's AI assistant, blind".
- English only.

## Brand Commitments
- Name: Gujarat Land Atlas (project repo: TerraScan).
- Land-cover colours: colour-blind safe, one fixed colour per class across every page and download.
- Voice: plain, short, warm. No hype words ("revolutionary", "first", "AI-powered").

## Evidence on Hand
- Grid and cost: `results/atlas_grid.json`, `results/atlas_cost.json`.
- Training labels: `results/atlas_labels.json` (tier 2).
- Later steps add `results/atlas_model.json`, `results/atlas_areas.json`, `results/atlas_hotspots.json`.
- No testimonials, users, press or usage numbers exist. Don't invent any.

## Product Principles
1. The map first, within two seconds, without reading.
2. Every claim carries its range and its source.
3. Limitations sit next to the thing they limit.
4. Play is the way in: scrub, fly, guess, compare.

## Accessibility & Inclusion
Works on a 360 px phone and with a keyboard; colour-blind safe classes; all motion respects
`prefers-reduced-motion`; the time scrubber and game are keyboard operable.
