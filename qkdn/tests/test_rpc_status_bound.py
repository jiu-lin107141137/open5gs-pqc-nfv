"""Manager RPC status must fit one transport frame (2026-11-27 VM A: full status RPC kept
failing with 'connection closed' after UE tests; the reply exceeded MAX_FRAME and the server
closed silently)."""
import json
import time
import uuid

from distributed_qkdn.common.transport import MAX_FRAME, encode, response_frame
from distributed_qkdn.manager.telemetry import Telemetry

CONFIG = json.load(open(__import__('pathlib').Path(__file__).resolve().parents[1]
                        / 'distributed_qkdn/config/open5gs_all_nf.json'))


def snapshot(node, boot):
    links = [l['id'] for l in CONFIG['links'] if node in (l['tx'], l['rx'])]
    params = {'raw_bits': 4096, 'output_bits': 256, 'raw_rate_bps': 100000, 'delay_seconds': 0,
              'loss_probability': 0, 'noise_model': 'bit_flip', 'noise_probability': 0}
    return {'id': node, 'boot': boot, 'proxy_alive': True,
            'links': {i: {'state': 'complete', 'reason': None, 'configuration_version': 3, 'candidate_count': 4096,
                          'output_bits': 256, 'raw_bits': 4096, 'detected_bits': 4096, 'sifted_bits': 2051,
                          'estimated_qber': 0.0123, 'sample_bits': 512, 'kma_state': 'available',
                          'reconciliation_leak_bits': 317, 'corrected_bits': 3, 'entropy_budget_bits': 1222}
                      for i in links},
            'link_control': {i: {'version': 3, 'mode': 'running', 'blocked': False, 'pending': None,
                                 'parameters': params} for i in links},
            'km': {'kma': {i: {s: {'count': 4321, 'bits': 1106176} for s in ('available', 'consumed', 'expired', 'reserved')}
                           for i in links}, 'ksa': {'delivery_enabled': True, 'grants': {}}},
            'sae_requests': {'counts': {op: {'requests': 999, 'successes': 999, 'keys': 999}
                                        for op in ('status', 'enc_keys', 'dec_keys')},
                             'recent': [{'time': time.time(), 'caller': 'SAE-AMF', 'operation': 'enc_keys',
                                         'status': 200, 'keys': 1}] * 40},
            'relay': None, 'transport': {}}


def full_telemetry():
    t = Telemetry(CONFIG)
    for node in [n['id'] for n in CONFIG['nodes']]:
        boot = uuid.uuid4().hex
        for seq in range(130):                      # history saturated (maxlen 120), recent full
            t.receive(node, {'boot': boot, 'seq': seq, 'snapshot': snapshot(node, boot)})
    return t


def test_rpc_telemetry_omits_history_and_fits_with_margin():
    t = full_telemetry()
    full, rpc = t.snapshot(), t.snapshot(history=False)
    assert all(len(row['history']) == 120 for row in full.values())
    assert all(row['history_samples'] == 120 and 'history' not in row for row in rpc.values())
    size = len(json.dumps(rpc, separators=(',', ':')))
    # Leaves room for generation (36 links), desired_links and reports in one frame.
    assert size < MAX_FRAME // 2, size
    assert len(json.dumps(full, separators=(',', ':'))) > size + 100_000


def test_oversized_response_becomes_bounded_error():
    big = {'id': 'r1', 'ok': True, 'result': {'blob': 'x' * MAX_FRAME}}
    frame = response_frame(big)
    assert json.loads(frame[4:]) == {'id': 'r1', 'ok': False, 'error': 'response_too_large'}
    small = {'id': 'r2', 'ok': True, 'result': {}}
    assert response_frame(small) == encode(small)
