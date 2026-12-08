#!/usr/bin/env python3
"""Import a researched JS feed without changing saved application dispositions."""
import argparse
import importlib.util
import json
from pathlib import Path
import sys


def api_module():
    path = Path(__file__).resolve().parents[1] / 'app' / 'api.py'
    spec = importlib.util.spec_from_file_location('job_search_api', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.check_live_workspace()
    return module


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--file', required=True, type=Path, help='JSON object with checkedOn, summary, jobs')
    args = parser.parse_args()
    api = api_module()
    try:
        print(json.dumps(api.import_feed(args.file), indent=2))
    except (api.Problem, OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
