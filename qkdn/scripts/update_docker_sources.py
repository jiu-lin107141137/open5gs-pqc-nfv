#!/usr/bin/env python3
"""Refresh stopped Docker bundles, preserving credentials, config and state."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess


def main():
    repository = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--deployment', type=Path, default=repository/'dist/qkdn-docker')
    args = parser.parse_args()
    root = args.deployment.resolve()
    project = json.loads((root/'compose.json').read_text())['name']
    # Include one-off fault containers; never replace code under running services.
    result = subprocess.run(['docker', 'ps', '-q', '--filter',
        'label=com.docker.compose.project='+project], capture_output=True, text=True, check=True)
    if result.stdout.strip():
        parser.error('stop qkdn-docker services and one-off containers before refreshing source')
    bundles = sorted((root/'bundles').iterdir())
    for bundle in bundles:
        if not (bundle/'deployment.json').is_file() or not (bundle/'app/distributed_qkdn').is_dir():
            parser.error('unexpected bundle layout')
    count = 0
    source = repository/'distributed_qkdn'
    for bundle in bundles:
        for path in source.rglob('*'):
            relative = path.relative_to(source)
            if (not path.is_file() or any(part in ('.state', '__pycache__') for part in relative.parts)
                    or path.suffix not in ('.py', '.cnf', '.html', '.css', '.js')):
                continue
            target = bundle/'app/distributed_qkdn'/relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            count += 1
    print(f'Updated {count} source files. Credentials, topology, archives and state were preserved.')


if __name__ == '__main__':
    main()
