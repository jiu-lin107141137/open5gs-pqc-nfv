"""Deployment utilities: disposable test PKI provisioning."""
import argparse
from pathlib import Path
from distributed_qkdn.config import load
from .certificates import generate
from .pki import add_saes


def main(argv=None):
    parser = argparse.ArgumentParser(description='QKDN deployment utilities')
    parser.add_argument('command', choices=['init-pki', 'add-sae-identities'])
    parser.add_argument('--config', required=True)
    parser.add_argument('--state-dir', default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    config = load(args.config)
    if args.command == 'init-pki':
        generate(Path(config['pki']), [config['controller']['id'],
                 *[node['id'] for node in config['nodes']], *[sae['id'] for sae in config.get('saes', [])]])
    else:
        add_saes(config)


if __name__ == '__main__':
    main()
