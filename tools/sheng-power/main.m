// SPDX-License-Identifier: BSD-2-Clause-Patent
// Local, foreground sheng power controls. No login item, networking or privileged helper.
#import <Cocoa/Cocoa.h>
#include <stdio.h>
#include <string.h>
#include <sys/sysctl.h>
#include "power.h"

static void readText(const char *key, char *buf, size_t cap) {
    size_t n = cap;
    if (sysctlbyname(key,buf,&n,NULL,0) || !power_text_valid(buf,n,cap))
        buf[0] = 0;
}

static PowerSample sample(void) {
    char charger[2048], cpu[3072];
    int mode = -1;
    size_t n = sizeof(mode);
    if (sysctlbyname("kern.unixnu_power_mode",&mode,&n,NULL,0) || n != sizeof(mode)) mode = -1;
    readText("kern.unixnu_charger_diag",charger,sizeof(charger));
    readText("kern.unixnu_cpufreq",cpu,sizeof(cpu));
    return power_parse(charger,cpu,mode);
}

static NSTextField *field(NSView *parent, NSRect rect, NSString *text, CGFloat size, BOOL strong) {
    NSTextField *f = [NSTextField wrappingLabelWithString:text];
    f.frame = rect;
    f.font = [NSFont systemFontOfSize:size weight:strong ? NSFontWeightSemibold : NSFontWeightRegular];
    f.textColor = strong ? NSColor.labelColor : NSColor.secondaryLabelColor;
    [parent addSubview:f];
    return f;
}

static NSButton *button(NSView *v, NSRect r, NSString *text, id owner, SEL action) {
    NSButton *b = [NSButton buttonWithTitle:text target:owner action:action];
    b.bezelStyle = NSBezelStyleRegularSquare;
    b.controlSize = NSControlSizeLarge;
    b.font = [NSFont systemFontOfSize:16 weight:NSFontWeightMedium];
    b.frame = r;
    [v addSubview:b];
    return b;
}

static void divider(NSView *v, CGFloat y) {
    NSBox *line = [[NSBox alloc] initWithFrame:NSMakeRect(26,y,490,1)];
    line.boxType = NSBoxSeparator;
    [v addSubview:line];
}

static NSString *modeTitle(int mode) {
    switch (mode) {
        case 0: return @"标准";
        case 1: return @"低功耗";
        case 2: return @"高性能";
        default: return @"不可用";
    }
}

static NSString *reaction(int t) {
    switch (t) {
        case 0: return @"正常";
        case 1: return @"升高";
        case 2: return @"较高";
        case 3: return @"严重";
        case 4: return @"休眠保护";
        default: return @"暂无读数";
    }
}

@interface PowerPanel : NSObject <NSApplicationDelegate> {
    ChargeClock clock;
    BOOL changing;
    int awaiting;
    double requestedAt;
}
@property(strong) NSWindow *window;
@property(strong) NSTextField *mode, *pack, *usb, *cpu, *summary, *caution, *notice;
@property(strong) NSButton *low, *normal;
@property(strong) NSTimer *timer;
@end

@implementation PowerPanel
- (void)applicationDidFinishLaunching:(NSNotification *)note {
    (void)note;
    awaiting = -1;
    self.window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0,0,542,467)
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable
        backing:NSBackingStoreBuffered defer:NO];
    self.window.title = @"Sheng Power";
    self.window.releasedWhenClosed = NO;
    NSView *v = self.window.contentView;
    field(v,NSMakeRect(26,403,338,40),@"电源与温度",26,YES);
    self.mode=field(v,NSMakeRect(353,408,160,29),@"读取中",19,YES);
    self.mode.alignment=NSTextAlignmentRight;
    field(v,NSMakeRect(27,381,485,22),@"小米平板 6S Pro    ·    每 4 秒读取驱动缓存，电池更新较慢",14,NO);
    divider(v,368);
    field(v,NSMakeRect(26,326,151,23),@"电池温度",14,NO);
    field(v,NSMakeRect(194,326,151,23),@"USB-C 接口",14,NO);
    field(v,NSMakeRect(364,326,155,23),@"最忙 CPU 簇",14,NO);
    self.pack=field(v,NSMakeRect(26,284,164,42),@"—",25,YES);
    self.usb=field(v,NSMakeRect(194,284,164,42),@"—",25,YES);
    self.cpu=field(v,NSMakeRect(364,284,151,42),@"—",25,YES);
    self.summary=field(v,NSMakeRect(26,249,492,31),@"",15,YES);
    divider(v,241);
    self.caution=field(v,NSMakeRect(26,174,490,50),@"",15,NO);
    self.low=button(v,NSMakeRect(22,107,245,52),@"开启低功耗",self,@selector(low:));
    self.normal=button(v,NSMakeRect(275,107,245,52),@"切回标准",self,@selector(normal:));
    self.notice=field(v,NSMakeRect(26,56,490,40),@"切换时由 macOS 请求本机管理员授权。无需 Apple 账户。",13,NO);
    field(v,NSMakeRect(26,10,487,39),@"模式会保留到切换或重启。重启后恢复系统接管。若机身异常发烫，请断开充电并关机。",13,NO);
    [self refresh:nil];
    self.timer=[NSTimer scheduledTimerWithTimeInterval:4 target:self selector:@selector(refresh:) userInfo:nil repeats:YES];
    self.timer.tolerance=0.7;
    [NSWorkspace.sharedWorkspace.notificationCenter addObserver:self
        selector:@selector(resetReadings:) name:NSWorkspaceDidWakeNotification object:nil];
    [NSNotificationCenter.defaultCenter addObserver:self selector:@selector(resetReadings:)
        name:NSWindowDidDeminiaturizeNotification object:self.window];
    [self.window center];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (void)resetReadings:(NSNotification *)notification {
    clock=(ChargeClock){0};
    if (awaiting>=0 && [notification.name isEqualToString:NSWorkspaceDidWakeNotification]) {
        awaiting=-1;
        self.notice.stringValue=@"睡眠中断了核对。请查看唤醒后的模式读数。";
    }
    [self refresh:nil];
}

- (PowerSample)reading {
    PowerSample s=sample();
    power_freshness(&s,&clock,NSProcessInfo.processInfo.systemUptime);
    return s;
}
- (void)refresh:(NSTimer *)unused {
    if (unused && self.window.isMiniaturized) return;
    PowerSample s=[self reading];
    BOOL confirmed=power_mode_confirmed(s);
    self.mode.stringValue=s.mode<0 || confirmed ? modeTitle(s.mode) :
        [NSString stringWithFormat:@"%@ · 未确认",modeTitle(s.mode)];
    self.mode.textColor=confirmed && s.mode==1 ? NSColor.systemGreenColor : NSColor.labelColor;
    self.pack.stringValue=s.pack_valid ? [NSString stringWithFormat:@"%.1f °C",s.pack_centi/100.0] : @"—";
    self.usb.stringValue=s.usb_valid ? [NSString stringWithFormat:@"%.1f °C",s.usb_milli/1000.0] : @"—";
    self.cpu.stringValue=s.cpu_busy_pm>=0 ? [NSString stringWithFormat:@"%.0f %%",s.cpu_busy_pm/10.0] : @"—";
    NSString *input=!s.source_known ? @"供电未知" : s.charging ? @"正在充电" : s.external ? @"外接电源" : @"电池供电";
    self.summary.stringValue=[NSString stringWithFormat:@"%@    ·    系统热压力    %@",input,reaction(s.pressure)];
    self.caution.textColor=s.hot ? NSColor.systemRedColor : NSColor.secondaryLabelColor;
    if (s.hot)
        self.caution.stringValue=@"检测到升温或保护标志。请停止使用，安全时拔掉充电线、关机降温。";
    else if (s.observed && !s.pack_age_supported)
        self.caution.stringValue=@"无法核对电池温度的采样时间。旧版内核或数据异常时仅显示读数，不能切换模式。";
    else if (s.pack_stale)
        self.caution.stringValue=@"电池温度读数已过期。等待驱动重新采样后再切换模式。";
    else if (!s.console_ready)
        self.caution.stringValue=@"等待有效的 sheng 电池和调频数据。缺失数据以横线显示，暂不切换模式。";
    else if (s.pack_centi <= 0)
        self.caution.stringValue=@"电池温度读数偏低，暂不切换模式。";
    else if (s.external && !s.usb_valid)
        self.caution.stringValue=@"接口温度暂无有效读数。低功耗只降低设备负载，不能替代充电保护。";
    else
        self.caution.stringValue=@"低功耗会降低处理器与图形负载上限，让背光稍暗。打开应用可能变慢，充电协议和电流设置保持原样。";
    if (awaiting>=0) {
        int status=power_confirmation(s,awaiting,NSProcessInfo.processInfo.systemUptime-requestedAt);
        if (status==PowerConfirmed) {
            self.notice.stringValue=[NSString stringWithFormat:@"上次请求已确认，调频器读回%@模式。关闭窗口不会切换模式。",modeTitle(awaiting)];
            awaiting=-1;
        } else if (status==PowerTimedOut) {
            awaiting=-1;
            self.notice.stringValue=@"未能在 12 秒内确认调频器响应。请查看当前读数，勿反复点击。";
        }
    }
    self.low.enabled=!changing && awaiting<0 && can_switch(s,1);
    self.normal.enabled=!changing && awaiting<0 && can_switch(s,0);
}

- (void)low:(id)sender { (void)sender; [self request:1]; }
- (void)normal:(id)sender { (void)sender; [self request:0]; }
- (void)request:(int)target {
    if (changing || awaiting>=0 || !can_switch([self reading],target)) { [self refresh:nil]; return; }
    changing=YES;
    [self refresh:nil];
    NSAlert *ask=[[NSAlert alloc] init];
    ask.messageText=target ? @"开启低功耗模式？" : @"切回标准模式？";
    ask.informativeText=target ?
        @"会降低 CPU 和 GPU 的性能上限并调暗背光。只修改本次启动的电源模式。请在系统窗口授权。" :
        @"将使用标准性能，功耗可能上升。标准模式会保持到重启，重启后由系统重新接管。";
    [ask addButtonWithTitle:@"取消"];
    [ask addButtonWithTitle:target ? @"开启低功耗" : @"切回标准"];
    if ([ask runModal]!=NSAlertSecondButtonReturn) {
        self.notice.stringValue=@"已取消，未请求写入。";
    } else if (!can_switch([self reading],target)) {
        self.notice.stringValue=@"设备读数有变化，未请求写入。";
    } else {
        // Two fixed commands only. No user data, Apple account or credential enters this process.
        NSString *source=target ?
            @"do shell script \"/usr/sbin/sysctl -w kern.unixnu_power_mode=1\" with administrator privileges" :
            @"do shell script \"/usr/sbin/sysctl -w kern.unixnu_power_mode=0\" with administrator privileges";
        NSAppleScript *op=[[NSAppleScript alloc] initWithSource:source];
        NSDictionary *error=nil;
        if ([op executeAndReturnError:&error]) {
            awaiting=target;
            requestedAt=NSProcessInfo.processInfo.systemUptime;
            self.notice.stringValue=@"正在核对模式和调频器的实际读数…";
        } else {
            self.notice.stringValue=@"授权已取消或写入失败。请以面板上的模式为准。";
        }
    }
    changing=NO;
    [self refresh:nil];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)app { (void)app; return YES; }
- (void)applicationWillTerminate:(NSNotification *)note {
    (void)note;
    [self.timer invalidate];
    [NSWorkspace.sharedWorkspace.notificationCenter removeObserver:self];
    [NSNotificationCenter.defaultCenter removeObserver:self];
}
@end

int main(int argc, const char **argv) {
    @autoreleasepool {
        if (argc==2 && !strcmp(argv[1],"--self-test")) {
            // No device, window, AppleScript execution or administrator prompt in CI.
            const char *cpu="version=1 available=1 mode=4 panel_off=0 age_ns=8000000 power_mode=0 thermal_level=0\n";
            const char *battery="battery: st=4 fl=11 ans=85 temp=2950\nbattery-raw: temp=2950 valid=a1 temp_age_ms=10 inhibited=0\ncharger: on=0\n";
            const char *legacy="battery: st=4 fl=11 ans=85 temp=2950\nbattery-raw: temp=2950 valid=a1\ncharger: on=0\n";
            PowerSample s=power_parse(battery,cpu,0);
            ChargeClock now={0};
            power_freshness(&s,&now,1);
            if (!can_switch(s,1) || can_switch(s,0) || can_switch(s,2) ||
                can_switch(power_parse(NULL,NULL,-1),1) ||
                can_switch(power_parse(legacy,cpu,0),1) ||
                power_confirmation(s,1,12)!=PowerTimedOut ||
                ![modeTitle(1) isEqualToString:@"低功耗"] || ![reaction(0) isEqualToString:@"正常"]) return 1;
            puts("PASS Sheng Power self-test (synthetic data, no hardware access)");
            return 0;
        }
        NSApplication *app=[NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        __attribute__((objc_precise_lifetime)) PowerPanel *delegate=[PowerPanel new];
        app.delegate=delegate;
        [app run];
    }
    return 0;
}
