"""Continuous generation watermarks and bounded retry timing."""
import math
from .km import delivery_window, policy


def settings(value, km=None):
    if not isinstance(value, dict):
        raise ValueError('invalid generation settings')
    km_policy = policy(km or {})
    capacity = km_policy['capacity_bits']
    # refresh_ahead_seconds: refill this long before stock enters the delivery
    # window, so a batch generated together is replaced before it stops being
    # deliverable. Should exceed the time a full refill of target_bits takes.
    defaults = {'enabled': True, 'target_bits': capacity*9//10,
                'resume_bits': capacity*8//10, 'round_interval_seconds': .1,
                'poll_seconds': 1.0, 'retry_seconds': 1.0, 'refresh_ahead_seconds': 0}
    if set(value) - set(defaults):
        raise ValueError('unknown generation setting')
    result = {**defaults, **value}
    if type(result['enabled']) is not bool:
        raise ValueError('generation enabled must be boolean')
    high, low = result['target_bits'], result['resume_bits']
    if type(high) is not int or type(low) is not int or not 0 <= low < high <= capacity:
        raise ValueError('require 0 <= resume_bits < target_bits <= capacity_bits')
    for name in ('round_interval_seconds', 'poll_seconds', 'retry_seconds'):
        if type(result[name]) not in (int, float) or not math.isfinite(result[name]) or not .01 <= result[name] <= 60:
            raise ValueError('invalid generation timing')
    ahead = result['refresh_ahead_seconds']
    horizon = delivery_window(km or {}) + (ahead if type(ahead) in (int, float) else 0)
    if type(ahead) not in (int, float) or not math.isfinite(ahead) or ahead < 0 \
            or not horizon < km_policy['key_ttl_seconds']:
        raise ValueError('require 0 <= refresh_ahead_seconds and delivery window + refresh_ahead_seconds < key TTL')
    result['refresh_horizon_seconds'] = horizon     # derived; not a setting
    return result
