"""Stage the sheng macOS OPEN join changes against Ath12kWifi 247804b."""
import hashlib
from pathlib import Path
import shutil


# Review the adapter and the exact upstream SME release before updating a pin.
SOURCE_SHA256 = {
    'src/nw_mainline.c': '6beaeac917a8f23d30ed94d87087b786abebb5d5c94d62780e856cc70f1aa94e',
    'src/nw_cfg80211_control.c': 'b50f7f008ece4ae55a12cb39a2d609af0b189a7e7aa754bfc67a78bb38636022',
    'userspace/nw_supplicant_frontend.c': '440b9d16af8e9964ab2255574d237fd362b83dbc0449518c38694b635841e62e',
    'tools/source-lock.json': 'f23882695f1c136c27b3f9cb36673bebad9ae1fc2af3fa787a98bd4add76c3c9',
}


def verified(module, name):
    data = (module / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != SOURCE_SHA256[name]:
        raise ValueError(f'Review sheng Wi-Fi join changes for the new Ath12kWifi {name}')
    return data.decode()


def replace(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f'Unexpected Ath12kWifi context: {old!r}')
    return text.replace(old, new)


def station(text):
    text = replace(text, '#define UI_BSS_MAX 128', '#include "WifiJoinScan.h"\n#define UI_BSS_MAX 128')
    start = text.index('  /* The Settings list already identifies candidate channels.')
    end = text.index('  if (password) { ui.password_length', start)
    original = text[start:end]
    # Keep the existing protected profile hint unchanged. No credential
    # bytes or BSS information leave the station's snapshot lock.
    return replace(text, original, '''  if (!password) {
    ui.frequency = sheng_wifi_join_open_frequency(
        bsses, bss_heard, bss_count, lx_boottime_ns() / 1000000ULL,
        channels_snap, channel_snap_count, ssid, length, address);
  } else {
''' + ''.join('  ' + line for line in original.splitlines(keepends=True)) + '  }\n')


def control(text):
    marker = 'static bool scan_cache_mark_valid;'
    text = replace(text, marker, marker + '\n#include "WifiJoinScanCfg.inc"')
    marker = '  if (observer.event) observer.event(view.header.operation, view.header.status, &view);'
    text = replace(text, marker, '  sheng_open_event(&view);\n' + marker)
    marker = '  owner = 0; generation++; snapshot_free(); nw_cfg80211_scan_cache_discard();'
    text = replace(text, marker, '  memset(&sheng_open, 0, sizeof(sheng_open));\n' + marker)
    marker = '  if (!request->req.n_channels) { kfree(request); return -EINVAL; }'
    text = replace(text, marker, marker + '''
  bool first_open = sheng_first_open_scan(&request->req);
  if (first_open && !freq_bytes) sheng_open_channels(&request->req, wiphy);''')
    marker = '  dev_hold(primary); nl80211_send_scan_start(rdev, primary->ieee80211_ptr);'
    text = replace(text, marker, '  if (first_open) sheng_open.first = false;\n' + marker)
    marker = '  return cfg80211_get_bss(&rdev->wiphy, channel, bssid, ssid, ssid_length, IEEE80211_BSS_TYPE_ESS, IEEE80211_PRIVACY_ANY);'
    text = replace(text, marker, '''  struct cfg80211_bss *bss = cfg80211_get_bss(&rdev->wiphy, channel, bssid, ssid, ssid_length,
                                              IEEE80211_BSS_TYPE_ESS, IEEE80211_PRIVACY_ANY);
  if (bss && sheng_open_active() && !sheng_open_peer(bss, ssid, ssid_length)) {
    cfg80211_put_bss(&rdev->wiphy, bss);
    return NULL;
  }
  return bss;''')
    marker = '  int result = cfg80211_mlme_auth(rdev, primary, &auth_request);'
    text = replace(text, marker, marker + '\n  if (!result && sheng_open_active()) sheng_open.first = false;')
    marker = '  struct cfg80211_assoc_request assoc_request = { .link_id = -1, .use_mfp = mfp };'
    # The existing cipher and WPA_VERSIONS consistency checks above stay
    # mandatory. Neither an absent password attribute nor a previously
    # authorized generation may convert a protected join to OPEN.
    return replace(text, marker, '''  if (sheng_open_active() != !pairwise) return -EINVAL;
  if (!pairwise) {
    size_t length;
    const u8 *ies = nw_control_get(request, NW_CONTROL_ATTR_IE, &length);
    if (group || akm || mfp || !sheng_wifi_join_open_ies(0, ies, length)) return -EINVAL;
  }
''' + marker)


def frontend(text):
    text = replace(text, '  if (!ssid || !ssid_length || ssid_length > 32 || password_length > 64 ||',
                   '  if (!password || !ssid || !ssid_length || ssid_length > 32 || password_length > 64 ||')
    marker = '  os_snprintf(text, sizeof(text), "SELECT_NETWORK %d", id);'
    return replace(text, marker, '''  /* The 2.12 SME carries wpa_proto over from the last protected network.
   * Reset it only for an explicit NONE profile, before fast association. */
  if (!password_length) supplicant->wpa_proto = 0;
''' + marker)


def stage_kernel(module, out, *, eap_kit=None):
    if eap_kit is not None:
        from sheng_wifi_eap import stage_kernel as stage_eap
        return stage_eap(module, out, eap_kit)
    verified(module, 'tools/source-lock.json')
    targets = {}
    for name, transform in [('src/nw_mainline.c', station), ('src/nw_cfg80211_control.c', control)]:
        data = transform(verified(module, name)).encode()
        dest = out / Path(name).name
        if module.resolve() in dest.resolve().parents or dest.is_symlink():
            raise ValueError('Wi-Fi join output overlaps the component')
        out.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        targets[name] = dest
    return targets


def stage_supplicant(module, out, *, enterprise=False):
    """Use the original builder in an empty temporary tree with private out/."""
    module = module.resolve()
    if module in out.resolve().parents or not out.is_dir() or any(out.iterdir()):
        raise ValueError('Expected an empty staging directory outside Ath12kWifi')
    lock = verified(module, 'tools/source-lock.json')
    name = 'userspace/nw_supplicant_frontend.c'
    if enterprise:
        from sheng_wifi_eap import supplicant_sources
        overrides = supplicant_sources(module)
    else:
        overrides = {name: frontend(verified(module, name)).encode()}
    # The pinned scripts derive their root from __file__. Keep the upstream
    # archive checks, makefile registration, flags and source report intact.
    (out / 'tools').mkdir()
    for tool in ('build-supplicant.py', 'prepare-supplicant.py', 'fetch-sources.py'):
        if 'tools/' + tool not in overrides:
            shutil.copyfile(module / 'tools' / tool, out / 'tools' / tool)
    (out / 'tools/source-lock.json').write_bytes(lock.encode())
    for directory in ('src', 'deps'):
        (out / directory).symlink_to(module / directory, target_is_directory=True)
    for directory in ('include', 'userspace'):
        if directory == 'include' and not enterprise:
            (out / directory).symlink_to(module / directory, target_is_directory=True)
            continue
        (out / directory).mkdir()
        for path in (module / directory).iterdir():
            relative = path.relative_to(module).as_posix()
            if relative not in overrides:
                if any(key.startswith(relative + '/') for key in overrides):
                    raise ValueError(f'Conflicting Wi-Fi staging directory: {relative}')
                (out / relative).symlink_to(path, target_is_directory=path.is_dir())
    for relative, data in overrides.items():
        dest = out / relative
        dest.parent.mkdir(exist_ok=True)
        with dest.open('xb') as staged:
            staged.write(data)
