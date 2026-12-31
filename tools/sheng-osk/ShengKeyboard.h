// SPDX-License-Identifier: BSD-2-Clause-Patent
#import <Cocoa/Cocoa.h>

BOOL ShengDesktopIsActive(void);

// A session-local object owned by Desk. All operations run on the main thread.
@interface ShengKeyboard : NSObject
@property(nonatomic, readonly) BOOL enabled;
@property(nonatomic, readonly) NSString *status;
- (BOOL)enableWithPermission;
- (void)disable;
- (void)updateDesktop:(BOOL)active;
- (BOOL)showManually;
@end
