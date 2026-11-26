"""Key-management capacity and expiry policy."""
import math

DEFAULT_POLICY = {'capacity_bits': 160_000_000, 'key_ttl_seconds': 3600,
                  'reservation_ttl_seconds': 60, 'delivery_window_seconds': None}


def delivery_window(value=None):
    """Minimum remaining lifetime of material handed to an SAE.

    Default min(30, TTL/3) keeps short-TTL test policies usable. A deployment
    whose applications hold keys before use (e.g. SBI connection prefetch) sets
    delivery_window_seconds so every grant outlives that holding time."""
    result = policy(value or {})
    if result['delivery_window_seconds'] is not None:
        return result['delivery_window_seconds']
    return min(30, result['key_ttl_seconds']/3)


def policy(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULT_POLICY):
        raise ValueError('invalid KM policy')
    result = {**DEFAULT_POLICY, **value}
    if type(result['capacity_bits']) is not int or result['capacity_bits'] <= 0:
        raise ValueError('invalid KM capacity')
    for name in ('key_ttl_seconds', 'reservation_ttl_seconds'):
        if type(result[name]) not in (int, float) or not math.isfinite(result[name]) or result[name] <= 0:
            raise ValueError('invalid KM TTL')
    window = result['delivery_window_seconds']
    if window is not None and (type(window) not in (int, float) or not math.isfinite(window)
                               or not 0 < window < result['key_ttl_seconds']):
        raise ValueError('invalid KM delivery window')
    return result


