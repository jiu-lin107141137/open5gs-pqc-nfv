"""Start only the network controller, or send a controller administration command."""
import argparse
import json
from distributed_qkdn.config import load
from distributed_qkdn.common.security.identity import identity
from distributed_qkdn.common.transport import Client


def main(argv=None):
    parser = argparse.ArgumentParser(description='Network controller and administration')
    parser.add_argument('command', nargs='?', default='serve', choices=['serve', 'status', 'run-link', 'control-link', 'ping'])
    parser.add_argument('--config', required=True)
    parser.add_argument('--state-dir', default='.distributed-state')
    parser.add_argument('--link-id')
    parser.add_argument('--node-id')
    parser.add_argument('--peer')
    parser.add_argument('--action', choices=['establish', 'pause', 'resume', 'stop', 'configure', 'reconcile'])
    parser.add_argument('--parameters', default='{}')
    args = parser.parse_args(argv)
    config = load(args.config)
    if args.command == 'serve':
        from .service import ManagerService
        ManagerService(config, args.state_dir).run()
        return
    principal = config['controller']['id']
    targets = [config['controller'], *config['nodes']] if args.command == 'status' else [config['controller']]
    payload = {}
    operation = {'status': 'status', 'run-link': 'run_link', 'control-link': 'control_link', 'ping': 'ping'}[args.command]
    if args.command in ('run-link', 'control-link'):
        if args.link_id not in {link['id'] for link in config['links']}:
            parser.error('--link-id must name a configured link')
        payload['link'] = args.link_id
    if args.command == 'control-link':
        if not args.action:
            parser.error('control-link requires --action')
        try:
            patch = json.loads(args.parameters)
        except ValueError:
            parser.error('--parameters must be JSON')
        if not isinstance(patch, dict):
            parser.error('--parameters must be an object')
        payload.update(action=args.action, patch=patch)
    if args.command == 'ping':
        if args.node_id not in {node['id'] for node in config['nodes']}:
            parser.error('--node-id must name a configured node')
        principal = args.node_id
        targets = [node for node in config['nodes'] if node['id'] == args.peer]
        if not targets:
            parser.error('--peer must name a configured node')
    tls = identity(config, principal, False)
    for target in targets:
        client = Client(principal, tls, target, timeout=20)
        try:
            result = client.request(target['id'], 'deployment', operation, payload)
            print(json.dumps({'target': target['id'], 'result': result, 'tls': client.last_handshake}), flush=True)
        finally:
            client.shutdown()


if __name__ == '__main__':
    main()
