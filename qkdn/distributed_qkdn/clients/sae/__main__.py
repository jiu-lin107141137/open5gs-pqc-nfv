"""Independent SAE client. Uses only its own identity and the target KME certificate."""
import argparse
import json
import time
from distributed_qkdn.config import load
from distributed_qkdn.common.security.identity import identity


def main(argv=None):
    parser = argparse.ArgumentParser(description='ETSI 014 SAE HTTPS client')
    parser.add_argument('command', choices=['status', 'get', 'retrieve', 'worker'])
    parser.add_argument('--config', required=True)
    parser.add_argument('--sae-id', required=True)
    parser.add_argument('--peer-sae', required=True)
    parser.add_argument('--key-id', action='append', default=[])
    parser.add_argument('--number', type=int, default=1)
    parser.add_argument('--size',type=int,default=256)
    parser.add_argument('--method',choices=['GET','POST'],default=None)
    parser.add_argument('--output')
    parser.add_argument('--state-dir', default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    config = load(args.config)
    if args.command == 'worker':
        from .worker import run
        run(config, args.sae_id, args.peer_sae)
        return
    action = {'status': 'sae-status', 'get': 'sae-get', 'retrieve': 'sae-retrieve'}[args.command]
    from urllib.parse import quote
    from .client import request
    sae = next((s for s in config.get('saes', []) if s['id'] == args.sae_id), None)
    if not sae or args.peer_sae not in sae['peers']:
        parser.error('--sae-id and --peer-sae must name a configured authorized pair')
    endpoint = next(n for n in config['nodes'] if n['id'] == sae['node'])
    operation = {'sae-status': 'status', 'sae-get': 'enc_keys', 'sae-retrieve': 'dec_keys'}[action]
    method = 'GET' if operation == 'status' else 'POST'
    if args.method:
        if operation=='status' and args.method!='GET':parser.error('status requires GET')
        method=args.method
    if operation=='dec_keys' and not 1<=len(args.key_id)<=16:parser.error('retrieve requires 1 to 16 --key-id values')
    target='/api/v1/keys/'+quote(args.peer_sae,safe='')+'/'+operation
    payload=None
    if method=='POST':
        payload={'number':args.number,'size':args.size} if operation=='enc_keys' else {'key_IDs':[{'key_ID':i} for i in args.key_id]}
    elif operation=='enc_keys':
        from urllib.parse import urlencode
        target+='?'+urlencode({'number':args.number,'size':args.size})
    elif operation=='dec_keys':
        if len(args.key_id)!=1:parser.error('GET retrieval supports exactly one key ID')
        target+='?key_ID='+quote(args.key_id[0],safe='')
    stream = None
    if args.output:
        import os
        # Reserve the output path before consuming any key.
        stream = os.fdopen(os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'w')
    try:
        started = time.perf_counter()
        tls = identity(config, sae['id'], False, [endpoint['id']])
        identity_seconds = time.perf_counter()-started
        started = time.perf_counter()
        network_timing = {}
        code, result, evidence = request(tls, endpoint,
            method, target, payload,
            timing=network_timing)
        output = json.dumps({'status': code, 'result': result, 'tls': evidence,
            'timing': {'identity_seconds': identity_seconds,
                       'https_request_seconds': time.perf_counter()-started, **network_timing}})+'\n'
        if stream:
            stream.write(output)
        else:
            print(output, end='')
    finally:
        if stream:
            stream.close()
    if code != 200:
        raise SystemExit(1)
    return


if __name__ == '__main__':
    main()
