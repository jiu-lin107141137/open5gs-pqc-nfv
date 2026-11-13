"""Key-management capacity and expiry policy."""
import math

DEFAULT_POLICY = {'capacity_bits': 160_000_000, 'key_ttl_seconds': 3600,
                  'reservation_ttl_seconds': 60}


def delivery_window(value=None):
    """Minimum remaining grant lifetime; keep short-TTL test policies usable."""
    return min(30, policy(value or {})['key_ttl_seconds']/3)


def policy(value):
    if not isinstance(value, dict) or set(value) - set(DEFAULT_POLICY):
        raise ValueError('invalid KM policy')
    result = {**DEFAULT_POLICY, **value}
    if type(result['capacity_bits']) is not int or result['capacity_bits'] <= 0:
        raise ValueError('invalid KM capacity')
    for name in ('key_ttl_seconds', 'reservation_ttl_seconds'):
        if type(result[name]) not in (int, float) or not math.isfinite(result[name]) or result[name] <= 0:
            raise ValueError('invalid KM TTL')
    return result


