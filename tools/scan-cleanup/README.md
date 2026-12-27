# Scan clean-up

Turns raw STL, OBJ or PLY scans into cleaned STL files. Raw files are never changed.

**With Claude Code:** put scans in `scans/raw/` and say "use the scan-cleanup agent on my new scans". Results go to `scans/clean/`. Both folders are ignored by git, so scans don't end up on the public site.

**By hand:**

    python3 -m venv .venv
    .venv/bin/pip install -r tools/scan-cleanup/requirements.txt
    .venv/bin/python tools/scan-cleanup/clean_scan.py scans/raw/hood.stl --out scans/clean

It removes loose bits, fills small holes, smooths lightly and reduces the triangle count. Add `--cut-floor` to remove a scanned floor. Run with `--help` for all settings.

Each scan gets a cleaned STL, a before and after picture, and a report. Look at the picture before giving the file to anyone.

Test: `.venv/bin/python tools/scan-cleanup/test_clean_scan.py`
