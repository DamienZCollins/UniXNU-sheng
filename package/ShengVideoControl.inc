// SPDX-License-Identifier: GPL-2.0-only
// Included by the staged VtHost, in its encoder-only section. The guest
// serializes property updates and input submissions with the client lock.
constexpr const char *EncoderNames[] = {
    "RealTime", "AllowFrameReordering", "ExpectedFrameRate", "AverageBitRate",
    "ConstantBitRate", "MaxKeyFrameInterval"
};
enum : unsigned { RealTime, Reorder, Fps, Average, Constant, Interval,
                  Settings = sizeof EncoderNames / sizeof *EncoderNames };

unsigned encoderSetting(const char *name) {
    for (unsigned i = 0; i < Settings; ++i)
        if (!strcmp(name, EncoderNames[i])) return i;
    return Settings;
}

int encoderValue(const Session *s, unsigned i, Plist &p) {
    switch (i) {
    case RealTime: return p.boolean(s->encRealtime);
    case Reorder: return p.boolean(false);  // The wire delivers no decode timestamps.
    case Fps: return p.integer(s->encFrameRate ? s->encFrameRate : 30);
    case Average: return p.integer(s->encCbr ? 0 : s->encBitrate);
    case Constant: return p.integer(s->encCbr ? s->encBitrate : 0);
    case Interval: return p.integer(s->encGopSize);
    default: return -1;
    }
}

// Dictionary nodes and extended lengths must end before the offset table.
// Limit the number of keys examined on the guest's submission thread.
template<class Visit>
int encoderDictionary(const Param &param, Visit visit) {
    const auto *p = param.value;
    const uint32_t n = param.size;
    uint32_t offsets, refs;
    uint64_t objects, top, table, off;
    if (param.type != cc("=pls") || !plistMeta(p, n, offsets, refs, objects, top, table) ||
        !plistObjOffset(p, n, offsets, objects, table, top, off) || (p[off] >> 4) != 13) return -12902;
    const uint32_t bound = uint32_t(table) + 32;
    uint64_t at = off + 1, count;
    if (!plistLength(p, bound, at, p[off], count) || count > 64 || count > (table - at) / (2 * refs)) return -12902;
    for (uint64_t i = 0; i < count; ++i) {
        const uint64_t k = plistReadBE(p + at + i * refs, refs);
        const uint64_t v = plistReadBE(p + at + (count + i) * refs, refs);
        uint64_t key, value;
        if (!plistObjOffset(p, n, offsets, objects, table, k, key) ||
            !plistObjOffset(p, n, offsets, objects, table, v, value) || (p[key] >> 4) != 5) return -12902;
        uint64_t start = key + 1, len;
        char name[96];
        if (!plistLength(p, bound, start, p[key], len) || len >= sizeof name || len > table - start ||
            !len || memchr(p + start, 0, len)) return -12902;
        memcpy(name, p + start, len);
        name[len] = 0;
        const int error = visit(name, p, bound, value);
        if (error) return error;
    }
    return 0;
}

int frameOptions(const uint8_t *m, uint32_t n, bool &forceKey) {
    Param props;
    if (!param(m, n, cc(",fpr"), props) && !param(m, n, cc(",prp"), props)) return 0;
    bool seen = false;
    return encoderDictionary(props, [&](const char *name, const uint8_t *p, uint32_t bound, uint64_t off) {
        if (strcmp(name, "ForceKeyFrame") && strcmp(name, "EncoderForceKeyframe")) return 0;
        int64_t v;
        if (seen || !plistNodeInt(p, bound, off, v) || (v != 0 && v != 1)) return -12902;
        seen = true;
        forceKey = v != 0;
        return 0;
    });
}

int setEncoderCtrl(Session *s, uint32_t cid, uint32_t val) {
    uint32_t control[2] = {cid, val};
    return ioctl(s, IocSCtrl, control, sizeof control, sizeof control);
}

int applyEncoderControls(Session *s) {
    if (s->encFrameRate) {
        uint32_t parm[51] = {};
        parm[0] = TypeOutputMplane;
        parm[3] = 1;
        parm[4] = s->encFrameRate;
        if (ioctl(s, IocSParm, parm, sizeof parm, sizeof parm)) return -12911;
    }
    if ((s->encProfile >= 0 && setEncoderCtrl(s, hevcSession(s) ? CidHevcProfile : CidH264Profile, uint32_t(s->encProfile))) ||
        (s->encLevel >= 0 && setEncoderCtrl(s, hevcSession(s) ? CidHevcLevel : CidH264Level, uint32_t(s->encLevel))) ||
        setEncoderCtrl(s, CidBFrames, 0) ||
        (s->encCbr && setEncoderCtrl(s, CidBitrateMode, 1)) ||
        (s->encBitrate && setEncoderCtrl(s, CidBitrate, s->encBitrate)) ||
        (s->encGopSize && setEncoderCtrl(s, CidGopSize, s->encGopSize))) return -12911;
    return 0;
}

int encoderProperties(Session *s, const uint8_t *m, uint32_t n, bool multiple) {
    if (!s || !s->encoder) return -12903;
    uint32_t values[Settings] = {}, mask = 0;
    auto set = [&](const char *name, const uint8_t *p, uint32_t bound, uint64_t off) {
        const unsigned i = encoderSetting(name);
        if (i == Settings) return -12900;
        int64_t value;
        if ((mask & (1u << i)) || !plistNodeInt(p, bound, off, value, i == Fps) || value < 0 || value > INT32_MAX) return -12902;
        if (i <= Reorder ? value > 1 : (p[off] == 8 || p[off] == 9 || !value)) return -12902;
        if (i == Fps && value > 240) return -12902;
        if ((i == Average || i == Constant) && value > 160000000) return -12902;
        values[i] = uint32_t(value);
        mask |= 1u << i;
        return 0;
    };
    Param val;
    if (multiple) {
        if (!param(m, n, cc(",pro"), val) && !param(m, n, cc(",prp"), val) && !param(m, n, cc(",val"), val)) return -12902;
        if (const int error = encoderDictionary(val, set)) return error;
    } else {
        Param key;
        char name[96];
        if (!param(m, n, cc(",key"), key) || key.type != cc("=pls") || !plistString(key.value, key.size, name, sizeof name) ||
            !param(m, n, cc(",val"), val) || val.type != cc("=pls")) return -12902;
        if (!strcmp(name, "ProfileLevel")) {
            char profile[64];
            if (s->open || !plistString(val.value, val.size, profile, sizeof profile)) return -12902;
            if (hevcSession(s)) {
                if (strncmp(profile, "HEVC_Main", 9)) return -12900;
                s->encProfile = 0;  // Retain the pinned Main10 to 8-bit Main clamp.
            } else if (!strncmp(profile, "H264_Baseline", 13)) s->encProfile = 0;
            else if (!strncmp(profile, "H264_Main", 9)) s->encProfile = 2;
            else if (!strncmp(profile, "H264_High", 9)) s->encProfile = 4;
            else return -12900;
            return 0;
        }
        uint32_t offsets, refs;
        uint64_t objects, top, table, off;
        if (!plistMeta(val.value, val.size, offsets, refs, objects, top, table) ||
            !plistObjOffset(val.value, val.size, offsets, objects, table, top, off)) return -12902;
        if (const int error = set(name, val.value, uint32_t(table) + 32, off)) return error;
    }
    // Validate the complete request before changing session or hardware state.
    if (values[Constant] && values[Average]) return -12902;
    if (s->open) {
        if (values[Fps] || values[Constant] || (values[Average] && s->encCbr)) return -12902;
        // Never attempt a multi-control update with a partial hardware commit.
        if (values[Average] && values[Interval]) return -12902;
        if ((values[Average] && setEncoderCtrl(s, CidBitrate, values[Average])) ||
            (values[Interval] && setEncoderCtrl(s, CidGopSize, values[Interval]))) return -12911;
    }
    if (mask & (1u << RealTime)) s->encRealtime = values[RealTime] != 0;
    if (values[Fps]) s->encFrameRate = values[Fps];
    if (values[Interval]) s->encGopSize = values[Interval];
    if (values[Constant] || values[Average]) {
        s->encCbr = values[Constant] != 0;
        s->encBitrate = s->encCbr ? values[Constant] : values[Average];
    }
    return 0;
}
