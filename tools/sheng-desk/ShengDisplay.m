// SPDX-License-Identifier: BSD-2-Clause-Patent
#import "ShengDisplay.h"
#import "../sheng-osk/ShengKeyboard.h"

@interface ShengDisplay ()
@property (strong) NSTask *rotation, *ambient;
@property (strong) NSMenuItem *rotateItem, *ambientItem, *resetItem;
@property (copy) void (^notice)(NSString *);
@property BOOL quitting, stoppingRotation, stoppingAmbient;
@end

@implementation ShengDisplay
- (instancetype)initWithMenu:(NSMenu *)menu notice:(void (^)(NSString *))notice {
    self = [super init];
    if (self) {
        self.notice = notice;
        self.rotateItem = [menu addItemWithTitle:@"自动旋转" action:@selector(toggleRotation:) keyEquivalent:@""];
        self.ambientItem = [menu addItemWithTitle:@"按环境光调整色温" action:@selector(toggleAmbient:) keyEquivalent:@""];
        self.resetItem = [menu addItemWithTitle:@"恢复横屏" action:@selector(reset:) keyEquivalent:@""];
        for (NSMenuItem *item in @[self.rotateItem, self.ambientItem, self.resetItem]) item.target = self;
    }
    return self;
}
- (void)finished:(NSTask *)child {
    if (self.quitting) return;
    BOOL ambient = child == self.ambient;
    if (!ambient && child != self.rotation) return;
    BOOL requested = ambient ? self.stoppingAmbient : self.stoppingRotation;
    if (ambient) {
        self.ambient = nil;
        self.stoppingAmbient = NO;
        self.ambientItem.enabled = YES;
        self.ambientItem.state = NSControlStateValueOff;
    } else {
        self.rotation = nil;
        self.stoppingRotation = NO;
        self.rotateItem.enabled = self.resetItem.enabled = YES;
        self.rotateItem.state = NSControlStateValueOff;
    }
    if (!requested && child.terminationStatus != 0 && ShengDesktopIsActive()) {
        if (child.terminationReason != NSTaskTerminationReasonExit)
            self.notice(@"显示工具意外退出，请检查内屏状态后重新开启。");
        else if (child.terminationStatus == 3)
            self.notice(@"未取得显示控制锁。请检查同一功能是否已运行，或临时目录权限是否正常。");
        else if (!ambient && child.terminationStatus == 10)
            self.notice(@"自动旋转已停止。内屏旋转服务持续无响应，请检查内核版本后重新开启。");
        else if (!ambient && child.terminationStatus == 11)
            self.notice(@"自动旋转已停止。内屏未能转到目标方向，请检查屏幕，必要时选择“恢复横屏”。");
        else self.notice(ambient ? @"环境色温不可用。请检查传感器、显示服务和手动色温设置。"
                                 : @"无法控制内屏。请检查内核版本，并退出屏幕镜像模式。");
    }
}
- (void)startAmbient:(BOOL)ambient reset:(BOOL)reset {
    if (self.quitting || !ShengDesktopIsActive() || (ambient ? self.ambient : self.rotation)) return;
    NSTask *child = [NSTask new];
    child.executableURL = [NSBundle.mainBundle.bundleURL URLByAppendingPathComponent:@"Contents/Helpers/sheng-rotated"];
    child.arguments = reset ? @[@"--set", @"0"] : ambient ? @[@"--ambient"] : @[@"--auto"];
    child.standardInput = NSFileHandle.fileHandleWithNullDevice;
    child.standardOutput = NSFileHandle.fileHandleWithNullDevice;
    child.standardError = NSFileHandle.fileHandleWithNullDevice;
    __weak ShengDisplay *owner = self;
    child.terminationHandler = ^(NSTask *ended) {
        dispatch_async(dispatch_get_main_queue(), ^{ [owner finished:ended]; });
    };
    NSError *error = nil;
    if (![child launchAndReturnError:&error]) {
        self.notice(@"内置显示工具无法启动。请检查 Sheng Desk 的完整性。");
        return;
    }
    if (ambient) {
        self.ambient = child;
        self.ambientItem.state = NSControlStateValueOn;
    } else {
        self.rotation = child;
        self.rotateItem.state = reset ? NSControlStateValueOff : NSControlStateValueOn;
        self.rotateItem.enabled = !reset;
        self.resetItem.enabled = NO;
    }
}
- (void)toggleRotation:(id)sender {
    if (!self.rotation) { [self startAmbient:NO reset:NO]; return; }
    self.stoppingRotation = YES;
    self.rotateItem.enabled = NO;
    if (self.rotation.running) [self.rotation terminate];
}
- (void)toggleAmbient:(id)sender {
    if (!self.ambient) { [self startAmbient:YES reset:NO]; return; }
    self.stoppingAmbient = YES;
    self.ambientItem.enabled = NO;
    if (self.ambient.running) [self.ambient terminate];
}
- (void)reset:(id)sender { [self startAmbient:NO reset:YES]; }
- (void)stop {
    self.quitting = YES;
    if (self.rotation.running) [self.rotation terminate];
    if (self.ambient.running) [self.ambient terminate];
}
@end
