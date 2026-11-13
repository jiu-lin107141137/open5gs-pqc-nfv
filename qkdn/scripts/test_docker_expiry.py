#!/usr/bin/env python3
"""Run isolated KM expiry checks inside the existing Ubuntu image."""
import argparse
import json
from pathlib import Path
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose', type=Path, default=root/'dist/qkdn-docker/compose.json')
    args = parser.parse_args()
    source = (root/'distributed_qkdn/tools/expiry_check.py').read_text()
    try:
        response = subprocess.run(['docker', 'compose', '-f', str(args.compose.resolve()),
            'run', '--rm', '--no-deps', '-T', '-e', 'PYTHONPATH=/bundle/app',
            '--entrypoint', '/opt/python/bin/python3', 'node-a', '-c', source],
            capture_output=True, text=True, timeout=60)
        report = json.loads(response.stdout)
        if response.returncode or report['status'] != 'passed' or not report['isolated']:
            raise ValueError('expiry check failed')
        for message in report['checks']: print('PASS: '+message)
        print('PASS: isolated Docker KM expiry checks completed. Live key pools unchanged; no keys printed.')
        return 0
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        print('FAIL: Docker expiry checks failed; verify Docker access and the prepared node-A bundle.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
