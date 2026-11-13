"""Run one independent node and its HAProxy."""
import argparse
from distributed_qkdn.config import load
from .service import NodeService


def main(argv=None):
    parser = argparse.ArgumentParser(description='Start one QKD node and its HAProxy')
    parser.add_argument('--config', required=True)
    parser.add_argument('--node-id', required=True)
    parser.add_argument('--state-dir', default='.distributed-state')
    args = parser.parse_args(argv)
    config = load(args.config)
    endpoint = next((n for n in config['nodes'] if n['id'] == args.node_id), None)
    if endpoint is None:
        parser.error('--node-id must name a configured node')
    NodeService(config, endpoint, args.state_dir).run()


if __name__ == '__main__':
    main()
