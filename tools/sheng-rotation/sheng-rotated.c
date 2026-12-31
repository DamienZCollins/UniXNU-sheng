/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Optional per-user macOS 26C5035r agent. The display setter is private,
 * as in the sheng PR 360 probe. A missing symbol leaves the display alone. */
#include <CoreFoundation/CoreFoundation.h>
#include <CoreGraphics/CoreGraphics.h>
#include <IOKit/IOKitLib.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <limits.h>
#include <sys/file.h>
#include <sys/stat.h>
#include <unistd.h>
#include <os/log.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "RotationPolicy.h"

typedef CGError (*SetRotation)(CGDirectDisplayID, uint32_t);
typedef struct {
    io_service_t service;
    CGDirectDisplayID panel;
    SetRotation setter;
    uint32_t flags;
    int sensor;
} Agent;

static volatile sig_atomic_t stopping;
#ifdef SHENG_DESK_CHILD
static pid_t desk_parent;
#endif
static int user_lock(int tone)
{
    char name[PATH_MAX];
    size_t n = confstr(_CS_DARWIN_USER_TEMP_DIR, name, sizeof(name));
    if (n < 2u || n >= sizeof(name) || name[0] != '/') return -1;
    int k = snprintf(name + n - 1, sizeof(name) - n + 1, "/org.unixnu.sheng-%s.lock",
                     tone ? "ambient" : "rotate");
    if (k <= 0 || (size_t)k >= sizeof(name) - n + 1) return -1;
    int fd = open(name, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK, 0600);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_uid != geteuid() ||
        st.st_nlink != 1 || (st.st_mode & 0077) ||
        flock(fd, LOCK_EX | LOCK_NB)) {
        close(fd);
        return -1;
    }
    return fd;
}
static int running(void)
{
#ifdef SHENG_DESK_CHILD
    // A detached child must not keep changing the panel after its owner exits.
    if (desk_parent <= 1 || getppid() != desk_parent) return 0;
#endif
    return !stopping;
}
static void stop_agent(int sig) { (void)sig; stopping = 1; }
static uint64_t now_ms(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW) / 1000000u; }
static void wait_ms(void *ctx, unsigned ms)
{
    (void)ctx;
    const struct timespec delay = {(time_t)(ms / 1000u), (long)(ms % 1000u) * 1000000L};
    (void)nanosleep(&delay, NULL);
}

static int on_console(void)
{
    CFDictionaryRef session = CGSessionCopyCurrentDictionary();
    if (!session) return 0;
    int64_t uid = -1;
    CFTypeRef session_uid = CFDictionaryGetValue(session, kCGSessionUserIDKey);
    const int yes = getuid() != 0 && getuid() == geteuid() &&
                    session_uid && CFGetTypeID(session_uid) == CFNumberGetTypeID() &&
                    CFNumberGetValue((CFNumberRef)session_uid, kCFNumberSInt64Type, &uid) && uid == getuid() &&
                    CFDictionaryGetValue(session, kCGSessionOnConsoleKey) == kCFBooleanTrue &&
                    CFDictionaryGetValue(session, kCGSessionLoginDoneKey) == kCFBooleanTrue &&
                    CFDictionaryGetValue(session, CFSTR("CGSSessionScreenIsLocked")) != kCFBooleanTrue;
    CFRelease(session);
    return yes;
}

static CGDirectDisplayID panel_id(void)
{
    CGDirectDisplayID ids[16], panel = 0;
    uint32_t count = 0;
    if (CGGetOnlineDisplayList(16, ids, &count) != kCGErrorSuccess) return 0;
    for (uint32_t i = 0; i < count; ++i) {
        if (!CGDisplayIsBuiltin(ids[i])) continue;
        if (panel) return 0;
        panel = ids[i];
    }
    return panel;
}

static int available(CGDirectDisplayID panel)
{
    return panel && on_console() && CGDisplayIsBuiltin(panel) && CGDisplayIsOnline(panel) &&
           CGDisplayIsActive(panel) && !CGDisplayIsAsleep(panel) && !CGDisplayIsInMirrorSet(panel);
}

#ifdef SHENG_DESK_CHILD
/* Only Desk owns a checked menu item. Give a transient failure one full
 * lease to clear while the same panel and console remain available. */
enum { DeskServiceLost = 10, DeskAngleBlocked = 11 };
static int desk_failure_persisted(uint64_t *deadline, CGDirectDisplayID panel)
{
    if (!running() || !available(panel)) {
        *deadline = 0;
        return 0;
    }
    const uint64_t now = now_ms();
    if (!*deadline) *deadline = now + SHENG_ROTATION_LEASE_MS;
    return now >= *deadline;
}
#endif

static int shown_angle(CGDirectDisplayID panel)
{
    const double shown = CGDisplayRotation(panel);
    for (int d = 0; d < 360; d += 90)
        if (shown >= d - 0.1 && shown <= d + 0.1) return d;
    return SR_UNKNOWN;
}

static io_service_t match(const char *name)
{
    CFMutableDictionaryRef dict = IOServiceMatching(name);
    return dict ? IOServiceGetMatchingService(kIOMainPortDefault, dict) : IO_OBJECT_NULL;
}

static int read_number(io_service_t s, CFStringRef key, uint32_t *out)
{
    CFTypeRef v = IORegistryEntryCreateCFProperty(s, key, NULL, 0);
    if (!v) return 0;
    int64_t n = 0;
    const int valid = CFGetTypeID(v) == CFNumberGetTypeID() &&
        CFNumberGetValue((CFNumberRef)v, kCFNumberSInt64Type, &n) && n >= 0 && n <= UINT32_MAX;
    if (valid) *out = (uint32_t)n;
    CFRelease(v);
    return valid;
}

static int cover_state(void)
{
    static int everPublished;
    io_service_t cover = match("ShengKeyboardCover");
    if (!cover) return everPublished ? SR_UNKNOWN : SR_DETACHED;
    everPublished = 1; /* first physical attach creates the persistent service */
    CFTypeRef property = IORegistryEntryCreateCFProperty(cover, CFSTR("ShengCoverAttached"), NULL, 0);
    CFTypeRef input = IORegistryEntryCreateCFProperty(cover, CFSTR("ShengCoverInputEnabled"), NULL, 0);
    /* A folded keyboard remains attached. Only evaluate its input gate
     * for an awake, unlocked session in run(). */
    const int state = property == kCFBooleanTrue ? (input == kCFBooleanFalse ? SR_DETACHED : SR_ATTACHED) :
                      property == kCFBooleanFalse ? SR_DETACHED : SR_UNKNOWN;
    if (input) CFRelease(input);
    if (property) CFRelease(property);
    IOObjectRelease(cover);
    return state;
}

static int panel_info(void)
{
    const CGDirectDisplayID panel = panel_id();
    if (!available(panel)) return 1;
    io_service_t display = match("NativeLegacyDisplay");
    if (!display) return 1;
    uint32_t width, height;
    const int ok = read_number(display, CFSTR("DisplayWidth"), &width) &&
                   read_number(display, CFSTR("DisplayHeight"), &height);
    IOObjectRelease(display);
    if (!ok || width != 3048u || height != 2032u) return 1;
    printf("{\"driver\":\"NativeLegacyDisplay\",\"builtin\":true,\"width\":%u,\"height\":%u,"
           "\"vendor\":%u,\"product\":%u}\n", width, height, CGDisplayVendorNumber(panel), CGDisplayModelNumber(panel));
    return 0;
}

static int exchange(Agent *a, int shown, uint32_t *latches)
{
    if (!a->service || !sheng_rotation_valid((uint32_t)shown)) return 0;
    const int command = (int)a->flags | shown;
    CFNumberRef n = CFNumberCreate(NULL, kCFNumberIntType, &command);
    if (!n) return 0;
    const kern_return_t kr = IORegistryEntrySetCFProperty(a->service, CFSTR(SHENG_ROTATION_KEY), n);
    CFRelease(n);
    uint32_t observed, comp, sensor;
    if (kr != KERN_SUCCESS ||
        !read_number(a->service, CFSTR(SHENG_ROTATION_SHOWN_KEY), &observed) || observed != (uint32_t)shown ||
        !read_number(a->service, CFSTR(SHENG_ROTATION_TOUCH_KEY), &comp) ||
        comp != ((a->flags & SHENG_ROTATION_COMPENSATE) ? observed : 0u) ||
        !read_number(a->service, CFSTR(SHENG_ROTATION_LATCH_KEY), latches) ||
        !read_number(a->service, CFSTR(SHENG_ORIENTATION_KEY), &sensor)) return 0;
    a->sensor = sheng_rotation_valid(sensor) ? (int)sensor : SR_UNKNOWN;
    return 1;
}

static int sample(void *ctx, uint32_t *latches)
{
    Agent *a = (Agent *)ctx;
    if (!running() || !available(a->panel)) return SR_UNKNOWN;
    const int shown = shown_angle(a->panel);
    return exchange(a, shown, latches) ? shown : SR_UNKNOWN;
}

static int set_warmth(Agent *a, int value)
{
    if (!running() || !a->service || !available(a->panel)) return 0;
    CFNumberRef n = CFNumberCreate(NULL, kCFNumberIntType, &value);
    if (!n) return 0;
    const kern_return_t kr = IORegistryEntrySetCFProperty(a->service, CFSTR(SHENG_WARMTH_KEY), n);
    CFRelease(n);
    uint32_t status = 0;
    if (kr != KERN_SUCCESS || !read_number(a->service, CFSTR(SHENG_WARMTH_STATUS_KEY), &status)) return 0;
    return status == (uint32_t)value ? 1 : status == 101u ? -1 : 0;
}

static int warm_once(Agent *a, int value)
{
    uint32_t previous = 0;
    if (!a->service) return 1;
    if (!read_number(a->service, CFSTR(SHENG_WARMTH_STATUS_KEY), &previous) || previous > 100u) previous = 0;
    for (unsigned attempt = 0; attempt < 30u; ++attempt) {
        const int result = set_warmth(a, value);
        if (result > 0) {
            printf("Confirmed panel warmth %d.\n", value);
            return 0;
        }
        if (!result) break;
        if (!attempt) fprintf(stderr, "Waiting for the next internal panel frame.\n");
        wait_ms(NULL, 100u);
    }
    if (value != 0) (void)set_warmth(a, (int)previous);
    fprintf(stderr, "Panel warmth was not confirmed.\n");
    return 1;
}

static int ambient_command(io_service_t service, int command)
{
    if (!on_console() || (command && !running())) return 0;
    CFNumberRef n = CFNumberCreate(NULL, kCFNumberIntType, &command);
    if (!n) return 0;
    const kern_return_t kr = IORegistryEntrySetCFProperty(service, CFSTR(SHENG_AMBIENT_KEY), n);
    CFRelease(n);
    return kr == KERN_SUCCESS;
}

static int ambient_loop(Agent *a)
{
    int started = 0;
    uint32_t last = UINT32_MAX;
    while (running()) {
        a->panel = panel_id();
        if (!available(a->panel)) {
            // A sleeping or inactive user stops renewing. A manual override
            // cancels the lease, so resume cannot steal it back.
            wait_ms(NULL, 1000u);
            continue;
        }
        if (!a->service) a->service = match(SHENG_ROTATION_SERVICE);
        if (!a->service || !ambient_command(a->service, started ? 1 : 2)) {
            fprintf(stderr, "Ambient tone is unavailable or a manual override has taken priority.\n");
            return 1;
        }
        started = 1;
        uint32_t k, target, status;
        if (!read_number(a->service, CFSTR(SHENG_AMBIENT_KELVIN_KEY), &k) ||
            !read_number(a->service, CFSTR(SHENG_AMBIENT_TARGET_KEY), &target) ||
            !read_number(a->service, CFSTR(SHENG_WARMTH_STATUS_KEY), &status) || status > 101u) {
            (void)ambient_command(a->service, 0);
            return 1;
        }
        if (last != k || status != target) {
            if (k) printf("ambient=%uK requested=%u latched=%d\n", k, target, status > 100u ? -1 : (int)status);
            else if (last) puts("Waiting for a valid exposure and front color sample.");
            fflush(stdout);
            last = k;
        }
        wait_ms(NULL, 1000u);
    }
    if (started && on_console()) (void)ambient_command(a->service, 0);
    return 0;
}

static int request(void *ctx, uint32_t degrees)
{
    Agent *a = (Agent *)ctx;
    return a->setter && running() && sheng_rotation_valid(degrees) && available(a->panel) &&
        a->setter(a->panel, degrees) == kCGErrorSuccess;
}

static void release_lease(Agent *a)
{
    if (a->flags && a->service && a->panel && on_console()) {
        uint32_t unused;
        a->flags = 0;
        (void)exchange(a, CGDisplayIsBuiltin(a->panel) ? shown_angle(a->panel) : 0, &unused);
    }
    if (a->service) IOObjectRelease(a->service);
    a->flags = 0;
    a->service = IO_OBJECT_NULL;
}

static int run(Agent *a, int observe, int compensate, int manual)
{
    RotationPolicy policy;
    rotation_policy_init(&policy);
    const RotationIO io = {a, sample, request, wait_ms};
    int last = -2, lastCover = -2, lastShown = -2;
#ifdef SHENG_DESK_CHILD
    uint64_t serviceDeadline = 0, angleDeadline = 0;
    int blocked = 0;
#endif
    while (running()) {
        CGDirectDisplayID panel = panel_id();
        if (panel != a->panel || !available(panel)) {
            release_lease(a);
            a->panel = panel;
#ifdef SHENG_DESK_CHILD
            serviceDeadline = angleDeadline = 0;
#endif
        }
        if (!available(panel)) {
            if (manual >= 0) return 1;
            wait_ms(NULL, 1500);
            continue;
        }
        if (!a->service) a->service = match(SHENG_ROTATION_SERVICE);
        const int cover = cover_state();
        a->flags = manual >= 0 ? 0u : ((cover == SR_DETACHED ? SHENG_ROTATION_SUBSCRIBE : 0u) |
                                        (compensate ? SHENG_ROTATION_COMPENSATE : 0u));
        uint32_t count = 0;
        const int shown = sample(a, &count);
        if (shown < 0) {
            release_lease(a);
            if (manual >= 0) return 1;
#ifdef SHENG_DESK_CHILD
            angleDeadline = 0;
            if (desk_failure_persisted(&serviceDeadline, panel)) return DeskServiceLost;
#endif
            if (lastShown != SR_UNKNOWN) fprintf(stderr, "Waiting for the sheng rotation service or console session.\n");
            lastShown = SR_UNKNOWN;
            wait_ms(NULL, 1500);
            continue;
        }
        if (observe && (a->sensor != last || cover != lastCover || shown != lastShown)) {
            printf("sensor=%d display=%d cover=%d latches=%u\n", a->sensor, shown, cover, count);
            fflush(stdout);
        }
        last = a->sensor;
        lastCover = cover;
        lastShown = shown;
        int target = manual >= 0 ? manual : rotation_target(&policy, now_ms(), cover, shown, a->sensor);
#ifdef SHENG_DESK_CHILD
        serviceDeadline = 0;
        /* The policy suppresses retries of a failed angle. Watch for a
         * continued mismatch without issuing another display command.
         * Wait for the first latch before attempting a non-native angle. */
        const int wanted = cover == SR_ATTACHED ? 0 : cover == SR_DETACHED ? a->sensor : SR_UNKNOWN;
        const int waitingForFrame = target > 0 && !count;
        if (waitingForFrame || (blocked && !policy.manual && wanted >= 0 && policy.failed == wanted && shown != wanted)) {
            if (desk_failure_persisted(&angleDeadline, panel)) return DeskAngleBlocked;
            if (waitingForFrame) target = SR_UNKNOWN;
        } else angleDeadline = 0;
#endif
        if (!observe && target >= 0) {
            const int result = rotation_apply(&io, target);
            if (result != SR_OK) {
                fprintf(stderr, "Display %d to %d returned %d. Check the panel before retrying.\n", shown, target, result);
                os_log_error(OS_LOG_DEFAULT, "sheng-rotated: %d to %d returned %d", shown, target, result);
            }
            if (manual >= 0) return result == SR_OK ? 0 : 1;
            if (result == SR_UNCONFIRMED) return 1; /* avoid repeatedly changing a failed display */
#ifdef SHENG_DESK_CHILD
            blocked = result == SR_REJECTED || result == SR_RESTORED || result == SR_UNAVAILABLE;
#endif
            if (result == SR_OK) policy.shown = target;
            else policy.failed = target;
            policy.allowAfter = now_ms() + 1200u;
        }
        wait_ms(NULL, cover == SR_DETACHED ? 300u : 1000u);
    }
    return 0;
}

int main(int argc, char **argv)
{
#ifdef SHENG_DESK_CHILD
    // Only the three commands exposed by the Desk menu are part of this build.
    if (!((argc == 2 && (!strcmp(argv[1], "--auto") || !strcmp(argv[1], "--ambient"))) ||
          (argc == 3 && !strcmp(argv[1], "--set") && !strcmp(argv[2], "0")))) return 2;
    desk_parent = getppid();
    if (!running() || !on_console()) return 1;
#endif
    if (argc == 2 && !strcmp(argv[1], "--panel-info")) return panel_info();
    const int observe = argc == 2 && !strcmp(argv[1], "--observe");
    const int ambient = argc == 2 && !strcmp(argv[1], "--ambient");
    const int probe = argc == 2 && !strcmp(argv[1], "--probe");
    const int compensate = argc == 3 && !strcmp(argv[2], "--compensate");
    const int automatic = (argc == 2 || compensate) && !strcmp(argv[1], "--auto");
    int manual = SR_UNKNOWN;
    int warmth = -1;
    if (argc == 3 && !strcmp(argv[1], "--warm") && argv[2][0] && strlen(argv[2]) <= 3u &&
        strspn(argv[2], "0123456789") == strlen(argv[2])) {
        const int strength = atoi(argv[2]);
        if (strength <= 100) warmth = strength;
    }
    if (argc == 3 && !strcmp(argv[1], "--set")) {
        const char *names[] = {"0", "90", "180", "270"};
        for (int i = 0; i < 4; ++i) if (!strcmp(argv[2], names[i])) manual = 90 * i;
    }
    if (!probe && !observe && !automatic && !ambient && manual < 0 && warmth < 0) {
        fprintf(stderr, "usage: sheng-rotated --probe | --panel-info | --observe | --auto [--compensate] | --set 0|90|180|270 | --warm 0..100 | --ambient\n");
        return 2;
    }
    // The descriptor stays open for the lifetime of this command, including a reset.
    if (!probe && user_lock(ambient || warmth >= 0) < 0) {
        fprintf(stderr, "Cannot acquire the per-user display control lock. Stop any other client first.\n");
        return 3;
    }
    Agent agent = {0};
    void *handle = dlopen("/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight", RTLD_NOW | RTLD_LOCAL);
    if (handle) agent.setter = (SetRotation)dlsym(handle, "SLSSetDisplayRotation");
    agent.panel = panel_id();
    agent.service = match(SHENG_ROTATION_SERVICE);
#ifdef SHENG_DESK_CHILD
    uint32_t ready;
    if (!running() || !available(agent.panel) || !agent.service ||
        !(ambient ? read_number(agent.service, CFSTR(SHENG_WARMTH_STATUS_KEY), &ready) :
                     read_number(agent.service, CFSTR(SHENG_ROTATION_SHOWN_KEY), &ready))) {
        release_lease(&agent);
        if (handle) dlclose(handle);
        return 1;
    }
#endif
    if (warmth >= 0) {
        const int result = warm_once(&agent, warmth);
        release_lease(&agent);
        if (handle) dlclose(handle);
        return result;
    }
    if (probe) {
        uint32_t v;
        const int service = agent.service && read_number(agent.service, CFSTR(SHENG_ROTATION_SHOWN_KEY), &v);
        printf("internal=%u ready=%d shown=%d cover=%d service=%d setter=%d\n", agent.panel,
               available(agent.panel), agent.panel ? shown_angle(agent.panel) : SR_UNKNOWN,
               cover_state(), service, agent.setter != NULL);
        release_lease(&agent);
        return service && agent.panel && agent.setter ? 0 : 1;
    }
    if (!observe && !ambient && !agent.setter) {
        fprintf(stderr, "SkyLight rotation is unavailable on this build.\n");
        release_lease(&agent);
        return 1;
    }
    signal(SIGTERM, stop_agent);
    signal(SIGINT, stop_agent);
    const int result = ambient ? ambient_loop(&agent) : run(&agent, observe, compensate, manual);
    release_lease(&agent);
    if (handle) dlclose(handle);
    return result;
}
