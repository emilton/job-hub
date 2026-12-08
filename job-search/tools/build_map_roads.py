"""Build the local Chicagoland road layer from U.S. Census TIGER/Line ZIPs."""

import argparse
import json
import math
import re
import struct
from collections import defaultdict
from itertools import zip_longest
from pathlib import Path
from zipfile import ZipFile


COUNTIES = {
    17031: "Cook", 17037: "DeKalb", 17043: "DuPage", 17063: "Grundy",
    17089: "Kane", 17093: "Kendall", 17097: "Lake", 17111: "McHenry",
    17197: "Will",
}
SOURCE_ROOT = "https://www2.census.gov/geo/tiger"
COORDINATE_DIGITS = 5
MILES_PER_LAT_DEGREE = 69.1
MILES_PER_LONG_DEGREE = 51.4  # At about 42° north.


def unpack_attributes(data):
    """Read the three character columns used in TIGER All Roads."""
    count, first_record, record_size = struct.unpack_from("<IHH", data, 4)
    fields = {}
    offset = 1  # Deletion flag.
    for start in range(32, first_record - 1, 32):
        name = data[start:start + 11].split(b"\0", 1)[0].decode("ascii")
        width = data[start + 16]
        fields[name] = (offset, offset + width)
        offset += width
    selected = [fields[name] for name in ("FULLNAME", "RTTYP", "MTFCC")]
    for index in range(count):
        start = first_record + index * record_size
        yield tuple(data[start + lo:start + hi].strip().decode("utf-8") for lo, hi in selected)


def unpack_geometry(data):
    """Read each polyline record and its independent parts."""
    offset = 100  # The shapefile header.
    while offset < len(data):
        size = struct.unpack_from(">i", data, offset + 4)[0] * 2
        record = offset + 8
        offset = record + size
        shape = struct.unpack_from("<i", data, record)[0]
        if shape == 0:
            yield []
            continue
        if shape != 3:
            raise ValueError(f"Expected a PolyLine shapefile, got shape type {shape}")
        part_count, point_count = struct.unpack_from("<II", data, record + 36)
        indexes = struct.unpack_from(f"<{part_count}I", data, record + 44) + (point_count,)
        start = record + 44 + part_count * 4
        coords = struct.iter_unpack("<dd", memoryview(data)[start:start + point_count * 16])
        points = [tuple(round(value, COORDINATE_DIGITS) for value in point) for point in coords]
        yield [points[lo:hi] for lo, hi in zip(indexes, indexes[1:])]


def road_records(archive, year, county):
    member = f"tl_{year}_{county}_roads"
    with ZipFile(archive) as files:
        fields = unpack_attributes(files.read(member + ".dbf"))
        geometry = unpack_geometry(files.read(member + ".shp"))
        for attributes, parts in zip_longest(fields, geometry):
            if attributes is None or parts is None:
                raise ValueError(f"Mismatched DBF and geometry record counts in {archive.name}")
            yield attributes, parts


ROUTE_LABEL = {
    "I": re.compile(r"^(?:I|Interstate)\s*[- ]?\s*(\d+\w?)\b", re.I),
    "U": re.compile(r"^(?:US|U[.]?\s*S[.]?)\s*(?:Hwy|Highway|Route|Rte)?\s*[- ]?\s*(\d+\w?)\b", re.I),
    "S": re.compile(r"^(?:IL|Illinois|State|SR)\s*[- ]?\s*(?:Hwy|Highway|Route|Rte|Rt)?\s*(\d+\w?)\b", re.I),
}
# TIGER can classify an entire named linear feature as a road even where its
# constituent segments are trails. These are regional trail names, not the
# names of parallel streets such as Prairie Path Lane.
TRAIL_NAME = re.compile(r"^(Illinois Prairie Path|Fox River Trail|Great Western Trail)(?:$| - )", re.I)


def display_name(name, route_type):
    if pattern := ROUTE_LABEL.get(route_type):
        match = pattern.match(name)
        if match:
            prefix = {"I": "I-", "U": "US ", "S": "IL "}[route_type]
            return prefix + match.group(1)
    return name


def path_miles(line):
    return sum(
        math.hypot((x2 - x1) * MILES_PER_LONG_DEGREE, (y2 - y1) * MILES_PER_LAT_DEGREE)
        for (x1, y1), (x2, y2) in zip(line, line[1:])
    )


def join_parts(parts):
    """Join same-name lines at unambiguous shared endpoints."""
    endpoints = defaultdict(list)
    for index, line in enumerate(parts):
        endpoints[line[0]].append(index)
        endpoints[line[-1]].append(index)
    visited = set()

    def extend(line):
        while len(endpoints[line[-1]]) == 2:
            candidate = next((index for index in endpoints[line[-1]] if index not in visited), None)
            if candidate is None:
                break
            visited.add(candidate)
            added = parts[candidate]
            line.extend(added[1:] if added[0] == line[-1] else reversed(added[:-1]))

    for index, part in enumerate(parts):
        if index in visited:
            continue
        visited.add(index)
        line = list(part)
        extend(line)
        line.reverse()
        extend(line)
        yield line


def simplify(points, tolerance):
    """Douglas–Peucker simplification, preserving the recorded endpoints."""
    keep = {0, len(points) - 1}
    remaining = [(0, len(points) - 1)]
    limit = tolerance ** 2
    while remaining:
        start, end = remaining.pop()
        x0, y0 = points[start]
        dx, dy = points[end][0] - x0, points[end][1] - y0
        segment_sq = dx ** 2 + dy ** 2
        furthest = None
        furthest_sq = limit
        for index in range(start + 1, end):
            x, y = points[index][0] - x0, points[index][1] - y0
            fraction = max(0, min(1, (x * dx + y * dy) / segment_sq)) if segment_sq else 0
            distance_sq = (x - fraction * dx) ** 2 + (y - fraction * dy) ** 2
            if distance_sq > furthest_sq:
                furthest, furthest_sq = index, distance_sq
        if furthest is not None:
            keep.add(furthest)
            remaining.extend(((start, furthest), (furthest, end)))
    return [coord for index in sorted(keep) for coord in points[index]]


def build(directory, destination, year):
    named = defaultdict(list)
    collector_parts = defaultdict(list)
    for county in COUNTIES:
        archive = directory / f"tl_{year}_{county}_roads.zip"
        for (name, route_type, feature_class), parts in road_records(archive, year, county):
            if TRAIL_NAME.match(name):
                continue
            if feature_class == "S1100":
                tier = "expressways"
            elif feature_class == "S1200" or (feature_class == "S1400" and route_type in {"I", "U", "S", "C"}):
                tier = "arterials"
            elif feature_class == "S1400" and name:
                tier = "local"
            else:
                continue
            for line in parts:
                if len(line) > 1 and len(set(line)) > 1:
                    label = display_name(name, route_type)
                    # Unnamed segments cannot be matched reliably by street name.
                    key = (tier, label, "") if label else (tier, "", (county, line[0]))
                    named[key].append(line)
                    if feature_class == "S1400" and tier == "arterials":
                        collector_parts[key].append(line)

    by_tier = {"expressways": [], "arterials": [], "local": []}
    collectors = []
    for (tier, label, _), parts in named.items():
        for line in join_parts(parts):
            length = path_miles(line)
            if tier == "local":
                # Retain connected named streets at close zoom. Longer through
                # roads also fill gaps in TIGER's formal secondary-road class.
                if length >= 2.3:
                    road = [label, simplify(line, 0.00015)]
                    by_tier["arterials"].append(road)
                    collectors.append(road)
                elif length >= 0.42:
                    by_tier["local"].append(["", simplify(line, 0.00013)])
            else:
                by_tier[tier].append([label, simplify(line, 0.00012)])

    # The regional TIGER layer already supplies S1100 and S1200. Keep the
    # county's S1400 through roads separately for that layer's local overlay.
    for (_, label, _), parts in collector_parts.items():
        for line in join_parts(parts):
            collectors.append([label, simplify(line, 0.00012)])

    longs = [value for lines in by_tier.values() for _, coords in lines for value in coords[::2]]
    lats = [value for lines in by_tier.values() for _, coords in lines for value in coords[1::2]]
    bounds = [min(longs), min(lats), max(longs), max(lats)]
    with destination.open("w", encoding="utf-8") as out:
        counties = ", ".join(COUNTIES.values())
        out.write(
            f"// U.S. Census Bureau {year} TIGER/Line All Roads for {counties} counties, Illinois.\n"
            f"// {SOURCE_ROOT}/TIGER{year}/ROADS/\n"
            "// Rebuild with tools/build_map_roads.py. Coordinates are longitude, latitude pairs.\n"
            "window.JobMapRoads = {\n"
        )
        out.write(f"  bounds: {json.dumps(bounds, separators=(',', ':'))},\n")
        for tier, lines in {**by_tier, "collectors": collectors}.items():
            out.write(f"  {tier}: [\n")
            for line in lines:
                out.write("    " + json.dumps(line, ensure_ascii=False, separators=(",", ":")) + ",\n")
            out.write("  ],\n")
        out.write("};\n")
    return {**{tier: len(lines) for tier, lines in by_tier.items()}, "collectors": len(collectors)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory containing the county TIGER/Line All Roads ZIPs")
    parser.add_argument("--year", type=int, default=2026, help="TIGER/Line vintage (default 2026)")
    parser.add_argument(
        "--output", type=Path, default=Path(__file__).resolve().parents[1] / "app" / "position-map-roads.js",
    )
    args = parser.parse_args()
    wanted = [f"tl_{args.year}_{county}_roads.zip" for county in COUNTIES]
    missing = [name for name in wanted if not (args.directory / name).is_file()]
    if missing:
        parser.error(f"download these files from {SOURCE_ROOT}/TIGER{args.year}/ROADS/: {', '.join(missing)}")
    counts = build(args.directory, args.output, args.year)
    print(f"Wrote {args.output} ({', '.join(f'{key}: {value}' for key, value in counts.items())})")


if __name__ == "__main__":
    main()
