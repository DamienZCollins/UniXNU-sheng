#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Run explicit sheng probes in separate processes. No model or package downloads."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys

DEVICE = "Qualcomm Adreno 740 (NativeMetal V2)"
LIMIT = 128 * 1024 * 1024
N = 64
NATIVE = ("render", "compute", "reduce", "simd", "affine", "mps", "mps-rms32", "mps-rms16")
PYTHON = ("mlx", "torch")
CASES = NATIVE + PYTHON + ("ggml-f32", "ggml-q4")
EXIT = {"ok": 0, "unavailable": 2, "failed": 1}
COUNTS = {
    "render": 64*32*4, "compute": N*N, "reduce": 128*2, "simd": 8*8, "affine": 8*8,
    "mps": N*N, "mps-rms32": 6*3*2048, "mps-rms16": 6*3*2048,
    "mlx": 2*N*N+2*N, "torch": 2*N*N+2*N, "ggml-f32": N*N, "ggml-q4": N*N,
}


class Unavailable(Exception):
    """A fixed diagnostic code, safe for the local JSON report."""


def inputs():
    a = [[((i*19 + j*7 + i*j + 3) % 23 - 11) / 8 for j in range(N)] for i in range(N)]
    b = [[((i*5 + j*3 + (i//16)*(j+1)) % 16 - 8) / 8 for j in range(N)] for i in range(N)]
    return a, b


def reference(a, b):
    # Loss = sum(A @ B). The derivative w.r.t. each row of A is the row
    # sums of B. All operations, including the backward pass, are exact in FP32.
    product = [[sum(x*y for x, y in zip(row, col)) for col in zip(*b)] for row in a]
    return {"product": [x for row in product for x in row],
            "gradient": [sum(row) for row in b] * N,
            "argmin": [row.index(min(row)) for row in product],
            "argmax": [row.index(max(row)) for row in product]}


def compare(actual, expected):
    if set(actual) != set(expected):
        raise ValueError("missing output")
    counts = {}
    for key, wanted in expected.items():
        values = actual[key]
        if len(values) != len(wanted):
            raise ValueError("invalid shape")
        counts[key] = sum(not math.isfinite(v) or v != w for v, w in zip(values, wanted))
    errors = sum(counts.values())
    return dict(status="failed" if errors else "ok", mismatches=errors,
                checked=sum(map(len, expected.values())), errors_by_operation=counts)


def complete_result(row, test):
    if (row.get("device") != DEVICE or row.get("checked") != COUNTS[test] or
            type(row.get("mismatches")) is not int or row["mismatches"] != 0):
        return False
    if test in PYTHON:
        return row.get("errors_by_operation") == dict(product=0, gradient=0, argmin=0, argmax=0)
    limit = {"mps-rms16": 0.008, "mps-rms32": 0.00002}.get(test, 0)
    error = row.get("max_finite_error")
    if (row.get("single_a740") is not True or row.get("nonfinite") != 0 or
            type(error) not in (int, float) or not 0 <= error <= limit):
        return False
    if test.startswith("mps-rms"):
        return row.get("rounds") == 6 and row.get("failed_rounds") == 0
    return True


def check_torch(a, b):
    # The worker environment is set before the import. PyTorch reads this
    # flag when registering the MPS backend.
    import torch
    backend = torch.backends.mps
    if not backend.is_built():
        raise Unavailable("torch-without-mps")
    if not backend.is_available():
        raise Unavailable("mps-unavailable")
    if not hasattr(backend, "get_name"):
        raise Unavailable("mps-name-api-missing")
    if backend.get_name() != DEVICE:
        raise Unavailable("mps-device-mismatch")
    if not all(hasattr(torch.mps, k) for k in ("recommended_max_memory", "set_per_process_memory_fraction")):
        raise Unavailable("mps-budget-api-missing")
    cap = torch.mps.recommended_max_memory()
    if cap < LIMIT:
        raise Unavailable("low-mps-budget")
    torch.mps.set_per_process_memory_fraction(LIMIT / cap)
    x = torch.tensor(a, device="mps", dtype=torch.float32, requires_grad=True)
    w = torch.tensor(b, device="mps", dtype=torch.float32)
    out = x @ w
    out.sum().backward()
    tensors = dict(product=out, gradient=x.grad, argmin=out.argmin(dim=1), argmax=out.argmax(dim=1))
    if any(t is None or t.device.type != "mps" for t in tensors.values()):
        raise RuntimeError("MPS output expected")
    torch.mps.synchronize()
    return {k: v.detach().cpu().flatten().tolist() for k, v in tensors.items()}


def check_mlx(a, b):
    import mlx.core as mx
    if not mx.metal.is_available():
        raise Unavailable("mlx-metal-unavailable")
    info = mx.device_info(mx.gpu) if hasattr(mx, "device_info") else mx.metal.device_info()
    if info.get("device_name") != DEVICE:
        raise Unavailable("mlx-device-mismatch")
    if not all(hasattr(mx, k) for k in ("set_memory_limit", "set_cache_limit")):
        raise Unavailable("mlx-budget-api-missing")
    if info.get("max_recommended_working_set_size", 0) < LIMIT:
        raise Unavailable("low-mlx-budget")
    mx.set_memory_limit(LIMIT)
    mx.set_cache_limit(0)
    mx.set_default_device(mx.gpu)
    if mx.default_device() != mx.gpu:
        raise Unavailable("mlx-gpu-selection")
    x, w = mx.array(a, mx.float32), mx.array(b, mx.float32)
    out = mx.matmul(x, w, stream=mx.gpu)
    gradient = mx.grad(lambda t: mx.sum(mx.matmul(t, w, stream=mx.gpu), stream=mx.gpu))(x)
    tensors = dict(product=out, gradient=gradient, argmin=mx.argmin(out, axis=1, stream=mx.gpu),
                   argmax=mx.argmax(out, axis=1, stream=mx.gpu))
    mx.eval(*tensors.values())
    mx.synchronize(mx.gpu)
    return {k: v.flatten().tolist() for k, v in tensors.items()}


def framework(test):
    if sys.platform != "darwin" or "NM_V2_TEST_APPLE_FAMILY" in os.environ:
        return dict(test=test, status="unavailable", detail="require-native-macos")
    os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] = "0"
    a, b = inputs()
    try:
        actual = {"torch": check_torch, "mlx": check_mlx}[test](a, b)
        return dict(test=test, device=DEVICE, **compare(actual, reference(a, b)))
    except Unavailable as exc:
        return dict(test=test, status="unavailable", detail=str(exc))
    except ModuleNotFoundError as exc:
        if exc.name in ("mlx", "torch"):
            return dict(test=test, status="unavailable", detail="package-missing")
        return dict(test=test, status="failed", detail="dependency-missing")
    except Exception as exc:
        return dict(test=test, status="failed", detail=type(exc).__name__)


def child(executable, test):
    cmd = ([sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--worker", test]
           if test in PYTHON else [str(executable), test])
    try:
        # No raw framework logs or exception messages in the machine report.
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=35, check=False)
    except subprocess.TimeoutExpired:
        return dict(test=test, status="failed", detail="timeout")
    except OSError:
        return dict(test=test, status="unavailable", detail="executable")
    if proc.returncode < 0:
        return dict(test=test, status="failed", detail="signal", signal=-proc.returncode)
    try:
        row = json.loads(proc.stdout)
        if (not isinstance(row, dict) or row.get("test") != test or
                EXIT.get(row.get("status")) != proc.returncode):
            raise ValueError
        if row["status"] == "ok" and test != "info" and not complete_result(row, test):
            raise ValueError
        return row
    except (ValueError, TypeError, UnicodeError):
        return dict(test=test, status="failed", detail="invalid-report", exit_code=proc.returncode)


def run(executable, tests):
    info = child(executable, "info")
    yield info
    if (info["status"] != "ok" or info.get("single_a740") is not True or
            info.get("device") != DEVICE or "NM_V2_TEST_APPLE_FAMILY" in os.environ):
        for test in tests:
            yield dict(test=test, status="unavailable", detail="device-preflight")
        return
    for index, test in enumerate(tests):
        row = child(executable, test)
        yield row
        # Stop submitting work after a timeout, crash or failed command.
        if row.get("detail") in ("signal", "timeout", "invalid-report") or row.get("step") == "command-completion":
            for rest in tests[index+1:]:
                yield dict(test=rest, status="unavailable", detail="previous-runtime-failure")
            break


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--worker" and sys.argv[2] in PYTHON:
        row = framework(sys.argv[2])
        print(json.dumps(row))
        return EXIT[row["status"]]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("probe", type=Path, help="path to the locally built sheng-compute binary")
    parser.add_argument("tests", nargs="*", help="native or any of " + ", ".join(CASES))
    args = parser.parse_args()
    selected = []
    for test in args.tests:
        if test == "native":
            selected.extend(NATIVE)
        elif test in CASES:
            selected.append(test)
        else:
            parser.error("unknown test " + test)
    if sys.platform != "darwin":
        print(json.dumps(dict(test="info", status="unavailable", detail="requires-macos")))
        return 2
    codes = set()
    for row in run(args.probe.resolve(), list(dict.fromkeys(selected))):
        print(json.dumps(row, sort_keys=True), flush=True)
        codes.add(EXIT[row["status"]])
    return 1 if 1 in codes else 2 if 2 in codes else 0


if __name__ == "__main__":
    raise SystemExit(main())
