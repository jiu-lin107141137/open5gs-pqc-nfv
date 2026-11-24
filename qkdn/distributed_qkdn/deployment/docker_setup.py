"""Generate Compose around assigned bundles; no shared credentials or host networking."""
import argparse
import copy
import json
import re
from pathlib import Path
import shutil

from distributed_qkdn.config import load
from .bundle import prepare


def topology(config):
    config = copy.deepcopy(config)
    if 'deployment' in config:
        raise ValueError('requires an operator topology')
    endpoints = [config['controller'], *config['nodes']]
    names = {}
    for index, endpoint in enumerate(endpoints):
        service_name = 'manager' if index == 0 else 'node-'+endpoint['id'].lower()
        if service_name in names.values():
            raise ValueError('node IDs collide after Docker DNS normalization')
        names[endpoint['id']] = service_name
        dns_name = service_name+'.qkdn.test'
        endpoint.update(host=dns_name, server_name=dns_name, server=dns_name,
                        bind='0.0.0.0')
    config['haproxy'] = '/usr/sbin/haproxy'
    return config, names


def generate(config, output, days=30, project='qkdn-docker', dashboard_port=18767,
             tls_profile=None):
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', project):
        raise ValueError('invalid Compose project name')
    if type(dashboard_port) is not int or not 1 <= dashboard_port <= 65535:
        raise ValueError('invalid host dashboard port')
    if tls_profile is not None:
        if tls_profile not in ('pqc', 'classical'):
            raise ValueError("tls_profile must be 'pqc' or 'classical'")
        config['tls_profile'] = tls_profile
    config, names = topology(config)
    root = Path(output).resolve()
    prepare(config, root, days)
    shutil.copyfile(Path(__file__).with_name('docker')/'Dockerfile', root/'Dockerfile')
    (root/'.dockerignore').write_text('**\n!Dockerfile\n')
    services, volumes = {}, {}
    endpoint_names = {e['id']: e['host'] for e in [config['controller'], *config['nodes']]}
    entries = [('manager', config['controller']['id'])]
    entries += [('node', n['id']) for n in config['nodes']]
    entries += [('sae', s['id']) for s in config.get('saes', [])]
    for role, principal in entries:
        name = names.get(principal, 'sae-'+principal.lower())
        if name in services:
            raise ValueError('Docker service name collision')
        service = {'image': 'qkdn-simulation:local', 'build': '.', 'init': True,
                   'volumes': [f'./bundles/{role}-{principal}:/bundle:ro'],
                   'networks': ['qkdn'], 'stop_grace_period': '45s'}
        if principal in endpoint_names:
            service['networks'] = {'qkdn': {'aliases': [endpoint_names[principal]]}}
        if role == 'sae':
            service['profiles'] = ['clients']
        else:
            volume = name+'-state'
            volumes[volume] = {}
            service['volumes'].append(volume+':/state')
            service['restart'] = 'unless-stopped'
            service['healthcheck'] = {
                # Nodes probe the controller and adjacent KMEs. A manager
                # network probe asks its own status RPC for the full telemetry
                # history, which can exceed the bounded RPC frame size on a
                # larger topology; local checks are sufficient for manager
                # process health because node probes cover network reachability.
                'test': ['CMD', 'bash', '/bundle/check.sh'] +
                        (['--network'] if role == 'node' else []),
                'interval': '30s', 'timeout': '25s', 'start_period': '30s', 'retries': 3}
        services[name] = service
    if config.get('dashboard', {}).get('enabled'):
        port = config['dashboard']['port']
        # Viewer stays loopback-only in the manager. This proxy rewrites Host to
        # satisfy its allowlist and exposes only the VM's loopback interface.
        services['manager']['ports'] = [f'127.0.0.1:{dashboard_port}:18080']
        (root/'dashboard.conf').write_text(
            'global\n  maxconn 64\ndefaults\n  mode http\n'
            '  timeout connect 3s\n  timeout client 10s\n  timeout server 10s\n'
            'frontend viewer\n  bind :18080\n'
            f'  http-request set-header Host 127.0.0.1:{port}\n'
            f'  default_backend manager_viewer\nbackend manager_viewer\n  server viewer 127.0.0.1:{port}\n')
        services['dashboard'] = {'image': 'qkdn-simulation:local', 'build': '.',
            'entrypoint': ['/usr/sbin/haproxy', '-W', '-db', '-f', '/etc/haproxy/dashboard.cfg'],
            'network_mode': 'service:manager', 'depends_on': ['manager'],
            'volumes': ['./dashboard.conf:/etc/haproxy/dashboard.cfg:ro'],
            'restart': 'unless-stopped'}
    compose = {'name': project, 'services': services,
               'networks': {'qkdn': {'driver': 'bridge'}}, 'volumes': volumes}
    (root/'compose.json').write_text(json.dumps(compose, indent=2)+'\n')
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--days', type=int, default=30)
    parser.add_argument('--project', default='qkdn-docker')
    parser.add_argument('--dashboard-port', type=int, default=18767)
    parser.add_argument('--tls-profile', choices=('pqc', 'classical'), default=None,
                        help='TLS profile for QKDN internal and ETSI 014 mTLS')
    args = parser.parse_args()
    print(generate(load(args.config), args.output, args.days, args.project,
                   args.dashboard_port, args.tls_profile))


if __name__ == '__main__':
    main()
