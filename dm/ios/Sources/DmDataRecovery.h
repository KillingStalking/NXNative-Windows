// Interactive UIKit recovery screen shown when a split-data iOS build starts without a valid Documents/romfs.img.
// Pure Objective-C + UIKit so it compiles with LLVM clang on Windows without a Swift toolchain.
#import <UIKit/UIKit.h>

NS_ASSUME_NONNULL_BEGIN

@interface DmDataRecoveryVC : UIViewController
@property (nonatomic, copy, nullable) void (^onRecovered)(void);
- (void)checkAgainAutomatically;
@end

NS_ASSUME_NONNULL_END
