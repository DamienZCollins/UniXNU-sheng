#!/usr/bin/env python3
"""Test the read-only power summary without a device or recorded user data."""
from pathlib import Path
import subprocess

script = Path(__file__).with_name('maintenance-sample.sh').read_text(encoding='utf-8')
begin = script.index('charge_summary() {')
end = script.index('\n}\n', begin) + 3
inputs = """charger: on=1 auth=253c1f17 serial=example
charger: on=1 auth=1f07
charger: on=1 auth=02501F07
charger: on=0 auth=00000000
charger: on=0 auth=bad_value
charger: auth=123456789
charger-thermal: v=40578 fault=24 fcc=10000/10000
unrelated: pct=5
"""
expected = """charger: on=1 target_pct=60 smart_active=1 limit_fault=0
charger: on=1 target_pct=0 smart_active=0 limit_fault=0
charger: on=1 target_pct=80 smart_active=0 limit_fault=1
charger: on=0 target_pct=0 smart_active=0 limit_fault=0
charger: on=0
charger:
charger-thermal: v=40578 fault=24 fcc=10000/10000
"""
result = subprocess.run(['bash', '-c', 'export LC_ALL=C\n' + script[begin:end] + 'charge_summary'],
                        input=inputs, text=True, stdout=subprocess.PIPE, check=True)
if result.stdout != expected:
    raise SystemExit(f'Unexpected charge summary: {result.stdout!r}')
print('PASS: charge flags, malformed values, ADC fault counter and field filtering')
