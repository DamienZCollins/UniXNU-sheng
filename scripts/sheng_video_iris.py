# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Prepare the 26C5035r encoder experiment outside the QcomIris checkout."""
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile


REVISION = "3944d594347d39c4723e6fb41ac37018483e13e5"
ORIGINAL = "8e227bfd0021e7fe11fbea5821356fe6fb15092ad5dae22f9343f98614e9ecb1"
RENDERED = "afd4f15b24d87bfa63596989256512309be82d09dcb758e649c05db97a482db5"
OVERLAY = Path(__file__).with_suffix(".patch")
OVERLAY_SHA = "2c99dbf6c29693713e36a047f4d9834256114bf17613186cafbe441d620389ef"


def checked_sources(root, expected):
    """Check the complete compile tree, Linux lock and fetcher, including names."""
    names = ["tools/source-lock.json", "tools/fetch-sources.py"]
    for directory in ("include", "src", "kernel", "shim"):
        for path in (root / directory).rglob("*"):
            if path.is_symlink():
                raise ValueError(f"Linked file in QcomIris encoder sources: {path}")
            if path.is_file():
                names.append(path.relative_to(root).as_posix())
    digest = hashlib.sha256()
    files = {}
    for name in sorted(names):
        path = root / name
        if path.resolve() != path:
            raise ValueError(f"Linked path in QcomIris encoder sources: {path}")
        files[name] = path.read_bytes().replace(b"\r\n", b"\n")
        digest.update(name.encode() + b"\0" + hashlib.sha256(files[name]).digest())
    if digest.hexdigest() != expected:
        raise ValueError(f"Unexpected QcomIris encoder sources, check {REVISION}")
    return files


def prepare(component, output, kit):
    component, output = component.resolve(), output.resolve()
    if component in (output, *output.parents):
        raise ValueError("QcomIris encoder staging must be outside the component")
    files = checked_sources(component, ORIGINAL)
    controls = (kit / "ShengVideoControl.inc").read_bytes().replace(b"\r\n", b"\n")
    files["kernel/ShengVideoControl.inc"] = controls
    patch = OVERLAY.read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(patch).hexdigest() != OVERLAY_SHA:
        raise ValueError("QcomIris encoder patch changed")
    staged = output / RENDERED
    if staged.is_symlink():
        raise ValueError("Refusing a linked QcomIris encoder staging directory")
    if not staged.exists():
        output.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output, prefix="iris-") as folder:
            tmp = Path(folder)
            for name, contents in files.items():
                (tmp / name).parent.mkdir(parents=True, exist_ok=True)
                (tmp / name).write_bytes(contents)
            # Keep git apply independent of the containing worktree and index.
            env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
            env["GIT_CEILING_DIRECTORIES"] = str(output)
            subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=error", "-"],
                           cwd=tmp, env=env, input=patch, check=True)
            checked_sources(tmp, RENDERED)
            tmp.rename(staged)
    if checked_sources(staged, RENDERED)["kernel/ShengVideoControl.inc"] != controls:
        raise ValueError("QcomIris encoder controls changed")
    return staged
