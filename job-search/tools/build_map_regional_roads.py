"""Build the regional map road layer from Census TIGER/Line state archives."""

import argparse
import json
import re
from collections import defaultdict
from itertools import zip_longest
from pathlib import Path
from zipfile import ZipFile

from build_map_roads import (
    COORDINATE_DIGITS,
    ROUTE_LABEL,
    SOURCE_ROOT,
    join_parts,
    simplify,
    unpack_attributes,
    unpack_geometry,
)


STATES = {17: "IL", 18: "IN", 19: "IA", 26: "MI", 29: "MO", 55: "WI"}
# Include the Quad Cities and Madison so ordinary pans around Chicagoland do
# not approach the old nine-county edge or the Wisconsin/Indiana state lines.
BOUNDS = (-91.6, 39.55, -85.8, 43.35)
TIERS = {"S1100": "expressways", "S1200": "arterials"}
STATE_ROUTE = re.compile(
    r"^(?:[NSEW]\s+)?(?:State\s+(?:Hwy|Highway|Rte|Route|Rd|Road)|SR)\s+M?(\d+[A-Z]?)\b",
    re.I,
)
SPECIAL_ROUTE = re.compile(r"\b(?:alt|bus|byp|scn|spur|exd)\b", re.I)
# Illinois Tollway identifies the former Northwest and East-West Tollways as
# I-90 and I-88 respectively. TIGER still uses both current and older names.
# https://agency.illinoistollway.com/travel-information/maps
ILLINOIS_TOLLWAY_ALIASES = (
    (re.compile(r"^(?:northwest tollway|jane addams memorial tollway)(?: \([^)]*\))?$", re.I), "I-90"),
    (re.compile(r"^(?:east-west tollway|e west tollway|(?:ronald )?reagan memorial (?:hwy|highway|tollway))(?: \([^)]*\))?$", re.I), "I-88"),
    (re.compile(r"^elgin[- ]+o['’ ]*hare (?:expy|exwy|expressway|tollway)$", re.I), "IL 390"),
)
IL_390_SOURCE = Path(__file__).with_name("road-source-fhwa-il390.json")


def route_name(name, route_type, state):
    """Show route numbers consistently across record names and state lines."""
    if state == "IL":
        for alias, number in ILLINOIS_TOLLWAY_ALIASES:
            if alias.match(name):
                return number
    if SPECIAL_ROUTE.search(name):
        return name
    if route_type == "S":
        pattern = STATE_ROUTE
    else:
        pattern = ROUTE_LABEL.get(route_type)
    match = pattern.match(name) if pattern else None
    if not match:
        return name
    if route_type == "S" and re.match(r"\s+\d", name[match.end():]):
        return name  # Preserve names that contain concurrent state routes.
    prefix = {"I": "I-", "U": "US ", "S": state + " "}[route_type]
    return prefix + match.group(1).upper()


def clipped_segment(a, b):
    """Limit a segment to BOUNDS without extending the original road."""
    west, south, east, north = BOUNDS
    x, y = a
    dx, dy = b[0] - x, b[1] - y
    start, end = 0, 1
    for direction, distance in ((-dx, x - west), (dx, east - x), (-dy, y - south), (dy, north - y)):
        if direction == 0:
            if distance < 0:
                return None
            continue
        fraction = distance / direction
        if direction < 0:
            start = max(start, fraction)
        else:
            end = min(end, fraction)
        if start >= end:
            return None
    return tuple((round(x + t * dx, COORDINATE_DIGITS), round(y + t * dy, COORDINATE_DIGITS)) for t in (start, end))


def clipped_parts(line):
    """Keep separate parts when a road leaves and reenters the region."""
    part = []
    for a, b in zip(line, line[1:]):
        if a == b:
            continue
        segment = clipped_segment(a, b)
        if not segment or (part and part[-1] != segment[0]):
            if len(part) > 1:
                yield part
            part = []
        if segment and segment[0] != segment[1]:
            if not part:
                part.append(segment[0])
            part.append(segment[1])
    if len(part) > 1:
        yield part


def read_state(directory, year, code):
    name = f"tl_{year}_{code:02d}_prisecroads"
    with ZipFile(directory / (name + ".zip")) as source:
        fields = unpack_attributes(source.read(name + ".dbf"))
        shapes = unpack_geometry(source.read(name + ".shp"))
        for attributes, paths in zip_longest(fields, shapes):
            if attributes is None or paths is None:
                raise ValueError(f"Mismatched DBF and geometry record counts for state {code}")
            for path in paths:
                yield attributes, path


def build(directory, output, year):
    routes = defaultdict(list)
    seen = set()
    for code, state in STATES.items():
        for (name, route_type, feature_class), path in read_state(directory, year, code):
            tier = TIERS.get(feature_class)
            if not tier:
                continue
            label = route_name(name, route_type, state)
            if state == "IL" and label == "IL 390":
                continue  # The TIGER geometry stops near I-290, west of IL 83.
            for part in clipped_parts(path):
                key = (tier, min(tuple(part), tuple(reversed(part))))
                if key in seen:
                    continue
                seen.add(key)
                routes[tier, label].append(part)

    supplement = json.loads(IL_390_SOURCE.read_text(encoding="utf-8"))
    routes["expressways", "IL 390"] = [
        [tuple(round(value, COORDINATE_DIGITS) for value in point) for point in line]
        for line in supplement["paths"]
    ]

    roads = {tier: [] for tier in TIERS.values()}
    for (tier, label), parts in sorted(routes.items()):
        lines = join_parts(parts) if label else parts
        for line in lines:
            simplified = simplify(line, 0.00022)
            roads[tier].append([label, simplified])

    with output.open("w", encoding="utf-8") as file:
        file.write(
            f"// U.S. Census Bureau {year} TIGER/Line Primary and Secondary Roads for {', '.join(STATES.values())}.\n"
            f"// {SOURCE_ROOT}/TIGER{year}/PRISECROADS/\n"
            f"// IL 390 geometry: FHWA National Highway System {supplement['version']}.\n"
            "// Rebuild with tools/build_map_regional_roads.py. Coordinates are longitude, latitude pairs.\n"
            "window.JobMapRegionalRoads = {\n"
        )
        file.write(f"  bounds: {json.dumps(BOUNDS, separators=(',', ':'))},\n")
        file.write(f"  supplementalSource: {json.dumps(supplement['source'])},\n")
        for tier, lines in roads.items():
            file.write(f"  {tier}: [\n")
            for line in lines:
                file.write("    " + json.dumps(line, ensure_ascii=False, separators=(",", ":")) + ",\n")
            file.write("  ],\n")
        file.write("};\n")
    return {tier: len(lines) for tier, lines in roads.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory containing the state TIGER/Line PRISECROADS ZIPs")
    parser.add_argument("--year", type=int, default=2026, help="TIGER/Line vintage (default 2026)")
    parser.add_argument(
        "--output", type=Path,
        default=Path(__file__).resolve().parents[1] / "app" / "position-map-regional-roads.js",
    )
    args = parser.parse_args()
    wanted = [f"tl_{args.year}_{code:02d}_prisecroads.zip" for code in STATES]
    missing = [name for name in wanted if not (args.directory / name).is_file()]
    if missing:
        parser.error(f"download these files from {SOURCE_ROOT}/TIGER{args.year}/PRISECROADS/: {', '.join(missing)}")
    counts = build(args.directory, args.output, args.year)
    print(f"Wrote {args.output} ({', '.join(f'{tier}: {count}' for tier, count in counts.items())})")


if __name__ == "__main__":
    main()
