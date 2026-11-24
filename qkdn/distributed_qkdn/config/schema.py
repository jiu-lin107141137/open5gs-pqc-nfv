"""Strict, versioned deployment endpoints; paths resolve against the config file."""
import ipaddress
import json
import re
from .quantum import parameters
from .generation import settings
from .dashboard import settings as dashboard_settings
from distributed_qkdn.config.km import policy
from pathlib import Path


def load(path):
    path = Path(path).resolve()
    data = json.loads(path.read_text())
    required = {'version', 'pki', 'haproxy', 'controller', 'nodes', 'links'}
    if not required <= set(data) or set(data) - required - {'km', 'saes', 'generation', 'dashboard', 'deployment', 'tls_profile'} or data['version'] != 1:
        raise ValueError('unsupported deployment schema')
    if data.get('tls_profile', 'pqc') not in ('pqc', 'classical'):
        raise ValueError("tls_profile must be 'pqc' or 'classical'")
    dashboard = dashboard_settings(data.get('dashboard', {}))
    policy(data.get('km', {}))
    settings(data.get('generation', {}), data.get('km', {}))
    data['pki'] = str((path.parent / data['pki']).resolve())
    endpoints = [data['controller'], *data['nodes']]
    ids, binds = set(), set()
    for endpoint in endpoints:
        required_endpoint = {'id', 'bind', 'host', 'port', 'backend_port', 'server_name'}
        if not required_endpoint <= set(endpoint) or set(endpoint) - required_endpoint - {'etsi_port', 'etsi_backend_port', 'server'} or ('etsi_port' in endpoint) != ('etsi_backend_port' in endpoint):
            raise ValueError('invalid endpoint fields')
        ident = endpoint['id']
        if not isinstance(ident, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', ident) or ident in ids:
            raise ValueError('invalid or duplicate identity')
        ids.add(ident)
        if endpoint['id'] == 'gateway':
            raise ValueError('gateway is reserved for test PKI')
        server = endpoint.get('server', endpoint['host'])
        if not isinstance(server, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', server):
            raise ValueError('invalid deployment server identity')
        ipaddress.IPv4Address(endpoint['bind'])
        if not re.fullmatch(r'[A-Za-z0-9.-]+', endpoint['host']) or not re.fullmatch(r'[A-Za-z0-9.-]+', endpoint['server_name']):
            raise ValueError('invalid host or TLS server name')
        for field in ('port', 'backend_port', *(['etsi_port', 'etsi_backend_port'] if 'etsi_port' in endpoint else [])):
            port = endpoint[field]
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError('invalid port')
            address = endpoint['bind'] if field in ('port', 'etsi_port') else '127.0.0.1'
            for other_server, other_address, other_port in binds:
                if server == other_server and port == other_port and (address == other_address or '0.0.0.0' in (address, other_address)):
                    raise ValueError('conflicting listener ports')
            binds.add((server, address, port))
    if dashboard['enabled'] and any(server == data['controller'].get('server', data['controller']['host']) and port == dashboard['port'] for server, _, port in binds):
        raise ValueError('dashboard listener conflicts with service port')
    node_ids = {node['id'] for node in data['nodes']}
    links = set()
    for link in data['links']:
        if set(link) - {'id', 'tx', 'rx', 'bb84'} or not {'id', 'tx', 'rx'} <= set(link) or not isinstance(link['id'], str) or not link['id'] or link['id'] in links:
            raise ValueError('invalid link')
        if link['tx'] not in node_ids or link['rx'] not in node_ids or link['tx'] == link['rx']:
            raise ValueError('invalid link endpoints')
        parameters(link.get('bb84', {}))
        links.add(link['id'])
    saes = data.get('saes', [])
    if not isinstance(saes, list):
        raise ValueError('invalid SAE configuration')
    for sae in saes:
        if not isinstance(sae, dict) or set(sae) != {'id', 'node', 'peers'}:
            raise ValueError('invalid SAE fields')
        if not isinstance(sae['id'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', sae['id']) or sae['id'] in ids or sae['id'] == 'gateway':
            raise ValueError('invalid or duplicate SAE identity')
        if sae['node'] not in node_ids or not isinstance(sae['peers'], list) or any(not isinstance(p, str) for p in sae['peers']) or len(set(sae['peers'])) != len(sae['peers']):
            raise ValueError('invalid SAE bindings')
        if 'etsi_port' not in next(n for n in data['nodes'] if n['id'] == sae['node']):
            raise ValueError('SAE requires node ETSI listener')
        ids.add(sae['id'])
    by_sae = {s['id']: s for s in saes}
    for sae in saes:
        if any(peer == sae['id'] or peer not in by_sae or sae['id'] not in by_sae[peer]['peers'] for peer in sae['peers']):
            raise ValueError('SAE permissions must be reciprocal')
    deployment = data.get('deployment')
    if deployment is not None:
        if not isinstance(deployment, dict) or set(deployment) != {'role', 'id'}:
            raise ValueError('invalid deployment restriction')
        choices = {'manager': {data['controller']['id']}, 'node': node_ids, 'sae': set(by_sae)}
        if not isinstance(deployment['role'], str) or not isinstance(deployment['id'], str) or deployment['role'] not in choices or deployment['id'] not in choices[deployment['role']]:
            raise ValueError('deployment role/identity mismatch')
    return data
