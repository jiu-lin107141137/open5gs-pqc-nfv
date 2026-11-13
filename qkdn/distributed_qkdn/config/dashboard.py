"""Local read-only dashboard and node telemetry timing."""
import math


def settings(value):
    defaults = {'enabled': False, 'port': 8766, 'telemetry_interval_seconds': 1,
                'stale_after_seconds': 4, 'offline_after_seconds': 12}
    if not isinstance(value, dict) or set(value)-set(defaults):
        raise ValueError('invalid dashboard configuration')
    result = {**defaults, **value}
    if type(result['enabled']) is not bool or type(result['port']) is not int or not 1 <= result['port'] <= 65535:
        raise ValueError('invalid dashboard listener')
    for name in ('telemetry_interval_seconds', 'stale_after_seconds', 'offline_after_seconds'):
        if type(result[name]) not in (int, float) or not math.isfinite(result[name]) or result[name] <= 0:
            raise ValueError('invalid telemetry timing')
    if not result['telemetry_interval_seconds'] < result['stale_after_seconds'] < result['offline_after_seconds']:
        raise ValueError('require telemetry interval < stale threshold < offline threshold')
    return result
