// SPDX-License-Identifier: BSD-2-Clause-Patent
// Single user-session menu. Mode writes stay in the separate Power app.
#import <Cocoa/Cocoa.h>
#import <IOKit/pwr_mgt/IOPMLib.h>
#import "../sheng-osk/ShengKeyboard.h"
#import "ShengDisplay.h"
#import "../sheng-power/readings.h"
#include <math.h>
#include <sys/sysctl.h>
#include "status.h"
#include "history.h"

static BOOL readStatus(const char *key, char *buf, size_t capacity) {
    size_t len = capacity - 1;
    if (sysctlbyname(key, buf, &len, NULL, 0) != 0 || len >= capacity) return NO;
    buf[len] = 0;
    return YES;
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

@interface Desk : NSObject <NSApplicationDelegate, NSMenuDelegate> {
    IOPMAssertionID awake[2];
    ChargeClock chargeClock;
    BOOL switchedOut, screenOff, sleeping;
}
@property (strong) NSWindow *window;
@property (strong) NSTextField *radio;
@property (strong) NSTextField *storage;
@property (strong) NSTextField *hint;
@property (strong) NSButton *hold;
@property (strong) NSTimer *timer;
@property NSTimeInterval until;
@property (strong) NSStatusItem *statusItem;
@property (strong) NSMenuItem *temperatures, *powerMode, *autoItem, *awakeItem, *keyboardInfo;
@property (strong) NSMenuItem *penInfo;
@property (strong) NSButton *autoButton;
@property (strong) NSTextField *power, *keyboardState, *version, *association;
@property (strong) ShengKeyboard *keyboard;
@property (strong) ShengDisplay *display;
@property (strong) NSTimer *poll;
@end

@implementation Desk
- (NSMenuItem *)item:(NSString *)title action:(SEL)action {
    NSMenuItem *item = [self.statusItem.menu addItemWithTitle:title action:action keyEquivalent:@""];
    item.target = self;
    item.enabled = action != NULL;
    return item;
}
- (void)installMenu {
    self.statusItem = [NSStatusBar.systemStatusBar statusItemWithLength:NSVariableStatusItemLength];
    NSMenu *menu = [[NSMenu alloc] initWithTitle:@"Sheng Desk"];
    menu.autoenablesItems = NO;
    menu.delegate = self;
    self.statusItem.menu = menu;
    self.temperatures = [self item:@"电池与接口温度" action:NULL];
    self.powerMode = [self item:@"电源状态" action:NULL];
    [self item:@"电源与温度…" action:@selector(showPower:)];
    [menu addItem:NSMenuItem.separatorItem];
    [self item:@"显示屏幕键盘" action:@selector(keyboard:)];
    self.autoItem = [self item:@"自动弹出屏幕键盘" action:@selector(toggleAuto:)];
    self.keyboardInfo = [self item:@"" action:NULL];
    self.penInfo = [self item:@"触控笔    暂无状态" action:NULL];
    [self item:@"触控笔配对设置…" action:@selector(penBluetooth:)];
    [self item:@"无障碍键盘设置…" action:@selector(keyboardSettings:)];
    [self item:@"登录窗口键盘…" action:@selector(loginKeyboard:)];
    [menu addItem:NSMenuItem.separatorItem];
    __weak Desk *owner = self;
    self.display = [[ShengDisplay alloc] initWithMenu:menu notice:^(NSString *message) {
        Desk *desk = owner;
        desk.hint.stringValue = message;
        [desk showDesk:nil];
    }];
    [menu addItem:NSMenuItem.separatorItem];
    self.awakeItem = [self item:self.hold.title action:@selector(toggle:)];
    [self item:@"本机诊断…" action:@selector(showDesk:)];
    [menu addItem:NSMenuItem.separatorItem];
    [self item:@"退出 Sheng Desk" action:@selector(quit:)];
}
- (void)menuNeedsUpdate:(NSMenu *)menu {
    [self updatePower:nil];
    [self refreshPen];
    if (self.until) [self tick:nil];
}
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    self.keyboard = [ShengKeyboard new];
    self.window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, 540, 552)
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable
        backing:NSBackingStoreBuffered defer:NO];
    self.window.title = @"Sheng Desk";
    self.window.releasedWhenClosed = NO;
    NSView *content = self.window.contentView;
    label(content, NSMakeRect(24,499,320,35), @"小米平板 6S Pro", 25, YES);
    button(content, NSMakeRect(366,490,152,44), @"电源与温度…", self, @selector(showPower:));
    self.version = label(content, NSMakeRect(24,471,490,24), @"", 13, NO);
    self.power = label(content, NSMakeRect(24,433,490,30), @"", 16, YES);
    button(content, NSMakeRect(22,375,242,50), @"显示屏幕键盘", self, @selector(keyboard:));
    self.autoButton = button(content, NSMakeRect(276,375,242,50), @"开启自动弹出…", self, @selector(toggleAuto:));
    button(content, NSMakeRect(22,319,242,50), @"无障碍键盘设置", self, @selector(keyboardSettings:));
    button(content, NSMakeRect(276,319,242,50), @"登录窗口键盘…", self, @selector(loginKeyboard:));
    self.keyboardState = label(content, NSMakeRect(24,284,490,25), @"", 14, NO);
    self.hold = button(content, NSMakeRect(22,225,242,50), @"保持唤醒 20 分钟", self, @selector(toggle:));
    button(content, NSMakeRect(276,225,242,50), @"Wi-Fi 设置", self, @selector(wifi:));
    label(content, NSMakeRect(24,176,240,29), @"本机诊断", 18, YES);
    button(content, NSMakeRect(392,169,126,42), @"刷新", self, @selector(refresh:));
    self.radio = label(content, NSMakeRect(24,133,490,26), @"", 15, YES);
    self.association = label(content, NSMakeRect(24,108,490,24), @"", 13, NO);
    self.storage = label(content, NSMakeRect(24,79,490,26), @"", 15, YES);
    self.hint = label(content, NSMakeRect(24,9,353,65),
        @"菜单栏可设置旋转和环境色温。退出会停止自动显示、键盘和临时唤醒。", 14, NO);
    button(content, NSMakeRect(392,28,126,44), @"退出", self, @selector(quit:));
    [self installMenu];
    for (NSString *name in @[NSWorkspaceWillSleepNotification, NSWorkspaceDidWakeNotification,
                             NSWorkspaceScreensDidSleepNotification, NSWorkspaceScreensDidWakeNotification,
                             NSWorkspaceSessionDidResignActiveNotification, NSWorkspaceSessionDidBecomeActiveNotification]) {
        [NSWorkspace.sharedWorkspace.notificationCenter addObserver:self
            selector:@selector(sessionChanged:) name:name object:nil];
    }
    self.poll = [NSTimer scheduledTimerWithTimeInterval:4 target:self selector:@selector(updatePower:)
        userInfo:nil repeats:YES];
    self.poll.tolerance = 0.5;
    [self.window center];
    [self showDesk:nil];
}
- (void)showDesk:(id)sender {
    [self refresh:nil];
    if (self.window.miniaturized) [self.window deminiaturize:nil];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}
- (void)showPower:(id)sender {
    NSURL *app = [NSBundle.mainBundle.bundleURL URLByAppendingPathComponent:@"Contents/Helpers/Sheng Power.app"];
    NSWorkspaceOpenConfiguration *config = [NSWorkspaceOpenConfiguration configuration];
    [NSWorkspace.sharedWorkspace openApplicationAtURL:app configuration:config
        completionHandler:^(NSRunningApplication *launched, NSError *error) {
            if (launched && !error) return;
            dispatch_async(dispatch_get_main_queue(), ^{
                self.hint.stringValue = @"内置 Sheng Power 无法打开。请检查应用完整性或使用独立版。";
                [self showDesk:nil];
            });
        }];
}
- (void)sessionChanged:(NSNotification *)note {
    if ([note.name isEqualToString:NSWorkspaceWillSleepNotification]) sleeping = YES;
    if ([note.name isEqualToString:NSWorkspaceDidWakeNotification]) sleeping = NO;
    if ([note.name isEqualToString:NSWorkspaceScreensDidSleepNotification]) screenOff = YES;
    if ([note.name isEqualToString:NSWorkspaceScreensDidWakeNotification]) screenOff = NO;
    if ([note.name isEqualToString:NSWorkspaceSessionDidResignActiveNotification]) switchedOut = YES;
    if ([note.name isEqualToString:NSWorkspaceSessionDidBecomeActiveNotification]) switchedOut = NO;
    chargeClock = (ChargeClock){0};
    [self updatePower:nil];
}
- (void)updatePower:(NSTimer *)timer {
    BOOL active = !sleeping && !screenOff && !switchedOut && ShengDesktopIsActive();
    [self.keyboard updateDesktop:active];
    self.autoItem.state = self.keyboard.enabled ? NSControlStateValueOn : NSControlStateValueOff;
    self.autoButton.title = self.keyboard.enabled ? @"关闭自动弹出" : @"开启自动弹出…";
    self.keyboardInfo.title = self.keyboardState.stringValue = self.keyboard.status;
    if (!active) {
        chargeClock = (ChargeClock){0};
        if (self.until) {
            [self stopHolding];
            self.hint.stringValue = @"桌面暂停时已结束临时唤醒。";
        }
        self.statusItem.button.title = @"Sheng Desk";
        self.statusItem.button.toolTip = nil;
        self.power.stringValue = self.temperatures.title = self.powerMode.title = @"已暂停采样";
        return;
    }
    PowerSample s = sample();
    power_freshness(&s, &chargeClock, NSProcessInfo.processInfo.systemUptime);
    NSString *pack = packTemperature(s);
    NSString *mode = modeStatus(s);
    NSString *source = powerSource(s);
    self.temperatures.title = [NSString stringWithFormat:@"电池 %@    USB-C %@", pack, usbTemperature(s)];
    self.powerMode.title = [NSString stringWithFormat:@"%@    %@", mode, source];
    self.power.stringValue = [NSString stringWithFormat:@"电池 %@    ·    %@    ·    %@", pack, mode, source];
    self.power.textColor = s.hot ? NSColor.systemRedColor : NSColor.labelColor;
    self.statusItem.button.toolTip = [NSString stringWithFormat:@"%@\n%@", self.temperatures.title, self.powerMode.title];
    self.statusItem.button.title = [NSString stringWithFormat:@"%@%@  %@  %@", s.hot ? @"⚠︎ " : @"", pack, mode, source];
}
- (void)penBluetooth:(id)sender {
    [self settings:@"com.apple.BluetoothSettings"];
}
- (void)refreshPen {
    if (sleeping || screenOff || switchedOut || !ShengDesktopIsActive()) {
        self.penInfo.title = @"触控笔    已暂停读取";
        return;
    }
    char row[384];
    int reports = 0, frames = 0;
    DeskPen status = readStatus("kern.unixnu_pen_diag", row, sizeof row)
        ? desk_pen_status(row, &frames, &reports) : DeskPenUnknown;
    switch (status) {
        case DeskPenOff: self.penInfo.title = @"触控笔    当前启动未启用"; break;
        case DeskPenScan: self.penInfo.title = @"触控笔    扫描异常，已请求恢复"; break;
        case DeskPenService: self.penInfo.title = @"触控笔    输入服务未就绪"; break;
        case DeskPenUnpaired: self.penInfo.title = @"触控笔    未检测到蓝牙输入设备"; break;
        case DeskPenIdle: self.penInfo.title = @"触控笔    等待新采样"; break;
        case DeskPenWaiting: self.penInfo.title = @"触控笔    已连接，等待笔尖信号"; break;
        case DeskPenPressure: self.penInfo.title = @"触控笔    已收到笔帧，等待压感"; break;
        case DeskPenReports:
            self.penInfo.title = [NSString stringWithFormat:@"触控笔    已解码 %d 帧　压感报告 %d", frames, reports];
            break;
        default: self.penInfo.title = @"触控笔    内核未提供状态"; break;
    }
}
- (void)refresh:(id)sender {
    [self updatePower:nil];
    [self refreshPen];
    if (sleeping || screenOff || switchedOut || !ShengDesktopIsActive()) return;
    char line[32768];
    char revision[9];
    BOOL tagged = readStatus("kern.unixnu_sheng_build", line, sizeof line) && desk_revision(line, revision);
    self.version.stringValue = [NSString stringWithFormat:@"macOS %@    ·    %@",
            NSProcessInfo.processInfo.operatingSystemVersionString,
            tagged ? [NSString stringWithFormat:@"运行内核  %s  ·  8 GB / 16K", revision] : @"运行内核未提供版本标记"];
    int bss, err, scans, lock, enabled;
    if (readStatus("kern.unixnu_wifi_diag", line, sizeof line) &&
        desk_field(line, "bss", &bss) && bss >= 0 && desk_field(line, "err", &err) &&
        desk_field(line, "scans", &scans) && scans >= 0) {
        self.radio.stringValue = [NSString stringWithFormat:@"Wi-Fi    缓存 %d 个热点　扫描 %d 次　错误码 %d", bss, scans, err];
    } else self.radio.stringValue = @"Wi-Fi    未取得驱动状态";
    DeskJoin open = readStatus("kern.unixnu_wifi_joins", line, sizeof line) ? desk_open_history(line) : DeskNoHistory;
    NSString *stage;
    switch (open) {
        case DeskOpenStarted: stage = @"已提交请求，完成状态未知"; break;
        case DeskOpenPending: stage = @"最后记录在授权前"; break;
        case DeskOpenCancelled: stage = @"授权前取消或超时"; break;
        case DeskOpenRejected: stage = @"驱动返回失败"; break;
        case DeskOpenLinked: stage = @"关联成功，未记录地址确认"; break;
        case DeskOpenAddress: stage = @"收到 DHCP 应答，网页认证状态未知"; break;
        case DeskOpenLost: stage = @"连接断开"; break;
        case DeskOpenDelivery: stage = @"系统未接收关联通知"; break;
        case DeskOpenGap: stage = @"记录有缺失，请查看诊断摘要"; break;
        case DeskNoHistory: default: stage = @"暂无记录"; break;
    }
    self.association.stringValue = [@"上次开放网络尝试    " stringByAppendingString:stage];
    int localStage;
    NSString *keys = @"密钥服务未知";
    if (readStatus("kern.unixnu_aks_diag", line, sizeof line) &&
        desk_field(line, "lock_state", &lock) && lock >= 0 && lock <= 7 &&
        desk_field(line, "stage", &localStage) && localStage >= 0 && localStage <= 3 &&
        desk_field(line, "enabled", &enabled) && (enabled == 0 || enabled == 1)) {
        if (!enabled) keys = @"密钥服务未启用";
        else if (localStage != 3) keys = @"密钥服务未就绪";
        else keys = [NSString stringWithFormat:@"本地密钥服务已启动　状态码 %d", lock];
    }
    int backing = readStatus("kern.unixnu_data_store", line, sizeof line) ? desk_store_state(line) : -1;
    NSArray<NSString *> *states = @[@"持久存储未启用", @"持久存储为空", @"已接入原存储", @"新建存储",
                                     @"存储接入失败", @"存储读写异常", @"存储只读", @"未采用原存储"];
    NSString *state = backing < 0 ? @"存储状态未知" : states[(NSUInteger)backing];
    self.storage.textColor = backing >= 0 && backing != 2 ? NSColor.systemRedColor : NSColor.labelColor;
    self.storage.stringValue = [NSString stringWithFormat:@"%@    ·    %@", keys, state];
}
- (void)settings:(NSString *)identifier {
    NSURL *url = [NSURL URLWithString:[@"x-apple.systempreferences:" stringByAppendingString:identifier]];
    if (!url || ![NSWorkspace.sharedWorkspace openURL:url])
        [NSWorkspace.sharedWorkspace openURL:[NSURL fileURLWithPath:@"/System/Applications/System Settings.app"]];
}
- (void)keyboardSettings:(id)sender {
    self.hint.stringValue = @"在“无障碍 → 键盘”中打开“无障碍键盘”，或从输入法菜单选择“显示虚拟键盘”。";
    [self settings:@"com.apple.Accessibility-Settings.extension?Keyboard"];
}
- (void)loginKeyboard:(id)sender {
    NSAlert *info = [NSAlert new];
    info.messageText = @"在登录窗口使用无障碍键盘";
    info.informativeText = @"在“系统设置 → 锁屏 → 无障碍选项”中打开“无障碍键盘”。此选项适用于所有用户的登录窗口，可能需要管理员授权。\n\n请先保留实体键盘，分别验证锁屏和重新登录。Sheng Desk 无法在登录前运行。";
    [info addButtonWithTitle:@"打开锁屏设置"];
    [info addButtonWithTitle:@"取消"];
    if ([info runModal] == NSAlertFirstButtonReturn) [self settings:@"com.apple.Lock-Screen-Settings.extension"];
}
- (void)keyboard:(id)sender {
    if (![self.keyboard showManually]) [self keyboardSettings:sender];
    else self.hint.stringValue = @"已请求显示系统键盘。如未出现，请打开“无障碍键盘设置”。";
}
- (void)toggleAuto:(id)sender {
    if (self.keyboard.enabled) {
        [self.keyboard disable];
        self.hint.stringValue = @"自动弹出已关闭。系统键盘可在左上角关闭。";
    } else {
        NSAlert *ask = [NSAlert new];
        ask.messageText = @"本次运行期间自动弹出键盘？";
        ask.informativeText = @"需授予 Sheng Desk 无障碍访问权限。它会检测前台应用中普通输入框的焦点变化，并请求系统显示键盘。必要时会点按系统输入法菜单中的“显示虚拟键盘”。\n\n不会读取输入内容或监听按键。密码框和登录窗口由系统处理。可在菜单栏随时关闭自动弹出。";
        [ask addButtonWithTitle:@"取消"];
        [ask addButtonWithTitle:@"继续"];
        if ([ask runModal] != NSAlertSecondButtonReturn) return;
        if ([self.keyboard enableWithPermission]) {
            self.hint.stringValue = @"已开启。若键盘没有出现，请在系统键盘设置中打开“在菜单栏中显示输入法菜单”。";
        } else {
            self.hint.stringValue = @"请在“隐私与安全性 → 无障碍”中授权，再回到这里开启。仍可手动打开键盘。";
        }
    }
    [self updatePower:nil];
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
    self.awakeItem.title = self.hold.title = @"保持唤醒 20 分钟";
}
- (void)tick:(NSTimer *)sender {
    int left = (int)ceil(self.until - NSProcessInfo.processInfo.systemUptime);
    if (left <= 0) {
        [self stopHolding];
        self.hint.stringValue = @"已结束临时唤醒，继续使用系统原来的休眠设置。";
    } else self.awakeItem.title = self.hold.title = [NSString stringWithFormat:@"结束唤醒   %02d:%02d", left / 60, left % 60];
}
- (void)toggle:(id)sender {
    if (self.until) {
        [self stopHolding];
        self.hint.stringValue = @"已结束临时唤醒。";
        return;
    }
    if (sleeping || screenOff || switchedOut || !ShengDesktopIsActive()) return;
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
- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender { return NO; }
- (BOOL)applicationShouldHandleReopen:(NSApplication *)sender hasVisibleWindows:(BOOL)visible {
    [self showDesk:nil];
    return YES;
}
- (void)quit:(id)sender { [NSApp terminate:nil]; }
- (void)applicationWillTerminate:(NSNotification *)notification {
    [NSWorkspace.sharedWorkspace.notificationCenter removeObserver:self];
    [self.display stop];
    [self.keyboard disable];
    [self.poll invalidate];
    [self stopHolding];
    [NSStatusBar.systemStatusBar removeStatusItem:self.statusItem];
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc == 2 && !strcmp(argv[1], "--self-test")) {
            PowerSample missing = power_parse(NULL, NULL, -1);
            PowerSample unconfirmed = power_parse(NULL, NULL, 1);
            if (![packTemperature(missing) isEqualToString:@"—"] ||
                ![usbTemperature(missing) isEqualToString:@"—"] ||
                ![powerSource(missing) isEqualToString:@"供电未知"] ||
                ![modeStatus(unconfirmed) isEqualToString:@"低功耗 · 未确认"]) return 20;
            return desk_status_check();
        }
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        __attribute__((objc_precise_lifetime)) Desk *delegate = [Desk new];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
