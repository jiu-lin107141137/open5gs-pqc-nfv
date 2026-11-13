"""Prepare or run independent console chat parties using Docker ETSI delivery."""
import argparse
import json
import os
from pathlib import Path
import shutil


def prepare(compose, output):
    from distributed_qkdn.deployment.bundle import provision
    compose = Path(compose).resolve()
    deployment = compose.parent
    topology = json.loads((deployment/'bundles/manager-controller/deployment.json').read_text())
    saes = topology['saes']
    if len(saes) != 2 or saes[1]['id'] not in saes[0]['peers'] or saes[0]['id'] not in saes[1]['peers']:
        raise ValueError('chat requires a two-SAE authorized topology')
    root = Path(output).resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    endpoints = [{'id': 'chat-'+name, 'host': '127.0.0.1', 'server_name': 'localhost',
                  'bind': '127.0.0.1', 'port': 19001+i, 'backend_port': 19101+i}
                 for i, name in enumerate(('alice', 'bob'))]
    manifest = provision(root/'authority', {'controller': endpoints[0], 'nodes': [endpoints[1]], 'saes': []}, 30)
    for i, name in enumerate(('alice', 'bob')):
        own, peer = endpoints[i], endpoints[1-i]
        bundle = root/name
        bundle.mkdir(mode=0o700)
        for src, dst in [('ca.crt', 'ca.crt'), (manifest[own['id']]+'.crt', 'identity.crt'),
                         (manifest[own['id']]+'.key', 'identity.key'), (manifest[peer['id']]+'.crt', 'peer.crt')]:
            shutil.copyfile(root/'authority'/src, bundle/dst)
            (bundle/dst).chmod(0o600)
        config = {'own': own, 'peer': peer, 'compose': str(compose),
                  'sae_service': 'sae-'+saes[i]['id'].lower(), 'peer_sae': saes[1-i]['id']}
        (bundle/'chat.json').write_text(json.dumps(config, indent=2)+'\n')
    return root


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    p = commands.add_parser('prepare')
    p.add_argument('--compose', required=True)
    p.add_argument('--output', required=True)
    for command in ('run', 'check', 'check-outage', 'check-worker-failure', 'check-controller-restart', 'check-channel-update', 'load'):
        child = commands.add_parser(command)
        child.add_argument('--bundle', required=True,
                           help='one party directory for run; parent containing alice/bob for checks')
        child.add_argument('--persistent-sae', action='store_true', help='reuse a private SAE container and Python worker')
        if command in ('check-outage','check-controller-restart'):
            child.add_argument('--timeout', type=int, default=180)
        if command == 'load':
            child.add_argument('--messages', type=int, default=20)
            child.add_argument('--concurrency', type=int, default=1)
            child.add_argument('--message-bytes', type=int, default=128)
            child.add_argument('--interval', type=float, default=0)
            child.add_argument('--output', type=Path)
            child.add_argument('--sample-resources', action='store_true')
            child.add_argument('--resource-interval', type=float, default=10)
    args = parser.parse_args()
    if getattr(args, 'persistent_sae', False):
        os.environ['QKDN_SAE_MODE'] = 'persistent'
    os.umask(0o077)
    try:
        if args.command == 'prepare':
            print(prepare(args.compose, args.output))
            return
        from .client import ChatParty
        if args.command == 'check-channel-update':
            from .channel_update import check_channel_update, ChannelCheckError
            try:
                check_channel_update(args.bundle)
            except ChannelCheckError as error:
                parser.exit(1,'Channel update check failed: '+str(error)+'\n')
        elif args.command == 'check-controller-restart':
            from .controller_restart import check_controller_restart, ControllerRestartError
            try:
                check_controller_restart(args.bundle,args.timeout)
            except ControllerRestartError as error:
                parser.exit(1,'Controller restart check failed: '+str(error)+'\n')
        elif args.command == 'check-worker-failure':
            from .worker_failure import check_worker_failure
            check_worker_failure(args.bundle)
        elif args.command == 'load':
            from .load import run_load
            result = run_load(args.bundle, args.messages, args.concurrency,
                              args.message_bytes, args.interval, args.output,
                              args.sample_resources, args.resource_interval)
            print(json.dumps(result, indent=2))
            if (result['failed_or_uncertain'] or result['duplicate_receipts'] or result['unexpected_receipts']
                    or result['received_unique'] != result['acknowledged']):
                raise SystemExit(1)
        elif args.command == 'check-outage':
            from .outage import check_outage
            check_outage(args.bundle, args.timeout)
        elif args.command == 'check':
            received_a, received_b = [], []
            a = ChatParty(Path(args.bundle)/'alice', received_a.append)
            b = ChatParty(Path(args.bundle)/'bob', received_b.append)
            try:
                a.start(); b.start()
                first = a.send('Distributed QKD chat: A to B')
                second = b.send('Distributed QKD chat: B to A')
                if received_a != ['Distributed QKD chat: B to A'] or received_b != ['Distributed QKD chat: A to B']:
                    raise ValueError('chat delivery mismatch')
                if any(e['group'] != 'X25519MLKEM768' for e in (first, second)):
                    raise ValueError('chat TLS policy mismatch')
                print('PASS: bidirectional encrypted chat with fresh distributed ETSI keys and PQC peer TLS. No keys printed.')
            finally:
                a.close(); b.close()
        else:
            party = ChatParty(args.bundle, lambda text: print('Peer: '+text, flush=True))
            try:
                party.start()
                print('Ready. Enter a message; /quit exits. No automatic retries.', flush=True)
                while True:
                    try: text = input('You: ')
                    except EOFError: break
                    if text == '/quit': break
                    try:
                        party.send(text)
                        print('Delivered', flush=True)
                    except (OSError, RuntimeError, ValueError):
                        print('Send failed or outcome uncertain. No automatic retry.', flush=True)
            finally:
                party.close()
    except KeyboardInterrupt:
        # Inner finally blocks close sockets, proxy processes and SQLite first.
        print('\nChat stopped.', flush=True)
    except (OSError, RuntimeError, ValueError):
        parser.exit(1, 'Chat operation failed; check bundle, Docker access, keys, certificates and peer readiness. No automatic retry.\n')


if __name__ == '__main__':
    main()
