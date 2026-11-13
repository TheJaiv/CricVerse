"""CSV player import parsing."""
import csv
import io



# ---- Bulk player import from user-supplied CSV (cv importplayers) ----

_CSV_ROLE_ALIASES = {
    "wk": "Batter_WK", "keeper": "Batter_WK", "wicketkeeper": "Batter_WK",
    "pacebowler": "Bowler_Pace", "pace": "Bowler_Pace",
    "offspinbowler": "Bowler_Spin_Off", "offspin": "Bowler_Spin_Off",
    "legspinbowler": "Bowler_Spin_Leg", "legspin": "Bowler_Spin_Leg",
    "paceallrounder": "All-Rounder_Pace",
    "offspinallrounder": "All-Rounder_Spin_Off",
    "legspinallrounder": "All-Rounder_Spin_Leg",
}
_CSV_HEADER_ALIASES = {
    "name": "name", "player": "name", "player name": "name", "playername": "name",
    "bat": "bat", "batting": "bat", "bat rating": "bat", "batrating": "bat",
    "bowl": "bowl", "bowling": "bowl", "bowl rating": "bowl", "bowlrating": "bowl",
    "role": "role",
    "archetype": "archetype", "arch": "archetype",
}

def _normalize_csv_role(raw: str):
    """Match a CSV role cell to a canonical role value - exact (case/space/hyphen
    insensitive) match against the real values first, then a few friendly aliases."""
    key = (raw or "").strip().lower().replace(" ", "").replace("-", "").replace("_", "")
    for r in ("Batter", "Batter_WK", "Bowler_Pace", "Bowler_Spin_Off", "Bowler_Spin_Leg",
              "All-Rounder_Pace", "All-Rounder_Spin_Off", "All-Rounder_Spin_Leg"):
        if r.lower().replace("-", "").replace("_", "") == key:
            return r
    return _CSV_ROLE_ALIASES.get(key)

def _parse_players_csv(raw_text: str):
    """Parse pasted/attached CSV text (header: Name,Bat,Bowl,Role,Archetype - column
    order/case doesn't matter) into (valid_players, errors). `valid_players` is
    deduped within the file (case-insensitive, first occurrence wins); `errors` is a
    list of human-readable "Row N: ..." strings for rows that couldn't be used."""
    text = raw_text.lstrip("﻿").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return [], ["No CSV data found."]
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        return [], ["Could not find a header row."]
    colmap = {}
    for fn in reader.fieldnames:
        key = _CSV_HEADER_ALIASES.get((fn or "").strip().lower())
        if key:
            colmap[key] = fn
    missing = [c for c in ("name", "bat", "bowl", "role", "archetype") if c not in colmap]
    if missing:
        return [], [f"Missing column(s): {', '.join(missing)}. "
                     f"Header must include Name, Bat, Bowl, Role, Archetype."]

    valid, errors, seen = [], [], set()
    for i, row in enumerate(reader, start=2):   # header is row 1
        name = (row.get(colmap["name"]) or "").strip()
        if not name:
            errors.append(f"Row {i}: missing name — skipped.")
            continue
        key = name.lower()
        if key in seen:
            errors.append(f"Row {i}: duplicate `{name}` in file — skipped.")
            continue
        try:
            bat = int(str(row.get(colmap["bat"], "")).strip())
            bowl = int(str(row.get(colmap["bowl"], "")).strip())
        except (TypeError, ValueError):
            errors.append(f"Row {i}: `{name}` — Bat/Bowl must be whole numbers.")
            continue
        if not (0 <= bat <= 100 and 0 <= bowl <= 100):
            errors.append(f"Row {i}: `{name}` — Bat/Bowl must be 0-100.")
            continue
        role = _normalize_csv_role(row.get(colmap["role"]))
        if not role:
            errors.append(f"Row {i}: `{name}` — invalid role `{row.get(colmap['role'], '')}`.")
            continue
        arch_raw = (row.get(colmap["archetype"]) or "").strip()
        arch = next((a for a in ("Aggressor", "Anchor", "Finisher", "Standard", "Vaibhav")
                     if a.lower() == arch_raw.lower()), None)
        if not arch:
            errors.append(f"Row {i}: `{name}` — invalid archetype `{arch_raw}`.")
            continue
        seen.add(key)
        valid.append({"name": name, "bat": bat, "bowl": bowl, "role": role, "archetype": arch})
    return valid, errors
