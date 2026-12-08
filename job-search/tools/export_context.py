#!/usr/bin/env python3
"""Export live role dispositions and user action evidence for daily/weekly research."""
import argparse
import json
from pathlib import Path
from import_feed import api_module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, help='Optional local JSON file; default stdout')
    args = parser.parse_args()
    api = api_module()
    api.refresh_seeds()
    body = json.dumps(api.export_context(), indent=2) + '\n'
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(body)
    else:
        print(body, end='')


if __name__ == '__main__':
    main()
