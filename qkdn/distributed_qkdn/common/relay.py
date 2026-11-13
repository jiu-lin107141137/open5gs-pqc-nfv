"""Bounded topology and plan validation shared by controller and nodes."""
import math
import time
from .key_size import blocks,validate_inputs


def validate(plan, saes, topology):
    fields = {'tx', 'nodes', 'links', 'ids', 'outputs', 'master', 'slave', 'expires'}
    if not isinstance(plan, dict) or set(plan) not in (fields,fields|{'size'},fields|{'input_bits'},fields|{'size','input_bits'}):
        raise ValueError('invalid relay plan')
    for field in ('tx', 'master', 'slave'):
        if not isinstance(plan[field], str) or not 0 < len(plan[field]) <= 128:
            raise ValueError('invalid relay identity')
    nodes, links = plan['nodes'], plan['links']
    if not isinstance(nodes, list) or not 3 <= len(nodes) <= 8 or any(not isinstance(n, str) for n in nodes) or len(set(nodes)) != len(nodes):
        raise ValueError('invalid relay route')
    if not isinstance(links, list) or len(links) != len(nodes)-1 or any(not isinstance(l, str) for l in links):
        raise ValueError('invalid relay links')
    by_link = {link['id']: link for link in topology}
    for i, ident in enumerate(links):
        link = by_link.get(ident)
        if not link or {link['tx'], link['rx']} != {nodes[i], nodes[i+1]}:
            raise ValueError('route not in topology')
    by_sae = {s['id']: s for s in saes}
    a, b = by_sae.get(plan['master']), by_sae.get(plan['slave'])
    if not a or not b or a['node'] != nodes[0] or b['node'] != nodes[-1] or b['id'] not in a['peers'] or a['id'] not in b['peers']:
        raise PermissionError('unauthorized relay SAE pair')
    outputs = plan['outputs']
    if not isinstance(outputs, list) or not 1 <= len(outputs) <= 16:
        raise ValueError('invalid output count')
    if not isinstance(plan['ids'], list) or len(plan['ids']) != len(links):
        raise ValueError('invalid pad plan')
    if 'input_bits' in plan and (not isinstance(plan['input_bits'],list) or len(plan['input_bits'])!=len(links)):
        raise ValueError('invalid input sizes')
    for i, batch in enumerate(plan['ids']):
        if not isinstance(batch, list) or not 1<=len(batch)<=512:
            raise ValueError('invalid hop consumption')
        if 'input_bits' in plan:
            blocks(plan.get('size',256))
            validate_inputs(plan['input_bits'][i],len(batch),len(outputs)*plan.get('size',256)*(2 if i==0 else 1))
        elif len(batch)!=len(outputs)*blocks(plan.get('size',256))*(2 if i==0 else 1):raise ValueError('invalid hop consumption')
    for batch in [outputs, *plan['ids']]:
        if any(not isinstance(k, str) or not 0 < len(k) <= 128 for k in batch) or len(set(batch)) != len(batch):
            raise ValueError('invalid key IDs')
    if type(plan['expires']) not in (int, float) or not math.isfinite(plan['expires']) or plan['expires'] <= time.time():
        raise ValueError('relay expired')


def xor(a, b):
    if len(a) != len(b):
        raise ValueError('pad length mismatch')
    return bytes(x ^ y for x, y in zip(a, b))
