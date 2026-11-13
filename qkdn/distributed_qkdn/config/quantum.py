"""Validated per-link BB84 and channel parameters."""
import math

DEFAULTS = {'raw_bits': 4096, 'output_bits': 256, 'raw_rate_bps': 100000.0,
            'delay_seconds': 0.0, 'loss_probability': 0.0,
            'noise_model': 'bit_flip', 'noise_probability': 0.0,
            'sample_fraction': 0.2, 'qber_threshold': 0.11,
            'estimation_margin': 0.01, 'privacy_margin_bits': 64}


def parameters(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULTS):
        raise ValueError('invalid BB84 configuration')
    p = {**DEFAULTS, **value}
    for name, low, high in [('raw_bits', 128, 8192), ('output_bits', 8, 1024), ('privacy_margin_bits', 0, 8192)]:
        if type(p[name]) is not int or not low <= p[name] <= high:
            raise ValueError('invalid ' + name)
    if p['output_bits'] % 8:
        raise ValueError('output must be byte aligned')
    for name in ('raw_rate_bps', 'delay_seconds', 'loss_probability', 'noise_probability',
                 'sample_fraction', 'qber_threshold', 'estimation_margin'):
        if type(p[name]) not in (int, float) or not math.isfinite(p[name]):
            raise ValueError('invalid ' + name)
    for name in ('loss_probability', 'noise_probability', 'qber_threshold', 'estimation_margin'):
        if not 0 <= p[name] <= 1:
            raise ValueError('invalid ' + name)
    if not 0 < p['sample_fraction'] < 1 or p['raw_rate_bps'] <= 0 or p['delay_seconds'] < 0:
        raise ValueError('invalid rate, delay or sample fraction')
    if p['raw_bits'] / p['raw_rate_bps'] + p['delay_seconds'] > 1:
        raise ValueError('stage-two batch transmission plus delay must be at most one second')
    if p['noise_model'] not in ('bit_flip', 'phase_flip', 'depolarizing'):
        raise ValueError('invalid noise model')
    return p


