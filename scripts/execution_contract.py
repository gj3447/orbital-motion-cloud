"""Workload-neutral cost vocabulary and canonical decision bytes.

Keep these bytes compatible with historical K01 and resource-selection records.
This module must not import workloads, inspect hosts or read research artifacts.
"""
import hashlib
import json

COST_COMPONENTS = ('transfer', 'build', 'queue', 'execute', 'verify', 'rebind')
MAX_INTEGER = (1 << 63) - 1


class Refused(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Refused(message)


def canonical(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=True,
                          separators=(',', ':'), allow_nan=False).encode('ascii')
    except (TypeError, ValueError) as error:
        raise Refused('finite JSON value required') from error


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()
