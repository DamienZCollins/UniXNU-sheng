// SPDX-License-Identifier: BSD-2-Clause-Patent
// Optional foreground-only helper for a sheng without a keyboard cover.
#import <Cocoa/Cocoa.h>
#import <Carbon/Carbon.h>
#import <IOKit/pwr_mgt/IOPMLib.h>
#include <math.h>
#include <sys/sysctl.h>
#include "status.h"

static BOOL readStatus(const char *key, char *buf, size_t capacity) {
    size_t len = capacity - 1;
    if (sysctlbyname(key, buf, &len, NULL, 0) != 0 || len >= capacity) return NO;
    buf[len] = 0;
    return YES;
}

static BOOL showSystemKeyboard(void) {
    // Only select Apple's own enabled keyboard palette. Avoid switching IMEs,
    // posting synthetic key events or requesting Input Monitoring privileges.
    NSDictionary *filter = @{
        (__bridge NSString *)kTISPropertyInputSourceID: @"com.apple.KeyboardViewer",
        (__bridge NSString *)kTISPropertyInputSourceCategory: (__bridge NSString *)kTISCategoryPaletteInputSource
    };
    CFArrayRef sources = TISCreateInputSourceList((__bridge CFDictionaryRef)filter, false);
    if (!sources) return NO;
    BOOL selected = NO;
    for (CFIndex i = 0; i < CFArrayGetCount(sources) && !selected; ++i) {
        TISInputSourceRef src = (TISInputSourceRef)CFArrayGetValueAtIndex(sources, i);
        if (TISGetInputSourceProperty(src, kTISPropertyInputSourceIsSelectCapable) == kCFBooleanTrue) {
            selected = TISSelectInputSource(src) == noErr;
        }
    }
    CFRelease(sources);
    return selected;
}

static NSTextField *label(NSView *view, NSRect frame, NSString *text, CGFloat size, BOOL strong) {
    NSTextField *field = [NSTextField wrappingLabelWithString:text];
    field.frame = frame;
    field.font = [NSFont systemFontOfSize:size weight:strong ? NSFontWeightSemibold : NSFontWeightRegular];
    field.textColor = strong ? NSColor.labelColor : NSColor.secondaryLabelColor;
    field.selectable = NO;
    [view addSubview:field];
    return field;
}
static NSButton *button(NSView *view, NSRect frame, NSString *title, id target, SEL action) {
    NSButton *b = [NSButton buttonWithTitle:title target:target action:action];
    b.bezelStyle = NSBezelStyleRegularSquare;
    b.controlSize = NSControlSizeLarge;
    b.font = [NSFont systemFontOfSize:16 weight:NSFontWeightMedium];
    b.frame = frame;
    [view addSubview:b];
    return b;
}

@interface Desk : NSObject <NSApplicationDelegate> {
    IOPMAssertionID awake[2];
}
@property (strong) NSWindow *window;
@property (strong) NSTextField *radio;
@property (strong) NSTextField *storage;
@property (strong) NSTextField *hint;
@property (strong) NSButton *hold;
@property (strong) NSTimer *timer;
@property NSTimeInterval until;
@end

@implementation Desk
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    self.window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 504, 424)
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable
        backing:NSBackingStoreBuffered defer:NO];
    self.window.title = @"Sheng Desk";
    self.window.releasedWhenClosed = NO;
    NSView *content = self.window.contentView;
    label(content, NSMakeRect(24,366,456,35), @"小米平板 6S Pro", 25, YES);
    label(content, NSMakeRect(24,332,456,27),
          [@"macOS   " stringByAppendingString:NSProcessInfo.processInfo.operatingSystemVersionString], 13, NO);
    button(content, NSMakeRect(22,270,225,50), @"屏幕键盘", self, @selector(keyboard:));
    button(content, NSMakeRect(257,270,225,50), @"键盘设置", self, @selector(keyboardSettings:));
    self.hold = button(content, NSMakeRect(22,210,225,50), @"保持唤醒 20 分钟", self, @selector(toggle:));
    button(content, NSMakeRect(257,210,225,50), @"Wi-Fi 设置", self, @selector(wifi:));
    label(content, NSMakeRect(24,159,246,28), @"本机状态", 18, YES);
    button(content, NSMakeRect(355,148,126,42), @"刷新", self, @selector(refresh:));
    self.radio = label(content, NSMakeRect(24,116,456,26), @"", 15, YES);
    self.storage = label(content, NSMakeRect(24,85,456,26), @"", 15, YES);
    self.hint = label(content, NSMakeRect(24,12,456,65),
        @"需要打字时，可在键盘设置中打开 Accessibility Keyboard。临时唤醒会随本工具退出而结束。", 14, NO);
    [self refresh:nil];
    [self.window center];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}
- (void)refresh:(id)sender {
    char line[32768];
    int bss, err, scans, lock, enabled;
    if (readStatus("kern.unixnu_wifi_diag", line, sizeof line) &&
        desk_field(line, "bss", &bss) && bss >= 0 && desk_field(line, "err", &err) &&
        desk_field(line, "scans", &scans) && scans >= 0) {
        self.radio.stringValue = [NSString stringWithFormat:@"Wi-Fi    缓存 %d 个热点　扫描 %d 次　错误码 %d", bss, scans, err];
    } else self.radio.stringValue = @"Wi-Fi    未取得驱动状态";
    if (readStatus("kern.unixnu_aks_diag", line, sizeof line) &&
        desk_field(line, "lock_state", &lock) && desk_field(line, "enabled", &enabled)) {
        self.storage.stringValue = enabled ? [NSString stringWithFormat:@"本地密钥服务    已启用　锁状态码 %d", lock]
                                          : @"本地密钥服务    未启用";
    } else self.storage.stringValue = @"本地密钥服务    未取得状态";
}
- (void)settings:(NSString *)identifier {
    NSURL *url = [NSURL URLWithString:[@"x-apple.systempreferences:" stringByAppendingString:identifier]];
    if (!url || ![NSWorkspace.sharedWorkspace openURL:url])
        [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:@"/System/Applications/System Settings.app"]];
}
- (void)keyboardSettings:(id)sender {
    self.hint.stringValue = @"在 Accessibility → Keyboard 中打开 Accessibility Keyboard。也可以在输入法菜单点 Show Keyboard Viewer。";
    [self settings:@"com.apple.Accessibility-Settings.extension?Keyboard"];
}
- (void)keyboard:(id)sender {
    if (!showSystemKeyboard()) [self keyboardSettings:sender];
    else self.hint.stringValue = @"已请求系统显示键盘。如果没有弹出，请点“键盘设置”打开 Accessibility Keyboard。";
}
- (void)wifi:(id)sender {
    [self settings:@"com.apple.wifi-settings-extension"];
}
- (void)stopHolding {
    [self.timer invalidate];
    self.timer = nil;
    for (unsigned i = 0; i < 2; ++i) {
        if (awake[i]) IOPMAssertionRelease(awake[i]);
        awake[i] = 0;
    }
    self.until = 0;
    self.hold.title = @"保持唤醒 20 分钟";
}
- (void)tick:(NSTimer *)sender {
    int left = (int)ceil(self.until - NSProcessInfo.processInfo.systemUptime);
    if (left <= 0) {
        [self stopHolding];
        self.hint.stringValue = @"已结束临时唤醒，继续使用系统原来的休眠设置。";
    } else self.hold.title = [NSString stringWithFormat:@"结束唤醒   %02d:%02d", left / 60, left % 60];
}
- (void)toggle:(id)sender {
    if (self.until) {
        [self stopHolding];
        self.hint.stringValue = @"已结束临时唤醒。";
        return;
    }
    CFStringRef types[2] = {kIOPMAssertionTypePreventUserIdleSystemSleep,
                            kIOPMAssertionTypePreventUserIdleDisplaySleep};
    for (unsigned i = 0; i < 2; ++i) {
        if (IOPMAssertionCreateWithDescription(types[i], CFSTR("Sheng Desk"), NULL, NULL, NULL,
                1200, kIOPMAssertionTimeoutActionRelease, &awake[i]) != kIOReturnSuccess) {
            [self stopHolding];
            self.hint.stringValue = @"系统未允许完整的唤醒请求，已撤回。";
            return;
        }
    }
    self.until = NSProcessInfo.processInfo.systemUptime + 1200;
    self.hint.stringValue = @"暂时阻止空闲休眠，方便调试。合盖或手动休眠仍可能断开远程连接。";
    self.timer = [NSTimer scheduledTimerWithTimeInterval:1 target:self selector:@selector(tick:) userInfo:nil repeats:YES];
    [self tick:self.timer];
}
- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender { return YES; }
- (void)applicationWillTerminate:(NSNotification *)notification { [self stopHolding]; }
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc == 2 && !strcmp(argv[1], "--self-test")) return desk_status_check();
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        __attribute__((objc_precise_lifetime)) Desk *delegate = [Desk new];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
