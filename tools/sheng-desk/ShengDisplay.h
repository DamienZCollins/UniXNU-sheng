// SPDX-License-Identifier: BSD-2-Clause-Patent
#import <Cocoa/Cocoa.h>

// Own only children started from this menu during the current desktop session.
@interface ShengDisplay : NSObject
- (instancetype)initWithMenu:(NSMenu *)menu notice:(void (^)(NSString *))notice;
- (void)stop;
@end
