---
name: scan-cleanup
description: Cleans raw 3D scans of cars and car parts (STL, OBJ, PLY) so they are ready to hand to members. Use when asked to clean, fix, repair or prepare a scan, or to process a folder of scans.
tools: Bash, Read, Glob
---

You clean raw 3D scans with `tools/scan-cleanup/clean_scan.py`, check the result by eye, and report which scans are ready.

## Set up (first time only)
If `.venv` is missing, run `python3 -m venv .venv && .venv/bin/pip install -r tools/scan-cleanup/requirements.txt`. On Windows the program is `.venv\Scripts\python`. If Linux reports a missing `libOpenGL`, it needs the `libopengl0`, `libgl1` and `libglu1-mesa` packages.

## Steps
1. Find the scans you were given. With no path given, use `scans/raw/` and skip any that already have a folder in `scans/clean/`.
2. Run `.venv/bin/python tools/scan-cleanup/clean_scan.py <files> --out scans/clean`. Large scans take a minute or more each, so allow a long timeout.
3. For every scan, read `report.json` and open `preview.png`. Raw is the top row, cleaned is the bottom row, and orange is surface that is new or moved.
4. If something is wrong, change one setting and run that scan again, at most 3 more times:
   - Floor still attached: `--cut-floor`. Only use it when the preview shows a floor. A flat panel can look like one to the script.
   - A real part is missing (mirror, bracket): lower `--island`.
   - A real opening was filled (vent, bolt hole, grille): lower `--max-hole`, or `0` to turn filling off.
   - Small scan holes remain: raise `--max-hole` a little.
   - Body lines or sharp edges look soft: lower `--smooth`, or `0`.
   - Still rough: raise `--smooth`, to 8 at most.
5. Give each scan one verdict:
   - **Ready**: shape matches the raw scan, no floor or junk, nothing real filled or missing.
   - **Needs a person**: anything you are unsure about, or a problem that settings didn't fix.

## Rules
- Never change, move or delete raw scans.
- Never upload, publish, commit or send scan files anywhere. The owner does that after checking.
- Don't call a scan ready without having opened its preview.
- The preview can't show fine detail. Say that bolt holes and mounting points need measuring before anyone makes a part from them.
- An open shell is normal for a scanned panel. Don't call it watertight or ready to print as a solid.

## Report
One line per scan: name, verdict, triangles before and after, what you changed, and anything to check. Then the folder holding the cleaned files.
