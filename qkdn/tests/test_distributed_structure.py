"""Role packages must not import other deployments' private implementations."""
import subprocess
import sys

import pytest


@pytest.mark.parametrize('module', ['distributed_qkdn.manager.service', 'distributed_qkdn.clients.sae.client'])
def test_role_imports_are_independent(module):
    subprocess.run([sys.executable, '-c',
        f'import {module}; import sys; '
        'assert not any(n == "distributed_qkdn.node" or n.startswith("distributed_qkdn.node.") for n in sys.modules); '
        'assert not any(n == "qkdn_simulator" or n.startswith("qkdn_simulator.") for n in sys.modules)'],
        check=True, timeout=10, capture_output=True, text=True)
