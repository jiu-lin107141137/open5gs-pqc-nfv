"""Prepare, validate and run one assigned deployment; emit opt-in user service units."""
import argparse
import json
import os
from pathlib import Path
import sys
import subprocess

from distributed_qkdn.config import load


def systemd_quote(value, command=False):
    # systemd specifiers and environment expansion are distinct from shell quoting.
    value = str(value)
    if any(c in value for c in ('\n', '\r', '\x00')):
        raise ValueError('invalid service path')
    if command:
        value = value.replace('$', '$$')
    return '"'+value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%')+'"'


def main(argv=None):
    parser = argparse.ArgumentParser(description='Multi-server QKDN deployment tooling')
    sub = parser.add_subparsers(dest='command', required=True)
    package = sub.add_parser('prepare')
    package.add_argument('--config', required=True)
    package.add_argument('--output', required=True)
    package.add_argument('--days', type=int, default=30)
    for command in ('run', 'check', 'service', 'admin'):
        child = sub.add_parser(command)
        child.add_argument('--bundle', required=True)
        if command == 'check':
            child.add_argument('--network', action='store_true')
        if command in ('run', 'admin'):
            child.add_argument('arguments', nargs=argparse.REMAINDER)
        if command == 'service':
            child.add_argument('--output', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == 'prepare':
            from .bundle import prepare
            print(json.dumps(prepare(load(args.config), args.output, args.days), indent=2))
            return
        from .preflight import assigned, check
        root, config, own = assigned(args.bundle)
        if args.command == 'check':
            print(json.dumps(check(root, args.network), indent=2))
            return
        if args.command == 'service':
            if own['role'] == 'sae':
                raise ValueError('SAE clients are commands, not persistent services')
            text = '\n'.join(['[Unit]', f'Description=QKDN {own["role"]} {own["id"]}',
                'After=network-online.target', '[Service]', 'Type=simple',
                'WorkingDirectory='+str(root).replace('%', '%%'),
                'Environment='+systemd_quote('QKDN_PYTHON='+str(Path(sys.executable).resolve())),
                'Environment='+systemd_quote('PATH='+str(Path(sys.executable).resolve().parent)+':/usr/local/bin:/usr/bin:/bin'),
                'ExecStart='+systemd_quote(root/'run.sh', command=True), 'Restart=on-failure', 'RestartSec=3',
                'KillMode=control-group', 'TimeoutStopSec=45', 'UMask=0077', 'NoNewPrivileges=true',
                '[Install]', 'WantedBy=default.target', ''])
            with Path(args.output).open('x') as stream:
                stream.write(text)
            print(f'User service written: {Path(args.output).resolve()}')
            return
        if args.command == 'admin':
            if own['role'] != 'manager' or not args.arguments or args.arguments[0] not in ('status', 'run-link', 'control-link'):
                raise ValueError('admin requires a manager bundle and status/run-link/control-link')
            from distributed_qkdn.manager.__main__ import main as admin
            admin([*args.arguments, '--config', str(root/'deployment.json')])
            return
        check(root)
        os.chdir(root)
        arguments = args.arguments
        if arguments[:1] == ['--']:
            arguments = arguments[1:]
        if own['role'] == 'sae':
            if not arguments:
                parser.error('SAE run.sh requires status/get/retrieve and --peer-sae')
            from distributed_qkdn.clients.sae.__main__ import main as client
            client([*arguments, '--config', str(root/'deployment.json'), '--sae-id', own['id']])
        else:
            if arguments:
                parser.error('node/manager run.sh does not accept identity or configuration overrides')
            state = os.environ.get('QKDN_STATE_DIR', str(root/'state'))
            if own['role'] == 'manager':
                from distributed_qkdn.manager.service import ManagerService
                ManagerService(config, state).run()
            else:
                from distributed_qkdn.node.service import NodeService
                endpoint = next(e for e in config['nodes'] if e['id'] == own['id'])
                NodeService(config, endpoint, state).run()
    except subprocess.CalledProcessError:
        parser.exit(2, 'Deployment preflight/provisioning failed: check certificate validity, hostnames, and the selected OpenSSL executable.\n')
    except (ValueError, OSError) as error:
        parser.exit(2, f'Deployment error: {error}\n')


if __name__ == '__main__':
    main()
