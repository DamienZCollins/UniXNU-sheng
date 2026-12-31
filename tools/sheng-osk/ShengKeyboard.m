// SPDX-License-Identifier: BSD-2-Clause-Patent
#import "ShengKeyboard.h"
#import <ApplicationServices/ApplicationServices.h>
#import <Carbon/Carbon.h>
#import <IOKit/IOKitLib.h>
#include <unistd.h>
#include "policy.h"

BOOL ShengDesktopIsActive(void) {
    NSDictionary *s = CFBridgingRelease(CGSessionCopyCurrentDictionary());
    id uid = s[(__bridge NSString *)kCGSessionUserIDKey];
    if (![uid isKindOfClass:NSNumber.class] || getuid() != geteuid()) return NO;
    // The optional lock flag is only a veto. Never use it to grant access.
    return osk_desktop(s[(__bridge NSString *)kCGSessionOnConsoleKey] == (__bridge id)kCFBooleanTrue,
                       s[(__bridge NSString *)kCGSessionLoginDoneKey] == (__bridge id)kCFBooleanTrue,
                       [s[@"CGSSessionScreenIsLocked"] boolValue], getuid(),
                       [uid unsignedIntValue]);
}

static id registryProperty(io_service_t service, CFStringRef name) {
    return CFBridgingRelease(IORegistryEntryCreateCFProperty(service, name, kCFAllocatorDefault, 0));
}

static enum OskProperty flag(io_service_t service, CFStringRef name) {
    id value = registryProperty(service, name);
    if (value == (__bridge id)kCFBooleanTrue) return OskTrue;
    if (value == (__bridge id)kCFBooleanFalse) return OskFalse;
    return OskUnknown;
}

static BOOL coverInUse(void) {
    CFMutableDictionaryRef match = IOServiceMatching("ShengKeyboardCover");
    if (!match) return NO;
    io_service_t cover = IOServiceGetMatchingService(kIOMainPortDefault, match);
    if (!cover) return NO;
    enum OskProperty attached = flag(cover, CFSTR("ShengCoverAttached"));
    enum OskProperty enabled = flag(cover, CFSTR("ShengCoverInputEnabled"));
    IOObjectRelease(cover);
    return osk_cover(attached, enabled);
}

static BOOL externalKeyboard(void) {
    // Match registry metadata. No device is opened and no HID reports are read.
    CFMutableDictionaryRef match = IOServiceMatching("IOHIDDevice");
    if (!match) return NO;
    NSDictionary *usage = @{@"PrimaryUsagePage": @1, @"PrimaryUsage": @6};
    CFDictionarySetValue(match, CFSTR("IOPropertyMatch"), (__bridge CFDictionaryRef)usage);
    io_iterator_t devices = IO_OBJECT_NULL;
    if (IOServiceGetMatchingServices(kIOMainPortDefault, match, &devices) != KERN_SUCCESS) return NO;
    BOOL physical = NO;
    io_service_t service;
    while (!physical && (service = IOIteratorNext(devices))) {
        id bus = registryProperty(service, CFSTR("Transport"));
        if ([bus isKindOfClass:NSString.class])
            physical = osk_external([bus UTF8String], flag(service, CFSTR("Built-In")) == OskTrue);
        IOObjectRelease(service);
    }
    IOObjectRelease(devices);
    return physical;
}

static BOOL showPalette(void) {
    for (NSString *name in @[@"com.apple.inputmethod.AssistiveControl", @"com.apple.KeyboardViewer"]) {
        NSDictionary *filter = @{
            (__bridge NSString *)kTISPropertyInputSourceID: name,
            (__bridge NSString *)kTISPropertyInputSourceCategory: (__bridge NSString *)kTISCategoryPaletteInputSource
        };
        NSArray *sources = CFBridgingRelease(TISCreateInputSourceList((__bridge CFDictionaryRef)filter, false));
        for (id object in sources) {
            TISInputSourceRef src = (__bridge TISInputSourceRef)object;
            if (TISGetInputSourceProperty(src, kTISPropertyInputSourceIsSelected) == kCFBooleanTrue)
                return YES;
            if (TISGetInputSourceProperty(src, kTISPropertyInputSourceIsSelectCapable) == kCFBooleanTrue &&
                TISSelectInputSource(src) == noErr) return YES;
        }
    }
    return NO;
}

static id attribute(AXUIElementRef element, CFStringRef key) {
    CFTypeRef value = NULL;
    if (AXUIElementCopyAttributeValue(element, key, &value) != kAXErrorSuccess) return nil;
    return CFBridgingRelease(value);
}

static AXUIElementRef axElement(id object) {
    if (!object || CFGetTypeID((__bridge CFTypeRef)object) != AXUIElementGetTypeID()) return NULL;
    return (__bridge AXUIElementRef)object;
}

static BOOL belongsTo(AXUIElementRef element, pid_t pid) {
    pid_t owner = 0;
    return element && pid > 0 && AXUIElementGetPid(element, &owner) == kAXErrorSuccess && owner == pid;
}

static BOOL editable(AXUIElementRef field) {
    if (!field) return NO;
    AXUIElementSetMessagingTimeout(field, 0.10f);
    id role = attribute(field, kAXRoleAttribute);
    CFTypeRef sub = NULL;
    AXError result = AXUIElementCopyAttributeValue(field, kAXSubroleAttribute, &sub);
    if (result != kAXErrorSuccess && result != kAXErrorNoValue && result != kAXErrorAttributeUnsupported) return NO;
    id subrole = CFBridgingRelease(sub);
    if (![role isKindOfClass:NSString.class] || (subrole && ![subrole isKindOfClass:NSString.class]) ||
        !osk_text([role UTF8String], [subrole UTF8String])) return NO;
    Boolean writable = false;
    // Query only whether edits are possible. Never fetch or set the field value.
    return attribute(field, kAXEnabledAttribute) == (__bridge id)kCFBooleanTrue &&
        AXUIElementIsAttributeSettable(field, kAXValueAttribute, &writable) == kAXErrorSuccess && writable;
}

// Some versions expose Show Keyboard Viewer only in Apple's Input menu.
// Keep all menu traversal and menu titles confined to this one system agent.
static NSArray *menuChildren(AXUIElementRef element) {
    if (!element) return nil;
    AXUIElementSetMessagingTimeout(element, 0.10f);
    id items = attribute(element, kAXChildrenAttribute);
    return [items isKindOfClass:NSArray.class] && [items count] <= 64 ? items : nil;
}

static BOOL showFromInputMenu(pid_t target) {
    if (target <= 0 || !AXIsProcessTrusted() || NSWorkspace.sharedWorkspace.switchControlEnabled) return NO;
    NSArray *agents = [NSRunningApplication runningApplicationsWithBundleIdentifier:@"com.apple.TextInputMenuAgent"];
    NSRunningApplication *agent = agents.firstObject;
    if (agents.count != 1 ||
        ![agent.bundleURL.path isEqualToString:@"/System/Library/CoreServices/TextInputMenuAgent.app"]) return NO;
    pid_t pid = agent.processIdentifier;
    AXUIElementRef app = AXUIElementCreateApplication(pid);
    if (!app) return NO;
    AXUIElementSetMessagingTimeout(app, 0.10f);
    id bar = attribute(app, kAXExtrasMenuBarAttribute);
    CFRelease(app);
    if (!belongsTo(axElement(bar), pid)) return NO;
    __attribute__((objc_precise_lifetime)) NSArray *icons = menuChildren(axElement(bar));
    if (icons.count != 1) return NO;
    AXUIElementRef icon = axElement(icons.firstObject);
    if (!belongsTo(icon, pid)) return NO;
    AXUIElementSetMessagingTimeout(icon, 0.10f);
    if (![attribute(icon, kAXRoleAttribute) isEqual:(__bridge id)kAXMenuBarItemRole]) return NO;
    // Do not interact with a menu the user already has open.
    if ([attribute(icon, kAXSelectedAttribute) isEqual:@YES] || !ShengDesktopIsActive() ||
        IsSecureEventInputEnabled() || NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier != target)
        return NO;
    AXError opened = AXUIElementPerformAction(icon, kAXPressAction);
    if (opened != kAXErrorSuccess && opened != kAXErrorCannotComplete) return NO;
    __attribute__((objc_precise_lifetime)) NSArray *menus = menuChildren(icon);
    AXUIElementRef menu = menus.count == 1 ? axElement(menus.firstObject) : NULL;
    if (!belongsTo(menu, pid)) {
        AXUIElementPerformAction(icon, kAXCancelAction);
        return NO;
    }
    __attribute__((objc_precise_lifetime)) id command = nil;
    BOOL visible = NO;
    for (id child in menuChildren(menu)) {
        AXUIElementRef item = axElement(child);
        if (!belongsTo(item, pid)) continue;
        AXUIElementSetMessagingTimeout(item, 0.10f);
        if (![attribute(item, kAXRoleAttribute) isEqual:(__bridge id)kAXMenuItemRole]) continue;
        id title = attribute(item, kAXTitleAttribute);
        if (![title isKindOfClass:NSString.class]) continue;
        BOOL hide = [@[@"Hide Keyboard Viewer", @"隐藏虚拟键盘", @"隱藏模擬鍵盤"] containsObject:title];
        if (!hide && ![@[@"Show Keyboard Viewer", @"显示虚拟键盘", @"顯示模擬鍵盤"] containsObject:title]) continue;
        if (command) { command = nil; visible = NO; break; }
        command = child;
        visible = hide;
    }
    if (command && !visible && AXIsProcessTrusted() && ShengDesktopIsActive() && !IsSecureEventInputEnabled() &&
        NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier == target &&
        AXUIElementPerformAction(axElement(command), kAXPressAction) == kAXErrorSuccess) return YES;
    // No guessed indices, key presses or selection of a different input source.
    AXUIElementPerformAction(menu, kAXCancelAction);
    return visible;
}

@interface ShengKeyboard () {
    AXObserverRef observer;
    AXUIElementRef application;
    pid_t observedPID;
    BOOL desktopActive, physical;
}
@property(nonatomic, readwrite) BOOL enabled;
@property(nonatomic, copy, readwrite) NSString *status;
@property(nonatomic, strong) id lastField;
@end

@implementation ShengKeyboard
- (instancetype)init {
    if ((self = [super init])) {
        desktopActive = YES;
        self.status = @"自动弹出已关闭";
    }
    return self;
}

- (void)detach {
    if (observer) {
        CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), kCFRunLoopDefaultMode);
        CFRelease(observer);
        observer = NULL;
    }
    if (application) {
        CFRelease(application);
        application = NULL;
    }
    self.lastField = nil;
    physical = NO;
    observedPID = 0;
}

- (void)disable {
    self.enabled = NO;
    [NSWorkspace.sharedWorkspace.notificationCenter removeObserver:self];
    [self detach];
    self.status = @"自动弹出已关闭";
}

- (pid_t)frontClient {
    NSRunningApplication *app = NSWorkspace.sharedWorkspace.frontmostApplication;
    if (!self.enabled || !desktopActive || !ShengDesktopIsActive() ||
        NSWorkspace.sharedWorkspace.switchControlEnabled) return 0;
    return osk_client(self.enabled, AXIsProcessTrusted(), desktopActive,
                      app.activationPolicy == NSApplicationActivationPolicyRegular,
                      app.processIdentifier, getpid(), app.bundleIdentifier.UTF8String)
        ? app.processIdentifier : 0;
}

- (void)focusChanged:(AXObserverRef)sender {
    if (sender != observer || !application || observedPID != self.frontClient || IsSecureEventInputEnabled()) {
        self.lastField = nil;
        return;
    }
    BOOL cover = coverInUse(), external = !cover && externalKeyboard();
    physical = cover || external;
    if (physical) {
        self.lastField = nil;
        self.status = @"检测到实体键盘，可手动显示";
        return;
    }
    self.status = @"等待可编辑的输入框";
    id focus = attribute(application, kAXFocusedUIElementAttribute);
    AXUIElementRef field = axElement(focus);
    BOOL writable = belongsTo(field, observedPID) && editable(field);
    if (!writable) {
        self.lastField = nil;
        return;
    }
    BOOL same = self.lastField && CFEqual((__bridge CFTypeRef)self.lastField, field);
    if (!osk_raise(observedPID, self.frontClient, IsSecureEventInputEnabled(), writable, same, cover, external)) return;
    self.lastField = focus;
    self.status = (showPalette() || showFromInputMenu(observedPID))
        ? @"已请求显示系统键盘" : @"请在菜单栏启用输入法菜单，或手动显示";
}

static void focusCallback(AXObserverRef observer, AXUIElementRef element, CFStringRef name, void *context) {
    [(__bridge ShengKeyboard *)context focusChanged:observer];
}

- (void)activated:(NSNotification *)note {
    [self detach];
    pid_t pid = self.frontClient;
    self.status = NSWorkspace.sharedWorkspace.switchControlEnabled ? @"切换控制已启用，自动弹出暂停" : @"等待可编辑的输入框";
    if (!pid) return;
    application = AXUIElementCreateApplication(pid);
    if (!application) return;
    AXUIElementSetMessagingTimeout(application, 0.10f);
    if (AXObserverCreate(pid, focusCallback, &observer) != kAXErrorSuccess ||
        AXObserverAddNotification(observer, application, kAXFocusedUIElementChangedNotification,
                                  (__bridge void *)self) != kAXErrorSuccess) {
        [self detach];
        observedPID = pid; // Wait for a new activation instead of polling a non-AX client.
        self.status = @"此应用暂不支持焦点通知，可手动显示";
        return;
    }
    observedPID = pid;
    CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), kCFRunLoopDefaultMode);
    [self focusChanged:observer];
}

- (BOOL)enableWithPermission {
    if (self.enabled) return YES;
    if (!desktopActive || !ShengDesktopIsActive()) return NO;
    NSDictionary *options = @{(__bridge NSString *)kAXTrustedCheckOptionPrompt: @YES};
    if (!AXIsProcessTrustedWithOptions((__bridge CFDictionaryRef)options)) {
        self.status = @"尚未授权，请允许无障碍访问后再次开启";
        return NO;
    }
    self.enabled = YES;
    [NSWorkspace.sharedWorkspace.notificationCenter addObserver:self selector:@selector(activated:)
        name:NSWorkspaceDidActivateApplicationNotification object:nil];
    [self activated:nil];
    return YES;
}

- (void)updateDesktop:(BOOL)active {
    desktopActive = active;
    if (!self.enabled) return;
    if (!AXIsProcessTrusted()) {
        [self disable];
        self.status = @"无障碍权限已撤销，自动弹出已关闭";
    } else if (!active || !ShengDesktopIsActive()) {
        [self detach];
        self.status = @"非活动桌面，已暂停";
    } else if (observedPID != self.frontClient) {
        [self activated:nil];
    } else if (observer && physical != (coverInUse() || externalKeyboard())) {
        // Folding or unplugging a keyboard can leave the same field focused.
        // Recheck it on this transition, never poll text controls on a timer.
        self.lastField = nil;
        [self focusChanged:observer];
    }
}

- (BOOL)showManually {
    if (!desktopActive || !ShengDesktopIsActive()) return NO;
    if (showPalette()) return YES;
    return self.enabled && AXIsProcessTrusted() &&
        showFromInputMenu(NSWorkspace.sharedWorkspace.frontmostApplication.processIdentifier);
}
@end
