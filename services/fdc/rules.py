"""Pure rules for the synthetic equipment monitor; limits are not process recipes."""

import math

DEFAULT_LIMITS = {'lower': 20.0, 'upper': 30.0, 'dwellSeconds': 12.0, 'staleSeconds': 8.0}


def limits(values):
    if set(values) != set(DEFAULT_LIMITS):
        raise ValueError('Provide lower, upper, dwellSeconds and staleSeconds')
    result = {}
    for key, value in values.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError('Limits must be finite numbers')
        result[key] = float(value)
    if not -100 <= result['lower'] < result['upper'] <= 200:
        raise ValueError('Require -100 <= lower < upper <= 200')
    if not 4 <= result['dwellSeconds'] <= 300 or not 4 <= result['staleSeconds'] <= 300:
        raise ValueError('Timeouts must be 4–300 seconds')
    return result


def measurement(value, settings):
    """Equality with a limit is accepted; excursions alone cause an alarm."""
    return value < settings['lower'] or value > settings['upper']


def timed_out(now, since, seconds):
    return now - since >= seconds
