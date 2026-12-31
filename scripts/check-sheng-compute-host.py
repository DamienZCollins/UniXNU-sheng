#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Check sheng GPU publication, CPU references and probe reporting without a GPU."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "tools/sheng-compute"
PACKAGE = ROOT / "kits/sheng" if (ROOT / "kits/sheng").is_dir() else ROOT / "package"
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("compute", SRC / "check.py")
compute = importlib.util.module_from_spec(spec)
spec.loader.exec_module(compute)


def check_cpp():
    source = (PACKAGE / "GpuPowerProbe.cpp").read_text(encoding="utf-8")
    start = source.index("static bool registerMetalAccelerator(")
    end = source.index("\n}", start) + 2
    assert "registerMetalAccelerator(accelerator, attachParent)" in source[end:]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "registration.inc").write_text(source[start:end] + "\n", encoding="utf-8")
        for mac in (0, 1):
            exe = tmp / f"compute-{mac}"
            subprocess.run([os.environ.get("CXX", "clang++"), "-std=c++17", "-Wall", "-Wextra", "-Werror",
                            "-O1", "-g", "-fno-omit-frame-pointer", "-fsanitize=address,undefined",
                            "-fno-sanitize-recover=all", "-I", str(tmp), f"-DXNU_TARGET_OS_OSX={mac}",
                            str(SRC / "test.cpp"), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)


def check_reference():
    a, b = compute.inputs()
    expected = compute.reference(a, b)
    # Independent integer dot products and a scalar loss difference.
    for i in range(compute.N):
        for j in range(compute.N):
            dot = sum(int(a[i][k]*8) * int(b[k][j]*8) for k in range(compute.N))
            assert expected["product"][i*compute.N+j] == dot/64
    base = sum(expected["product"])
    a[3][5] += 1
    assert sum(compute.reference(a, b)["product"]) - base == expected["gradient"][3*compute.N+5]
    assert compute.compare(expected, expected)["status"] == "ok"
    corrupt = {key: list(values) for key, values in expected.items()}
    for i, key in enumerate(corrupt):
        corrupt[key][0] += [float("nan"), float("inf"), 1, -1][i]
    result = compute.compare(corrupt, expected)
    assert result["status"] == "failed" and result["mismatches"] == 4
    for invalid in ({}, dict(expected, product=[])):
        try:
            compute.compare(invalid, expected)
        except ValueError:
            continue
        raise AssertionError("accepted missing or truncated result")


def check_processes():
    info = dict(status="ok", test="info", single_a740=True, device=compute.DEVICE)
    ok = dict(info, test="compute", checked=4096, mismatches=0, nonfinite=0, max_finite_error=0)
    rms = dict(ok, test="mps-rms16", rounds=6, failed_rounds=0, max_finite_error=0.007, checked=36864)
    assert set(compute.COUNTS) == set(compute.CASES)
    assert compute.complete_result(rms, "mps-rms16")
    for bad in (dict(rms, rounds=5), dict(rms, max_finite_error=0.009),
                dict(rms, failed_rounds=1), dict(rms, max_finite_error=float("nan"))):
        assert not compute.complete_result(bad, "mps-rms16")

    def response(row, code=0):
        return subprocess.CompletedProcess([], code, stdout=json.dumps(row).encode())

    with patch.dict(os.environ, {}, clear=True):
        for wrong in (dict(info, device="Adreno 830"), dict(info, single_a740=False)):
            with patch.object(subprocess, "run", return_value=response(wrong)) as call:
                rows = list(compute.run("probe", ["compute", "torch"]))
                assert call.call_count == 1 and all(r["status"] == "unavailable" for r in rows[1:])
        with patch.object(subprocess, "run", side_effect=[response(info), response(ok)]):
            assert list(compute.run("probe", ["compute"])) == [info, ok]
        for bad in (response(dict(ok, checked=1)), response(dict(ok, mismatches=1)),
                    response(dict(ok, device="Adreno 830")), response(dict(ok, nonfinite=1)),
                    response(dict(ok, test="render")), response(ok, 1), response(ok, -6),
                    subprocess.TimeoutExpired([], 35), subprocess.CompletedProcess([], 0, stdout=b"bad")):
            with patch.object(subprocess, "run", side_effect=[response(info), bad]) as call:
                rows = list(compute.run("probe", ["compute", "mlx"]))
                assert call.call_count == 2
                assert rows[1]["status"] == "failed" and rows[2]["status"] == "unavailable"
        with patch.dict(os.environ, {"NM_V2_TEST_APPLE_FAMILY": "7"}):
            with patch.object(subprocess, "run", return_value=response(info)) as call:
                assert list(compute.run("probe", ["mps"]))[1]["status"] == "unavailable"
                assert call.call_count == 1
        with patch.object(compute.sys, "platform", "darwin"), patch.object(compute, "check_torch") as fake:
            fake.return_value = compute.reference(*compute.inputs())
            assert compute.complete_result(compute.framework("torch"), "torch")
            assert os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] == "0"
            fake.side_effect = compute.Unavailable("low-mps-budget")
            assert compute.framework("torch")["status"] == "unavailable"
            fake.side_effect = RuntimeError("private output")
            assert compute.framework("torch") == dict(test="torch", status="failed", detail="RuntimeError")


def check_framework_gates():
    torch, mlx = MagicMock(), MagicMock()
    modules = {"torch": torch, "mlx": mlx, "mlx.core": mlx.core}
    with (patch.dict(os.environ, {}, clear=True), patch.dict(sys.modules, modules),
          patch.object(compute.sys, "platform", "darwin")):
        torch.backends.mps.get_name.return_value = "Adreno 830"
        mlx.core.device_info.return_value = {"device_name": "Adreno 830"}
        assert compute.framework("torch")["detail"] == "mps-device-mismatch"
        assert compute.framework("mlx")["detail"] == "mlx-device-mismatch"
        torch.backends.mps.get_name.return_value = compute.DEVICE
        torch.mps.recommended_max_memory.return_value = compute.LIMIT - 1
        mlx.core.device_info.return_value = {"device_name": compute.DEVICE,
                                             "max_recommended_working_set_size": compute.LIMIT - 1}
        assert compute.framework("torch")["detail"] == "low-mps-budget"
        assert compute.framework("mlx")["detail"] == "low-mlx-budget"
        torch.tensor.assert_not_called()
        mlx.core.array.assert_not_called()
        torch.mps.recommended_max_memory.return_value = compute.LIMIT * 8
        torch.tensor.return_value.grad.device.type = "cpu"
        assert compute.framework("torch")["status"] == "failed"
        torch.mps.set_per_process_memory_fraction.assert_called_once_with(0.125)
        mlx.core.device_info.return_value["max_recommended_working_set_size"] = compute.LIMIT * 8
        mlx.core.default_device.return_value = "cpu"
        assert compute.framework("mlx")["detail"] == "mlx-gpu-selection"
        mlx.core.set_memory_limit.assert_called_once_with(compute.LIMIT)
        mlx.core.array.assert_not_called()


if __name__ == "__main__":
    subprocess.run(["bash", "-n", str(SRC / "build.sh")], check=True)
    check_cpp()
    check_reference()
    check_processes()
    check_framework_gates()
    print("PASS sheng Metal registration (both profiles), CPU and Q4 fixtures, failed probes and report handling")
