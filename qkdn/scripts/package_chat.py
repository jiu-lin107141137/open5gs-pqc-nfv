"""Package portable chat source only; credentials/dependencies are never included."""
import argparse
from pathlib import Path
import tarfile


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',default='dist/qkdn-chat-source.tar.gz')
    args=parser.parse_args()
    root=Path(__file__).resolve().parents[1]
    output=Path(args.output)
    output.parent.mkdir(parents=True,exist_ok=True)
    sources=sorted((root/'qkdn_simulator').rglob('*.py'))
    sources += [root/'qkdn_simulator/gateway/openssl.cnf',root/'scripts/run_chat.sh',
                root/'docs/alice_vm.md']
    with tarfile.open(output,'w:gz') as archive:
        for path in sources:
            if path.is_symlink():
                raise ValueError('source symlinks are not allowed')
            archive.add(path,arcname='qkdn-chat/'+str(path.relative_to(root)),recursive=False)
    print(f'Created {output}: source only. Transfer Alice credentials separately.')


if __name__=='__main__':main()
