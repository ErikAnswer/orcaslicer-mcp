#!/usr/bin/env python3
"""Runtime checks for Remote API fixes (orcaslicer-mcp #9, #10, #11; Nido #2669).

Usage: ORCA_BASE=http://127.0.0.1:13131 ORCA_TOKEN=... python3 remote-api-runtime-check.py
Read-mostly: every write is restored, and each check asserts the BEFORE state too,
so a check cannot pass by accident on an already-broken value.

The parts checks load the files of remote-api-fixtures/ from the OrcaSlicer machine.
Run on that machine, they are found next to this script; from elsewhere, copy the
folder there and set ORCA_FIXTURES_DIR to its path as OrcaSlicer sees it
(e.g. ORCA_FIXTURES_DIR="C:\\Users\\me\\remote-api-fixtures"), or upload them to
the home model library and set ORCA_FIXTURES_URL to the download URL that each
file name completes (e.g. ORCA_FIXTURES_URL=
"http://192.168.1.17/api/download?root=scratch&path=check-"): OrcaSlicer then
downloads them to its own disk and files_without_parts names the URL.
"""
import json, os, sys, urllib.request, urllib.error

BASE  = os.environ.get("ORCA_BASE", "http://127.0.0.1:13131")
TOKEN = os.environ.get("ORCA_TOKEN", "")
results = []

def call(method, path, body=None):
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("X-Api-Token", TOKEN)
    if data: req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try: return e.code, json.loads(raw or "{}")
        except Exception: return e.code, {"_raw": raw}

def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("PASS  " if ok else "FAIL  ") + name + (("  | " + detail) if detail else ""))

def get_key(k):
    s, j = call("GET", "/api/v1/config?keys=" + k)
    return j.get("config", {}).get(k)

def check_connectivity():
    print("=== connectivity ===")
    s, st = call("GET", "/api/v1/status")
    check("GET /status reachable", s == 200, "status=%d" % s)
    if s != 200:
        sys.exit("cannot reach OrcaSlicer Remote API at " + BASE)
    print(json.dumps({k: st.get(k) for k in ("presets", "modified") if k in st}, indent=2)[:800])

# ---------------------------------------------------------------- #9
def check_per_filament_length_guard():
    print("\n=== #9 per-filament length guard ===")
    KEY = "hot_plate_temp"
    before = get_key(KEY)
    check("baseline readable", before is not None, "%s=%r" % (KEY, before))
    n = len(before.split(",")) if before else 0

    # a write with one MORE entry than the preset holds must be refused
    bad = ",".join((before.split(",") + ["70"])) if before else "70,70"
    s, j = call("PUT", "/api/v1/config", {KEY: bad})
    errs = j.get("errors", {})
    check("over-long write rejected with 422", s == 422, "status=%d" % s)
    check("error names per_filament_length_mismatch",
          "per_filament_length_mismatch" in str(errs.get(KEY, "")), str(errs.get(KEY, ""))[:160])
    check("nothing applied", j.get("applied") == [], repr(j.get("applied")))
    after = get_key(KEY)
    check("value UNCHANGED after rejected write", after == before, "before=%r after=%r" % (before, after))

    # a single-value write to the edited preset must still work (N==1 case)
    if n == 1:
        s, j = call("PUT", "/api/v1/config", {KEY: before})
        check("write-back of unchanged single value still accepted", s == 200, "status=%d" % s)
        check("value still unchanged", get_key(KEY) == before, "")
    else:
        s, j = call("PUT", "/api/v1/config", {KEY: before})
        check("merged %d-entry write-back rejected (the #9 bug)" % n, s == 422,
              "status=%d err=%s" % (s, str(j.get("errors", {}).get(KEY, ""))[:120]))
        check("value UNCHANGED after merged write-back", get_key(KEY) == before, "")

# ---------------------------------------------------------------- #10
def check_select_preset_discards_changes():
    print("\n=== #10 select_preset reports discarded groups ===")
    PK = "wall_loops"
    orig_wl = get_key(PK)
    s, j = call("PUT", "/api/v1/config", {PK: str(int(orig_wl) + 1)})
    check("print-group override applied", s == 200, "status=%d %s" % (s, j.get("applied")))
    s, st2 = call("GET", "/api/v1/status")
    mod_print = (st2.get("modified") or {}).get("print", [])
    check("status shows print dirty BEFORE select", PK in mod_print, repr(mod_print)[:160])

    cur_fil = ((st2.get("presets") or {}).get("filaments") or [None])[0]
    check("current filament preset known", bool(cur_fil), repr(cur_fil))
    s, j = call("PUT", "/api/v1/preset", {"type": "filament", "name": cur_fil})
    check("select_preset succeeded", s == 200, "status=%d" % s)
    dc = j.get("discarded_changes")
    check("response carries discarded_changes", dc is not None, repr(dc))
    check("discarded_changes names the print group", bool(dc) and "print" in dc, repr(dc))

    s, st3 = call("GET", "/api/v1/status")
    check("print overrides were in fact discarded",
          PK not in ((st3.get("modified") or {}).get("print", [])), "")
    now_wl = get_key(PK)
    if now_wl != orig_wl:
        call("PUT", "/api/v1/config", {PK: orig_wl})
    check("wall_loops restored", get_key(PK) == orig_wl, "orig=%r now=%r" % (orig_wl, get_key(PK)))

# ---------------------------------------------------------------- #2669
FIXTURES = os.environ.get("ORCA_FIXTURES_DIR",
                          os.path.join(os.path.dirname(os.path.abspath(__file__)), "remote-api-fixtures"))
FIXTURES_URL = os.environ.get("ORCA_FIXTURES_URL")
SEPARATOR = "\\" if "\\" in FIXTURES else "/"

def fixture(name):
    if FIXTURES_URL:
        return FIXTURES_URL + name
    return FIXTURES.rstrip("\\/") + SEPARATOR + name

def as_dict(j):
    return j if isinstance(j, dict) else {}

def plate_objects():
    s, j = call("GET", "/api/v1/objects")
    return s, sorted((o.get("id"), o.get("name")) for o in as_dict(j).get("objects", []))

def remove_objects_not_in(kept):
    _, now = plate_objects()
    for object_id, _ in sorted(set(now) - set(kept)):
        call("DELETE", "/api/v1/objects/%d" % object_id)

def check_refused_parts_load(case, parts, flat):
    s, before = plate_objects()
    check(case + ": plate readable BEFORE", s == 200, "status=%d objects=%d" % (s, len(before)))
    s, j = call("POST", "/api/v1/model", {"parts": parts})
    j = as_dict(j)
    check(case + ": refused with 422", s == 422, "status=%d %s" % (s, json.dumps(j)[:200]))
    check(case + ": error is load_failed", j.get("error") == "load_failed", repr(j.get("error")))
    check(case + ": files_without_parts names only the flat STL",
          j.get("files_without_parts") == [flat], repr(j.get("files_without_parts")))
    errors = " ".join(j.get("errors", []))
    check(case + ": errors say the flat STL had zero volume",
          "zero volume" in errors and "flat.stl" in errors, errors[:200])
    s, after = plate_objects()
    check(case + ": plate holds the same objects as BEFORE", s == 200 and after == before,
          "before=%r after=%r" % (before, after))
    remove_objects_not_in(before)

def run_refused_parts_cases(plate_at_start, step, cube, flat):
    s, _ = call("POST", "/api/v1/model", {"url": cube} if FIXTURES_URL else {"path": cube})
    read_status, plate_with_cube = plate_objects()
    cube_loaded = s == 200 and read_status == 200 and len(plate_with_cube) == len(plate_at_start) + 1
    check("a cube is loaded first so the plate is not empty", cube_loaded,
          "status=%d plate read status=%d objects=%d" % (s, read_status, len(plate_with_cube)))
    if not cube_loaded:
        check("parts cases skipped: they need the cube on the plate", False, "")
        return
    check_refused_parts_load("STEP of two solids + cube + flat STL", [step, cube, flat], flat)
    check_refused_parts_load("cube + flat STL (lone surviving object)", [cube, flat], flat)

def check_parts_refuse_zero_volume_file():
    print("\n=== #2669 parts refuses a file whose only object has zero volume ===")
    step, cube, flat = fixture("two_solids.step"), fixture("cube.stl"), fixture("flat.stl")
    s, plate_at_start = plate_objects()
    check("plate readable at the start", s == 200, "status=%d" % s)
    if s != 200:
        check("parts cases skipped: the plate cannot be put back without its starting state", False, "")
        return
    try:
        run_refused_parts_cases(plate_at_start, step, cube, flat)
    except Exception as e:
        check("parts cases ran to the end", False, "%s: %s" % (type(e).__name__, e))
    finally:
        try:
            remove_objects_not_in(plate_at_start)
            end_status, plate_at_end = plate_objects()
            check("plate back as it was at the start", end_status == 200 and plate_at_end == plate_at_start,
                  "plate read status=%d start=%r end=%r" % (end_status, plate_at_start, plate_at_end))
        except Exception as e:
            check("plate back as it was at the start", False,
                  "could not restore it, remove what was added by hand: %s: %s" % (type(e).__name__, e))

# ---------------------------------------------------------------- summary
def print_summary():
    print("\n=== summary ===")
    bad_n = sum(1 for _, ok, _ in results if not ok)
    for nme, ok, d in results:
        if not ok: print("  FAILED: " + nme + "  | " + d)
    print("%d checks, %d failed" % (len(results), bad_n))
    return bad_n

def main():
    if not TOKEN:
        sys.exit("set ORCA_TOKEN to the Remote API token")
    check_connectivity()
    check_per_filament_length_guard()
    check_select_preset_discards_changes()
    check_parts_refuse_zero_volume_file()
    sys.exit(1 if print_summary() else 0)

if __name__ == "__main__":
    main()
