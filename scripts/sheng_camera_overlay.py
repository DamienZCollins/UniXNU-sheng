# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage the sheng 26C5035r camera changes outside the pinned checkout."""
import hashlib
import re
from pathlib import Path


# All 19 headers and implementation files at QcomCamera 8d4d13150ff062154538525111593afec412b330.
PIN = "05c3b5c49e2dedfa5f2f93e407a3d4f6c70072c1e7b1ebf359689d0afd52300b"
PKG = Path(__file__).resolve().parents[1] / "package"


def replace_one(text, original, replacement):
    if text.count(original) != 1:
        raise ValueError(f"QcomCamera overlay anchor changed: {original!r}")
    return text.replace(original, replacement)


def array_count(name):
    return f"(uint32_t)(sizeof({name}) / sizeof({name}[0]))"


def prepare(component, out):
    component, out = component.resolve(), out.resolve()
    if out == component or component in out.parents:
        raise ValueError("Camera staging must be outside QcomCamera")
    names = sorted(p.relative_to(component).as_posix()
                   for directory in ("include", "kernel", "src")
                   for p in (component / directory).iterdir()
                   if p.suffix in (".c", ".cpp", ".h") and p.is_file())
    sources = {name: (component / name).read_bytes().replace(b"\r\n", b"\n") for name in names}
    digest = hashlib.sha256()
    for name, data in sources.items():
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    if digest.hexdigest() != PIN:
        raise ValueError("Unrecognized QcomCamera sources, expected 8d4d13150ff0")

    bridge = sources["kernel/QcomCameraDarwin.cpp"].decode()
    bridge = replace_one(bridge, "void csidIrqDispatch(uint32_t idx)\n{",
                         '} // namespace\n#include "ShengCameraBridge.inc"\nnamespace {\n'
                         'void csidIrqDispatch(uint32_t idx)\n{\n    if (!shengcam::enterIrq()) return;')
    bridge = replace_one(bridge, "    syncStats();\n}\n\nvoid csidLite0Isr",
                         "    syncStats();\n    shengcam::exitIrq();\n}\n\nvoid csidLite0Isr")
    bridge = replace_one(bridge, "    IOFreeData(dbCopy, SM8550_CAM_SZ_CMD_DB);",
                         "    if (!rc) shengcam::findSupply(dbCopy);\n    IOFreeData(dbCopy, SM8550_CAM_SZ_CMD_DB);")
    bridge = replace_one(bridge, "    gCam.initialized = true;",
                         "    if (!shengcam::parked()) gCam.pipe.sensors_awake = 1;\n    gCam.initialized = true;")
    # Partial allocation at probe must never lose the other wired 11.2 MiB descriptor.
    for i in (0, 1):
        old = f"!allocSharedDma(gCam.sharedDma[{i}], kSharedDmaBytes)"
        bridge = replace_one(bridge, old, f"(!gCam.sharedDma[{i}].va && {old})")

    # YUY2 is Y0 U0 Y1 V0. Relative to U, V is +2, while NV12 uses +1.
    isp = sources["src/QcomCamIsp.c"].decode()
    head, body = isp.split("static void denoise_chroma_pairs(")
    body, tail = body.split("int qcom_cam_debayer_raw10_to_nv12(")
    body = replace_one(body, "    const int32_t cthr", "    const size_t v = pair_stride / 2U;\n    const int32_t cthr")
    body = replace_one(body, "cur[pair_stride + 1U]", "cur[pair_stride + v]")
    if body.count("[1]") != 6:
        raise ValueError("QcomCamera chroma index count changed")
    # The old chroma pass accidentally smoothed every other Y. Instead
    # filter a small luma impulse once, symmetrically, where both neighbours
    # are inside the noise threshold. Preserve the NV12 pass and strong edges.
    head = replace_one(head, "            if (diff <= hthr) {",
                       "            if (diff <= hthr || (step == 2U && abs_i32(prev - cur) <= hthr &&\n"
                       "                                 abs_i32(cur - next) <= hthr)) {")
    isp = head + "static void denoise_chroma_pairs(" + body.replace("[1]", "[v]") + "int qcom_cam_debayer_raw10_to_nv12(" + tail

    pipeline = sources["src/QcomCamPipeline.c"].decode()
    pipeline = replace_one(pipeline, "s->ready_buf  = done_idx;",
                           "__atomic_store_n(&s->ready_buf, done_idx, __ATOMIC_RELEASE);")
    pipeline = replace_one(pipeline,
        "    (void)qcom_cam_cci_reset_init(&p->ops, d->cci_region, (int)p->bringup.cci_clk_37m5, QCOM_CAM_CCI_FAST);",
        "    if (!qcom_cam_cci_reset_init(&p->ops, d->cci_region, (int)p->bringup.cci_clk_37m5, QCOM_CAM_CCI_FAST)) return -6;")

    # Avoid an unbounded read loop on a bad CCI MMIO response. The FIFO
    # contains a leading status byte plus the requested data, in words.
    cci = sources["src/QcomCamCci.c"].decode()
    cci = replace_one(cci, "    while (level > 0U) {",
                      "    if (level > (len + 4U) / 4U) return CCI2_ERR_SHORT_READ;\n    while (level > 0U) {")
    # Do not spend two full CCI timeouts per entry across an entire mode
    # table when a sensor stops responding. Keep the upstream single retry.
    sensor = sources["src/QcomCamSensor.c"].decode()
    before, stream = sensor.split("uint32_t qcom_cam_sensor_start_stream(")
    stream, after = stream.split("void qcom_cam_sensor_stop_stream(")
    # Every setup write is mandatory, including the ones outside the two
    # mode tables. A rejected reset or partial exposure must not start DMA delivery.
    stream, checks = re.subn(r"        \(void\)(qcom_cam_(?:cci_write_reg|sensor_set_exposure|sensor_set_gain)\([^;]+\));",
                             r"        first_err = \1;\n        if (first_err) { if (out_first_err) *out_first_err = first_err; return first_err; }",
                             stream)
    if checks != 11:
        raise ValueError("Camera setup sequence changed")
    sensor = before + "uint32_t qcom_cam_sensor_start_stream(" + stream + "void qcom_cam_sensor_stop_stream(" + after
    sensor = replace_one(sensor, "            if (err == 0U && out_ok) (*out_ok)++;",
                         "            if (err) return first_err;\n            if (out_ok) (*out_ok)++;")
    # write_table reports even a successfully retried transaction. Count
    # acknowledged writes before deciding whether to stop the session.
    for start, mode in (("kS5kjn1InitRegs", "kS5kjn1Mode4080x2296Regs"),
                        ("kOv32d40InitRegs", "kOv32d40Mode3264x1836Regs")):
        end = f"{array_count(mode)}, out_ok);\n        if (first_err == 0U) first_err = e2;"
        sensor = replace_one(sensor, end, end +
                             f"\n        if (out_ok && *out_ok == {array_count(start)} + {array_count(mode)}) first_err = 0U;"
                             "\n        if (first_err) { if (out_first_err) *out_first_err = first_err; return first_err; }")
    rendered = {"QcomCameraDarwin.cpp": bridge, "QcomCamIsp.c": isp, "QcomCamPipeline.c": pipeline,
                "QcomCamCci.c": cci, "QcomCamSensor.c": sensor}
    out.mkdir(parents=True, exist_ok=True)
    for name, text in rendered.items():
        if (out / name).is_symlink():
            raise ValueError("Refusing to overwrite a linked camera source")
        (out / name).write_bytes(text.encode())
    inputs = [component / name for name in names]
    inputs += [Path(__file__).resolve(), PKG / "ShengCamera.h", PKG / "ShengCameraFocus.h",
               PKG / "ShengCameraBridge.inc", PKG / "ShengUvcProto.h"]
    return {name: out / name for name in rendered}, inputs
