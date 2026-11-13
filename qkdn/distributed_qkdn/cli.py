"""Compatibility dispatcher for commands from stages one through five.

Implementations and preferred entry points live in manager/, node/, clients/,
utils/, and tools/; this module contains no role-specific behavior.
"""
import argparse


def main(argv=None):
    parser = argparse.ArgumentParser(description='Compatibility dispatcher; prefer role-specific modules')
    parser.add_argument('action', choices=['controller', 'node', 'status', 'run-link', 'control-link',
                                         'ping', 'sae-status', 'sae-get', 'sae-retrieve',
                                         'init-pki', 'add-sae-identities'])
    args, remaining = parser.parse_known_args(argv)
    if args.action == 'node':
        from .node.__main__ import main as command
        command(remaining)
    elif args.action.startswith('sae-'):
        from .clients.sae.__main__ import main as command
        command([args.action.removeprefix('sae-'), *remaining])
    elif args.action in ('init-pki', 'add-sae-identities'):
        from .utils.__main__ import main as command
        command([args.action, *remaining])
    else:
        from .manager.__main__ import main as command
        command(['serve' if args.action == 'controller' else args.action, *remaining])
