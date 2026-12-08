"""Convert a downloaded U.S. Census national Places Gazetteer to a map asset."""

import argparse
import csv
import io
import json
import re
from collections import defaultdict
from pathlib import Path
from zipfile import ZipFile


SOURCE = "https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html"
PLACE_SUFFIX = re.compile(
    r" (?:city|town|village|borough|municipality|corporation|CDP|comunidad|zona urbana)$"
)


def build(source, destination):
    places = defaultdict(list)
    with ZipFile(source) as archive:
        [member] = [name for name in archive.namelist() if name.lower().endswith(".txt")]
        with io.TextIOWrapper(archive.open(member), encoding="utf-8-sig") as table:
            header = table.readline()
            table.seek(0)
            delimiter = "|" if "|" in header else "\t"
            for row in csv.DictReader(table, delimiter=delimiter):
                row = {key.strip(): value.strip() for key, value in row.items()}
                city = PLACE_SUFFIX.sub("", row["NAME"].removesuffix(" (balance)"))
                lat = round(float(row["INTPTLAT"]), 4)
                lng = round(float(row["INTPTLONG"]), 4)
                places[row["USPS"]].append(f"{city}|{lat}|{lng}")

    # Keep each state's data as a string so the browser can index it on demand.
    with destination.open("w", encoding="utf-8") as output:
        output.write(f"// Generated from the U.S. Census Places Gazetteer ({member}).\n")
        output.write(f"// {SOURCE}\n")
        output.write("// Rebuild with tools/build_map_places.py <downloaded ZIP>.\n")
        output.write("window.JobMapPlaces = {\n")
        for state, entries in sorted(places.items()):
            rows = "\n".join(entries).replace("\\", "\\\\").replace("`", "\\`").replace("${", "\\${")
            output.write(f"  {json.dumps(state)}: `{rows}`,\n")
        output.write("};\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument(
        "--output", type=Path,
        default=Path(__file__).resolve().parents[1] / "app" / "map-places.js",
    )
    args = parser.parse_args()
    build(args.archive, args.output)


if __name__ == "__main__":
    main()
