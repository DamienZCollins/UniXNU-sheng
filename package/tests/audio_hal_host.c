/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Exercise actual HAL property implementations without opening any audio device. */
#include <assert.h>
#include <limits.h>
#include <stdio.h>
#ifdef SHENG_AUDIO_MODEL
#include "audio_hal_model.h"
#else
#include "../../hal/ShengAudioPlugIn.c"
#endif

static unsigned storageReads, storageWrites, notifications;
static int storedMode;
static OSStatus changed(AudioServerPlugInHostRef h, AudioObjectID o, UInt32 n, const AudioObjectPropertyAddress *a) {
    (void)h; (void)o; (void)n; (void)a;
    notifications++;
    return 0;
}
static OSStatus copyStored(AudioServerPlugInHostRef h, CFStringRef key, CFPropertyListRef *out) {
    (void)h;
    assert(CFEqual(key, CFSTR("ShengEffectsMode")));
    storageReads++;
    *out = CFNumberCreate(NULL, kCFNumberIntType, &storedMode);
    return 0;
}
static OSStatus writeStored(AudioServerPlugInHostRef h, CFStringRef key, CFPropertyListRef value) {
    (void)h; (void)key; (void)value;
    storageWrites++;
    return 0;
}
static void assertBypassed(const AudioObjectPropertyAddress *a) {
    CFPropertyListRef out = NULL;
    UInt32 written = 0;
    assert(!GetPropertyData(NULL, kDevice, 0, a, 0, NULL, sizeof out, &written, &out));
    assert(written == sizeof out && out && CFGetTypeID(out) == CFNumberGetTypeID());
    int read = -1;
    assert(CFNumberGetValue((CFNumberRef)out, kCFNumberIntType, &read) && read == 0);
    CFRelease(out);
}

static void checkEndpoints(void) {
    AudioObjectPropertyAddress a = {kAudioPlugInPropertyDeviceList, kAudioObjectPropertyScopeGlobal, 0};
    UInt32 written = 0, size = 0, ids[5] = {0};
    assert(!GetPropertyDataSize(NULL, kPlugIn, 0, &a, 0, NULL, &size) && size == 2 * sizeof(AudioObjectID));
    assert(!propertyData(kPlugIn, &a, 0, NULL, sizeof ids, &written, ids));
    assert(written == size && ids[0] == kDevice && ids[1] == kMicDevice);
    assert(!propertyData(kPlugIn, &a, 0, NULL, 4, &written, ids) && written == 4 && ids[0] == kDevice);
    for (unsigned input = 0; input < 2; ++input) {
        const AudioObjectID device = input ? kMicDevice : kDevice;
        const AudioObjectID stream = input ? kInStream : kOutStream;
        CFStringRef uid = NULL;
        a.mScope = kAudioObjectPropertyScopeGlobal;
        a.mSelector = kAudioDevicePropertyDeviceUID;
        assert(!propertyData(device, &a, 0, NULL, sizeof uid, &written, &uid));
        assert(CFEqual(uid, input ? CFSTR("ShengAudioMicrophone") : CFSTR("ShengAudioDevice")));
        a.mSelector = kAudioPlugInPropertyTranslateUIDToDevice;
        assert(!propertyData(kPlugIn, &a, sizeof uid, &uid, sizeof ids, &written, ids) && ids[0] == device);
        a.mSelector = kAudioObjectPropertyOwner;
        assert(!propertyData(stream, &a, 0, NULL, sizeof ids, &written, ids) && ids[0] == device);
        a.mSelector = kAudioDevicePropertyStreams;
        assert(!propertyData(device, &a, 0, NULL, sizeof ids, &written, ids) && written == 4 && ids[0] == stream);
        a.mScope = input ? kAudioObjectPropertyScopeOutput : kAudioObjectPropertyScopeInput;
        assert(!propertyData(device, &a, 0, NULL, sizeof ids, &written, ids) && written == 0);
        a.mSelector = kAudioDevicePropertyDeviceCanBeDefaultDevice;
        assert(!propertyData(device, &a, 0, NULL, sizeof ids, &written, ids) && !ids[0]);
        Boolean will = false, inPlace = false;
        assert(!WillDoIOOperation(NULL, device, 0, kAudioServerPlugInIOOperationReadInput, &will, &inPlace));
        assert(will == input && inPlace);
        assert(!WillDoIOOperation(NULL, device, 0, kAudioServerPlugInIOOperationWriteMix, &will, &inPlace));
        assert(will == !input && inPlace);
    }
    a.mScope = kAudioObjectPropertyScopeGlobal;
    a.mSelector = kAudioSelectorControlPropertyAvailableItems;
    assert(!propertyData(kInSource, &a, 0, NULL, sizeof ids, &written, ids));
    assert(written == 8 && ids[0] == 1 && ids[1] == 2);
    a.mSelector = kAudioSelectorControlPropertyItemName;
    CFStringRef name = NULL;
    assert(!propertyData(kInSource, &a, sizeof(UInt32), &ids[1], sizeof name, &written, &name));
    assert(CFEqual(name, CFSTR("Microphone (Quiet Gate)")));
    a.mSelector = kAudioSelectorControlPropertyCurrentItem;
    Boolean settable = false;
    assert(!IsPropertySettable(NULL, kInSource, 0, &a, &settable) && settable);
    UInt32 source = 3;
    assert(setProperty(kInSource, &a, 4, &source) == kAudioHardwareIllegalOperationError);
    assert(!(gControl->state & ShengAudioMicGate));
    source = 2;
    assert(!setProperty(kInSource, &a, 4, &source) && (gControl->state & ShengAudioMicGate));
    source = 1;
    assert(!setProperty(kInSource, &a, 4, &source) && !(gControl->state & ShengAudioMicGate));
}

#ifdef SHENG_AUDIO_MODEL
static void checkIO(void) {
    static int16_t output[2 * SHENG_AUDIO_RING_FRAMES];
    gOut = output;
    gControl->state = ShengAudioOutputReady;
    gControl->out_anchor_host = 1000;
    gControl->in_anchor_host = 2000;
    gHostTicksPerFrame = 500;
    gZeroPeriod = 8192;
    now = 51000;
    assert(!inputMaps && !calls[ShengAudioStartInput]);
    assert(!StartIO(NULL, kDevice, 1) && !StartIO(NULL, kDevice, 2));
    assert(!inputMaps && calls[ShengAudioStartOutput] == 1 && !calls[ShengAudioStartInput]);
    assert(StartIO(NULL, kMicDevice, 3) == kAudioHardwareNotRunningError && !inputMaps);
    gControl->state |= ShengAudioInputReady;
    failMap = 1;
    assert(StartIO(NULL, kMicDevice, 3) == kAudioHardwareNotRunningError && !gIn);
    failMap = 0;
    failRequest = ShengAudioStartInput;
    assert(StartIO(NULL, kMicDevice, 3) == kAudioHardwareNotRunningError && !gCaptureIO.users);
    failRequest = -1;
    now = 102000;
    assert(!StartIO(NULL, kMicDevice, 3) && !StartIO(NULL, kMicDevice, 4));
    assert(gCaptureIO.users == 2 && gPlaybackIO.users == 2 && calls[ShengAudioStartInput] == 2);
    UInt64 stamp, seed;
    Float64 time;
    assert(!GetZeroTimeStamp(NULL, kMicDevice, 3, &time, &stamp, &seed) && time == 200 && stamp == 102000);
    gControl->in_seq = 1;
    assert(GetZeroTimeStamp(NULL, kMicDevice, 3, &time, &stamp, &seed) == kAudioHardwareNotRunningError);
    assert(!GetZeroTimeStamp(NULL, kDevice, 1, &time, &stamp, &seed) && time == 100 && stamp == 51000);
    gControl->in_seq = 2;
    AudioServerPlugInIOCycleInfo mix = {0};
    float pcm[4] = {0.5f, -0.5f, 0.25f, -0.25f};
    gControl->out_consumed = 300;
    mix.mOutputTime.mSampleTime = 300;
    assert(!DoIOOperation(NULL, kDevice, kOutStream, 1, kAudioServerPlugInIOOperationWriteMix, 2, &mix, pcm, NULL));
    assert(output[600] > 16000 && output[601] < -16000 && gControl->out_written == 302);
    const int16_t saved = output[600];
    mix.mOutputTime.mSampleTime = 300 + SHENG_AUDIO_RING_FRAMES;
    assert(!DoIOOperation(NULL, kDevice, kOutStream, 1, kAudioServerPlugInIOOperationWriteMix, 2, &mix, pcm, NULL));
    assert(output[600] == saved && gControl->out_written == 302 && gControl->late_drops == 2);
    assert(!StopIO(NULL, kDevice, 1) && !calls[ShengAudioStopOutput]);
    assert(!StopIO(NULL, kDevice, 2) && calls[ShengAudioStopOutput] == 1 && !calls[ShengAudioStopInput]);

    AudioServerPlugInIOCycleInfo info = {0};
    float samples[4] = {1,1,1,1};
    info.mInputTime.mSampleTime = 198;
    for (unsigned i = 0; i < 300; ++i) micSamples[i] = 16384;
    gControl->in_written = 230;
#define READ_MIC() DoIOOperation(NULL, kMicDevice, kInStream, 3, kAudioServerPlugInIOOperationReadInput, 4, &info, samples, NULL)
    assert(!READ_MIC() && !samples[0] && !samples[3]);
    gControl->state |= ShengAudioInputRunning;
    assert(!READ_MIC() && !samples[0] && !samples[1] && samples[2] == 0.5f && samples[3] == 0.5f);
    info.mInputTime.mSampleTime = -2;
    assert(!READ_MIC() && !samples[0] && !samples[3]);
    info.mInputTime.mSampleTime = NAN;
    assert(!READ_MIC() && !samples[0] && !samples[3]);
    info.mInputTime.mSampleTime = 205;
    assert(!READ_MIC() && samples[0] == 0.5f);
    assert(!setInputControl(kInMute, 1) && !READ_MIC() && !samples[0] && calls[ShengAudioStopInput] == 1);
    assert(!setInputControl(kInMute, 1) && calls[ShengAudioStopInput] == 1);
    failRequest = ShengAudioStartInput;
    assert(setInputControl(kInMute, 0) && gInMuted && !READ_MIC() && !samples[3]);
    failRequest = -1;
    now = 112000;
    assert(!setInputControl(kInMute, 0) && !READ_MIC() && !samples[3]);
    info.mInputTime.mSampleTime = 220;
    assert(!READ_MIC() && samples[0] == 0.5f);
    assert(!setInputControl(kInStream, 0) && !READ_MIC() && !samples[0]);
    assert(!setInputControl(kInStream, 1) && !READ_MIC() && samples[0] == 0.5f);
    assert(!StopIO(NULL, kMicDevice, 3) && !READ_MIC() && samples[0] == 0.5f);
    assert(!StopIO(NULL, kMicDevice, 4) && !READ_MIC() && !samples[0]);
    assert(!gCaptureIO.users && !gPlaybackIO.users && calls[ShengAudioStartOutput] == 1);
    const unsigned before = calls[ShengAudioStartInput];
    assert(!setInputControl(kInMute, 1));
    assert(!StartIO(NULL, kMicDevice, 5) && !StopIO(NULL, kMicDevice, 5));
    assert(!setInputControl(kInMute, 0) && before == calls[ShengAudioStartInput]);
    assert(!StartIO(NULL, kMicDevice, 5) && !StopIO(NULL, kMicDevice, 5));
    assert(calls[ShengAudioStartOutput] == 1 && calls[ShengAudioStopOutput] == 1);
    assert(!StartIO(NULL, kMicDevice, 6));
    failRequest = ShengAudioStopInput;
    assert(setInputControl(kInMute, 1) && gInMuted && gStopPending[1] && gInputRequested);
    assert(!READ_MIC() && !samples[0] && !samples[3]);
    unsigned retries = calls[ShengAudioStopInput];
    assert(setInputControl(kInMute, 0) && gInMuted && calls[ShengAudioStopInput] == retries + 2);
    failRequest = -1;
    assert(!setInputControl(kInMute, 1) && !gStopPending[1] && !gInputRequested);
    assert(calls[ShengAudioStopInput] == retries + 3);
    assert(!setInputControl(kInMute, 0));
    failRequest = ShengAudioStopInput;
    assert(StopIO(NULL, kMicDevice, 6) && !gCaptureIO.users && gStopPending[1]);
    assert(!READ_MIC() && !samples[0]);
    retries = calls[ShengAudioStopInput];
    assert(StartIO(NULL, kMicDevice, 7) && !gCaptureIO.users && gStopPending[1]);
    assert(calls[ShengAudioStopInput] == retries + 2);
    failRequest = -1;
    assert(!StopIO(NULL, kMicDevice, 6) && !gStopPending[1] && !gInputRequested);
    assert(calls[ShengAudioStopInput] == retries + 3);
    assert(!StartIO(NULL, kDevice, 8));
    failRequest = ShengAudioStopOutput;
    assert(StopIO(NULL, kDevice, 8) && gStopPending[0] && !gPlaybackIO.users);
    assert(!StartIO(NULL, kMicDevice, 7) && gStopPending[0]);
    failRequest = -1;
    assert(!StopIO(NULL, kDevice, 8) && !gStopPending[0] && gCaptureIO.users==1);
    assert(!StopIO(NULL, kMicDevice, 7));
    assert(DoIOOperation(NULL, kDevice, kInStream, 3, kAudioServerPlugInIOOperationReadInput, 4, &info, samples, NULL) ==
           kAudioHardwareBadObjectError);
#undef READ_MIC
    puts("PASS HAL model, split start/stop, late map, per-device clocks, stop, mute and capture privacy");
}
#endif

int main(void) {
    AudioServerPlugInHostInterface host = {0};
    host.PropertiesChanged = changed;
    host.CopyFromStorage = copyStored;
    host.WriteToStorage = writeStored;
    AudioObjectPropertyAddress a = {SHENG_AUDIO_EFFECTS_PROPERTY, kAudioObjectPropertyScopeGlobal, 0};
    UInt32 size = 0, written = 0;
    Boolean settable = true;
    assert(HasProperty(NULL, kDevice, 0, &a));
    assert(!IsPropertySettable(NULL, kDevice, 0, &a, &settable) && !settable);
    assert(!GetPropertyDataSize(NULL, kDevice, 0, &a, 0, NULL, &size) && size == sizeof(CFPropertyListRef));
    assertBypassed(&a);
    CFPropertyListRef out = NULL;
    assert(GetPropertyData(NULL, kDevice, 0, &a, 0, NULL, sizeof out - 1, &written, &out) == kAudioHardwareBadPropertySizeError);

    // Pretend the service is already mapped: Initialize must never open a device,
    // restore any legacy stored mode (0..3), or preserve a stale shared mode.
    static uint64_t controlPage[4096 / sizeof(uint64_t)];
    gControl = (ShengAudioControl *)controlPage;
    gControl->volume_gain_q24 = 1u << 23;
    for (storedMode = 0; storedMode <= 3; ++storedMode) {
        gControl->effects_mode = 3;
        assert(!Initialize(NULL, &host));
        assert(storageReads == 0 && storageWrites == 0 && notifications == 0);
        assert(gControl->effects_mode == 0 && gControl->volume_gain_q24 == (1u << 23));
        assertBypassed(&a);
    }
    gControl->effects_mode = 2;
    assertBypassed(&a); // The compatibility getter cannot advertise external nonzero data.
    assert(!connectService() && gControl->effects_mode == 0);

    // Although advertised read-only, direct legacy zero writes are accepted as
    // no-ops. Nonzero modes cannot activate generic effects or claim Dolby success.
    const int modes[] = {0, 1, 2, 3, 4, -1, INT_MAX};
    for (unsigned i = 0; i < sizeof modes / sizeof modes[0]; ++i) {
        CFNumberRef value = CFNumberCreate(NULL, kCFNumberIntType, &modes[i]);
        assert(value);
        const OSStatus expected = modes[i] == 0 ? 0 : kAudioHardwareIllegalOperationError;
        assert(SetPropertyData(NULL, kDevice, 0, &a, 0, NULL, sizeof value, &value) == expected);
        CFRelease(value);
        assert(gControl->effects_mode == 0);
        assertBypassed(&a);
    }
    const double fractions[] = {0.5, -0.5, NAN, INFINITY};
    for (unsigned i = 0; i < sizeof fractions / sizeof fractions[0]; ++i) {
        CFNumberRef value = CFNumberCreate(NULL, kCFNumberDoubleType, &fractions[i]);
        assert(value);
        assert(setProperty(kDevice, &a, sizeof value, &value) == kAudioHardwareIllegalOperationError);
        CFRelease(value);
    }
    int64_t large = INT64_C(1) << 32;
    CFNumberRef value = CFNumberCreate(NULL, kCFNumberSInt64Type, &large);
    assert(value);
    assert(setProperty(kDevice, &a, sizeof value, &value) == kAudioHardwareIllegalOperationError);
    CFRelease(value);
    out = CFSTR("invalid");
    assert(setProperty(kDevice, &a, sizeof out, &out) == kAudioHardwareIllegalOperationError);
    out = kCFBooleanFalse;
    assert(setProperty(kDevice, &a, sizeof out, &out) == kAudioHardwareIllegalOperationError);
    out = NULL;
    assert(setProperty(kDevice, &a, sizeof out, &out) == kAudioHardwareIllegalOperationError);
    assert(setProperty(kDevice, &a, 0, NULL) == kAudioHardwareBadPropertySizeError);
    assert(setProperty(kDevice, &a, sizeof out, NULL) == kAudioHardwareBadPropertySizeError);
    assert(storageReads == 0 && storageWrites == 0 && notifications == 0);
    assert(gControl->effects_mode == 0 && gControl->volume_gain_q24 == (1u << 23));
    assertBypassed(&a);

    a.mSelector = kAudioObjectPropertyCustomPropertyInfoList;
    AudioServerPlugInCustomPropertyInfo custom = {0};
    assert(!propertyData(kDevice, &a, 0, NULL, sizeof custom, &written, &custom));
    assert(written == sizeof custom && custom.mSelector == SHENG_AUDIO_EFFECTS_PROPERTY &&
           custom.mPropertyDataType == kAudioServerPlugInCustomPropertyDataTypeCFPropertyList &&
           custom.mQualifierDataType == kAudioServerPlugInCustomPropertyDataTypeNone);

    // Normal system volume remains writable, with its quiet curve and exact mute.
    a.mSelector = kAudioLevelControlPropertyDecibelRange;
    AudioValueRange range = {0};
    assert(!propertyData(kVolume, &a, 0, NULL, sizeof range, &written, &range));
    assert(range.mMinimum == -72 && range.mMaximum == 0);
    a.mSelector = kAudioLevelControlPropertyScalarValue;
    assert(!IsPropertySettable(NULL, kVolume, 0, &a, &settable) && settable);
    float volume = NAN;
    assert(setProperty(kVolume, &a, sizeof volume, &volume) == kAudioHardwareIllegalOperationError);
    volume = 0;
    assert(!setProperty(kVolume, &a, sizeof volume, &volume) && gain() == 0);
    volume = .0625f;
    assert(!setProperty(kVolume, &a, sizeof volume, &volume));
    assert(fabsf(toDb(atomic_load(&gVolume)) + 40.0f) < .001f);
    assert(fabsf(gain() - powf(10.0f, -40.0f / 20.0f)) < 1e-7f);
    volume = 1;
    assert(!setProperty(kVolume, &a, sizeof volume, &volume) && gain() == 1);
    a.mSelector = kAudioLevelControlPropertyDecibelValue;
    assert(!IsPropertySettable(NULL, kVolume, 0, &a, &settable) && settable);
    volume = -72;
    assert(!setProperty(kVolume, &a, sizeof volume, &volume) && gain() == 0);
    assert(notifications == 4 && storageReads == 0 && storageWrites == 0);
    // Every ordinary key step and quarter step uses the same HAL getters,
    // setters and conversions; none opens an audio device or plays a sample.
    float previousDb = -72;
    const float coarseDb[] = {-72,-40,-35,-30.5f,-26.5f,-22.5f,-19,-16,-13,-10.5f,-8.5f,-6.5f,-5,-3.5f,-2,-1,0};
    for (unsigned step = 0; step <= 64; ++step) {
        const float scalar = step / 64.0f;
        const unsigned lower = step / 4;
        const float expectedDb = step == 64 ? 0 : coarseDb[lower] + (coarseDb[lower+1]-coarseDb[lower])*(step%4)/4;
        a.mSelector = kAudioLevelControlPropertyScalarValue;
        assert(!setProperty(kVolume, &a, sizeof scalar, &scalar));
        a.mSelector = kAudioLevelControlPropertyDecibelValue;
        float db = 0;
        assert(!propertyData(kVolume, &a, 0, NULL, sizeof db, &written, &db));
        assert(fabsf(db - expectedDb) < .0001f && db >= previousDb);
        if (step > 4) assert(db - previousDb <= 1.2501f);
        if (step > 48) assert(db - previousDb <= 0.3751f);
        assert(gain() >= 0.0f && gain() <= 1.0f);
        assert(step ? fabsf(gain() - powf(10, db / 20)) < 1e-6f : gain() == 0);
        a.mSelector = kAudioLevelControlPropertyConvertDecibelsToScalar;
        assert(!propertyData(kVolume, &a, 0, NULL, sizeof db, &written, &db));
        assert(fabsf(db - scalar) < .000001f);
        a.mSelector = kAudioLevelControlPropertyConvertScalarToDecibels;
        assert(!propertyData(kVolume, &a, 0, NULL, sizeof db, &written, &db));
        assert(fabsf(db - expectedDb) < .0001f);
        previousDb = expectedDb;
    }
    // Spot-check key perceptual checkpoints (25%, 50%, 70%, 100%) and over-range clamp (no clipping > 1.0).
    {
        const struct { float scalar; float db; } pts[] = {
            {0.25f, -26.5f}, {0.50f, -13.0f}, {0.70f, -6.2f}, {1.00f, 0.0f}
        };
        for (unsigned i = 0; i < sizeof pts / sizeof pts[0]; ++i) {
            float v = pts[i].scalar;
            a.mSelector = kAudioLevelControlPropertyScalarValue;
            assert(!setProperty(kVolume, &a, sizeof v, &v));
            float db = 0;
            a.mSelector = kAudioLevelControlPropertyDecibelValue;
            assert(!propertyData(kVolume, &a, 0, NULL, sizeof db, &written, &db));
            assert(fabsf(db - pts[i].db) < .0002f);
            assert(fabsf(gain() - powf(10.0f, pts[i].db / 20.0f)) < 1e-5f && gain() <= 1.0f);
            float rt = db;
            a.mSelector = kAudioLevelControlPropertyConvertDecibelsToScalar;
            assert(!propertyData(kVolume, &a, 0, NULL, sizeof rt, &written, &rt));
            assert(fabsf(rt - pts[i].scalar) < .00001f);
        }
        float over = 1.5f;
        a.mSelector = kAudioLevelControlPropertyScalarValue;
        assert(!setProperty(kVolume, &a, sizeof over, &over));
        assert(atomic_load(&gVolume) == 1.0f && gain() == 1.0f);
    }

    // Native output mute control (kMute): class, scope, element, settable boolean, shared gControl mute bit, zero gain while preserving gVolume.
    {
        AudioObjectID objs[8] = {0};
        AudioObjectPropertyAddress ca = {kAudioObjectPropertyControlList, kAudioObjectPropertyScopeOutput, kAudioObjectPropertyElementMain};
        assert(!propertyData(kDevice, &ca, 0, NULL, sizeof objs, &written, objs));
        assert(written == 2 * sizeof(AudioObjectID) && objs[0] == kVolume && objs[1] == kMute);
        ca.mScope = kAudioObjectPropertyScopeGlobal;
        assert(!propertyData(kDevice, &ca, 0, NULL, sizeof objs, &written, objs));
        assert(written == 2 * sizeof(AudioObjectID) && objs[0] == kVolume && objs[1] == kMute);
        ca.mSelector = kAudioObjectPropertyOwnedObjects;
        assert(!propertyData(kDevice, &ca, 0, NULL, sizeof objs, &written, objs));
        assert(written == 3 * sizeof(AudioObjectID));
        assert(!propertyData(kMicDevice, &ca, 0, NULL, sizeof objs, &written, objs));
        assert(written == 4 * sizeof(AudioObjectID) && objs[0] == kInStream && objs[1] == kInVolume &&
               objs[2] == kInMute && objs[3] == kInSource);

        AudioObjectPropertyAddress ma = {kAudioObjectPropertyClass, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyElementMain};
        AudioClassID cid = 0;
        assert(!propertyData(kMute, &ma, 0, NULL, sizeof cid, &written, &cid) && cid == kAudioMuteControlClassID);
        ma.mSelector = kAudioObjectPropertyBaseClass;
        assert(!propertyData(kMute, &ma, 0, NULL, sizeof cid, &written, &cid) && cid == kAudioBooleanControlClassID);
        ma.mSelector = kAudioControlPropertyScope;
        AudioObjectPropertyScope sc = 0;
        assert(!propertyData(kMute, &ma, 0, NULL, sizeof sc, &written, &sc) && sc == kAudioObjectPropertyScopeOutput);
        ma.mSelector = kAudioControlPropertyElement;
        AudioObjectPropertyElement el = 99;
        assert(!propertyData(kMute, &ma, 0, NULL, sizeof el, &written, &el) && el == kAudioObjectPropertyElementMain);
        ma.mSelector = kAudioObjectPropertyCustomPropertyInfoList;
        assert(!propertyData(kMute, &ma, 0, NULL, sizeof objs, &written, objs) && written == 0);

        ma.mSelector = kAudioBooleanControlPropertyValue;
        settable = false;
        assert(HasProperty(NULL, kMute, 0, &ma));
        assert(!IsPropertySettable(NULL, kMute, 0, &ma, &settable) && settable);
        UInt32 mv = 99;
        assert(!propertyData(kMute, &ma, 0, NULL, sizeof mv, &written, &mv) && written == sizeof mv && mv == 0);
        assert(!(gControl->state & kShengAudioOutputMuted));
        assert(gain() == 1.0f);

        const unsigned notifBefore = notifications;
        mv = 1;
        assert(!SetPropertyData(NULL, kMute, 0, &ma, 0, NULL, sizeof mv, &mv));
        assert(notifications == notifBefore + 1);
        assert((gControl->state & kShengAudioOutputMuted) != 0u);
        assert(gain() == 0.0f && atomic_load(&gVolume) == 1.0f);
        assert(!propertyData(kMute, &ma, 0, NULL, sizeof mv, &written, &mv) && mv == 1);

        // Idempotent mute write emits no duplicate notification.
        mv = 2;
        assert(!SetPropertyData(NULL, kMute, 0, &ma, 0, NULL, sizeof mv, &mv));
        assert(notifications == notifBefore + 1 && (gControl->state & kShengAudioOutputMuted));

        // Unmute restores gain cleanly without altering volume slider.
        mv = 0;
        assert(!SetPropertyData(NULL, kMute, 0, &ma, 0, NULL, sizeof mv, &mv));
        assert(notifications == notifBefore + 2);
        assert(!(gControl->state & kShengAudioOutputMuted));
        assert(gain() == 1.0f);
        assert(SetPropertyData(NULL, kMute, 0, &ma, 0, NULL, sizeof(UInt32) - 1, &mv) == kAudioHardwareBadPropertySizeError);
    }
    checkEndpoints();
#ifdef SHENG_AUDIO_MODEL
    checkIO();
#endif
    puts("PASS HAL properties, retired xseq, -72 dB volume, native mute, split device discovery and input source controls, no device opened");
}
