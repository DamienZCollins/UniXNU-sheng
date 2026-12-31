/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* No Apple binaries or device I/O. These stand-ins let a Linux host run
 * production property, ownership, timestamp and audio callbacks. */
#include <pthread.h>
#include <stdbool.h>
#include <stdatomic.h>
#include <stdint.h>
#include <string.h>
#include <sys/types.h>
#include "../../hal/ShengAudioMic.h"
#include "../../hal/ShengAudioVolume.h"

#define TARGET_OS_OSX 1
typedef uint8_t UInt8, Boolean;
typedef uint32_t UInt32, AudioClassID, AudioObjectID, AudioObjectPropertyScope;
typedef uint32_t AudioObjectPropertyElement, AudioObjectPropertySelector;
typedef uint64_t UInt64;
typedef float Float32;
typedef double Float64;
typedef int OSStatus;
typedef const void *CFPropertyListRef, *CFNumberRef;
typedef const char *CFStringRef;
typedef void *AudioServerPlugInDriverRef;
typedef struct {UInt32 mSelector, mScope, mElement;} AudioObjectPropertyAddress;
typedef struct {UInt32 mSelector, mPropertyDataType, mQualifierDataType;} AudioServerPlugInCustomPropertyInfo;
typedef struct {Float64 mMinimum, mMaximum;} AudioValueRange;
typedef struct {
    Float64 mSampleRate;
    UInt32 mFormatID, mFormatFlags, mBytesPerPacket, mFramesPerPacket, mBytesPerFrame, mChannelsPerFrame, mBitsPerChannel;
} AudioStreamBasicDescription;
typedef struct {AudioStreamBasicDescription format; AudioValueRange range;} AudioStreamRangedDescription;
typedef struct {UInt32 mChannelLabel;} AudioChannelDescription;
typedef struct {
    UInt32 mChannelLayoutTag, mNumberChannelDescriptions;
    AudioChannelDescription mChannelDescriptions[];
} AudioChannelLayout;
typedef struct {struct {Float64 mSampleTime;} mCurrentTime, mOutputTime, mInputTime;} AudioServerPlugInIOCycleInfo;
typedef struct Host *AudioServerPlugInHostRef;
typedef struct Host {
    OSStatus (*PropertiesChanged)(AudioServerPlugInHostRef, AudioObjectID, UInt32, const AudioObjectPropertyAddress *);
    OSStatus (*CopyFromStorage)(AudioServerPlugInHostRef, CFStringRef, CFPropertyListRef *);
    OSStatus (*WriteToStorage)(AudioServerPlugInHostRef, CFStringRef, CFPropertyListRef);
} AudioServerPlugInHostInterface;

/* The only CFNumber used by the HAL is the retired effects property. */
enum {kCFNumberIntType, kCFNumberSInt64Type, kCFNumberDoubleType, kCFNumberFloat64Type, kCFCompareEqualTo = 0};
#define CFSTR(s) (s)
#define CFStringCompare(a,b,c) strcmp(a,b)
#define CFEqual(a,b) (!strcmp(a,b))
#define kCFBooleanFalse ((const void *)"false")
#define CFRelease(value) ((void)(value))
static double number;
static int CFGetTypeID(CFPropertyListRef ref) {return ref == &number;}
static int CFNumberGetTypeID(void) {return 1;}
static CFNumberRef CFNumberCreate(void *allocator, int kind, const void *value) {
    (void)allocator;
    number = kind == kCFNumberIntType ? *(const int *)value :
        kind == kCFNumberSInt64Type ? (double)*(const int64_t *)value : *(const double *)value;
    return &number;
}
static int CFNumberGetValue(CFNumberRef ref, int kind, void *out) {
    if (ref != &number) return 0;
    if (kind == kCFNumberIntType) *(int *)out = (int)number;
    else *(double *)out = number;
    return 1;
}

enum {KERN_SUCCESS = 0, OS_LOG_DEFAULT = 0};
static void os_log_error(int log, const char *fmt, ...) {(void)log; (void)fmt;}
static void keepImageResident(void) {}
static void setHostClock(void) {}
static void noteThread(ShengAudioDiag *diag) {(void)diag;}
static int connectService(void);
static unsigned calls[4], inputMaps;
static int failRequest = -1, failMap;
static uint64_t now;
static int16_t micSamples[SHENG_AUDIO_RING_FRAMES];
static uint64_t mach_absolute_time(void) {return now;}
static int mapType(uint32_t type, void **ring) {
    assert(type == ShengAudioMemoryInput);
    ++inputMaps;
    if (failMap) return -1;
    *ring = micSamples;
    return 0;
}
static int call(uint32_t selector) {
    assert(selector <= ShengAudioStopInput);
    ++calls[selector];
    return failRequest == (int)selector ? -1 : 0;
}
#include "audio-hal-production.inc"
static int connectService(void) {
    if (!gControl) return -1;
    gControl->effects_mode = 0;
    syncMutedState();
    syncInputSource();
    return 0;
}
