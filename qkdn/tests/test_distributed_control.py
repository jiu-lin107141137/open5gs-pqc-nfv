"""Version agreement, round-boundary gating, and interrupted-update recovery."""
import threading

import pytest

from distributed_qkdn.node.quantum.bb84 import LinkSession
from distributed_qkdn.manager.links import ControllerControl
from distributed_qkdn.node.control.links import EndpointControl
from distributed_qkdn.common.agreement import digest


def controls(tmp_path):
    link = {'id': 'AB', 'tx': 'A', 'rx': 'B'}
    endpoints = {}
    for name in ('A', 'B'):
        session = LinkSession(name, link, None, threading.Event())
        endpoints[name] = EndpointControl(tmp_path/(name+'.json'), session)
    class Client:
        def __init__(self, node):
            self.node = node
        def request(self, destination, rp, operation, payload):
            return endpoints[self.node].command(operation, payload['proposal'])
        def shutdown(self):
            pass
    controller = ControllerControl(tmp_path/'controller.json', link, Client)
    return controller, endpoints, Client


def test_pause_resume_stop_and_configuration(tmp_path):
    controller, nodes, _ = controls(tmp_path)
    assert controller.agreement()['configuration_version'] == 1
    controller.update('pause')
    with pytest.raises(ValueError):
        controller.agreement()
    for node in nodes.values():
        with pytest.raises(ValueError):
            node.ensure_round(2, digest(node.session.p))
    controller.update('resume')
    assert controller.agreement()['configuration_version'] == 3
    controller.update('configure', {'loss_probability': .7, 'noise_probability': .2})
    assert all(n.session.p['loss_probability'] == .7 for n in nodes.values())
    assert controller.agreement()['configuration_version'] == 4
    controller.update('stop')
    with pytest.raises(ValueError):
        controller.update('resume')
    controller.update('establish')
    assert controller.agreement()['configuration_version'] == 6


@pytest.mark.parametrize('failure_operation', ['prepare', 'activate', 'release'])
def test_lost_ack_reconcile_after_restart(tmp_path, failure_operation):
    controller, nodes, original = controls(tmp_path)
    failed = [False]
    class LostAck(original):
        def request(self, destination, rp, operation, payload):
            result = super().request(destination, rp, operation, payload)
            if operation == failure_operation and destination == 'B' and not failed[0]:
                failed[0] = True
                raise ConnectionError('lost acknowledgment')
            return result
    controller.client_factory = LostAck
    with pytest.raises(ConnectionError):
        controller.update('configure', {'loss_probability': 1})
    with pytest.raises(ValueError):
        controller.agreement()
    link = controller.link
    for name in nodes:
        nodes[name] = EndpointControl(tmp_path/(name+'.json'), LinkSession(name, link, None, threading.Event()))
    recovered = ControllerControl(tmp_path/'controller.json', link, original)
    result = recovered.reconcile()
    assert result['version'] == 2 and not result['blocked']
    assert recovered.agreement()['configuration_version'] == 2
    assert all(n.session.p['loss_probability'] == 1 for n in nodes.values())


def test_updates_require_round_boundary_and_keep_old_version(tmp_path):
    controller, nodes, _ = controls(tmp_path)
    nodes['B'].session.arm('a'*32)
    with pytest.raises(ValueError):
        controller.update('configure', {'noise_probability': 1})
    assert nodes['B'].session.version == 1
    assert nodes['B'].session.p['noise_probability'] == 0
    nodes['B'].session.abort('test')
    controller.reconcile()
    assert nodes['B'].session.version == 2


def test_partial_activation_survives_single_node_restart_and_stays_gated(tmp_path):
    controller,nodes,original=controls(tmp_path)
    initial=dict(controller.record['parameters'])
    class Interrupt(original):
        def request(self,destination,rp,operation,payload):
            result=super().request(destination,rp,operation,payload)
            if destination=='B' and operation=='activate': raise ConnectionError('interrupted activation')
            return result
    controller.client_factory=Interrupt
    with pytest.raises(ConnectionError): controller.update('configure',{'loss_probability':.12})
    proposal=controller.record['pending']
    assert nodes['A'].record['version']==1 and nodes['B'].record['version']==2
    nodes['B']=EndpointControl(tmp_path/'B.json',LinkSession('B',controller.link,None,threading.Event()))
    for node in nodes.values():
        assert node.record['pending']==proposal and node.record['blocked']
        with pytest.raises(ValueError): node.ensure_round(2,digest(proposal['parameters']))
    controller.client_factory=original
    assert controller.reconcile()['version']==2
    assert controller.agreement()['configuration_version']==2
    assert controller.update('configure',initial)['version']==3
    assert all(node.record['parameters']==initial for node in nodes.values())


def test_invalid_patch_and_version_mismatch(tmp_path):
    controller, nodes, _ = controls(tmp_path)
    with pytest.raises(ValueError):
        controller.update('configure', {'loss_probability': 2})
    assert controller.record['pending'] is None
    agreement = controller.agreement()
    with pytest.raises(ValueError):
        nodes['A'].ensure_round(99, agreement['configuration_digest'])
    with pytest.raises(ValueError):
        nodes['A'].ensure_round(1, 'wrong-digest')
