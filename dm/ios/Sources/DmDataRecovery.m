// Interactive UIKit recovery screen for missing, incomplete, mismatched, or unreadable split-data RomFS images.
// Styled to match DmLauncherVC (win/ios/Launcher.m) using Objective-C and UIKit only.
#import "DmDataRecovery.h"
#import <QuartzCore/QuartzCore.h>
#import <UniformTypeIdentifiers/UniformTypeIdentifiers.h>
#import "DmRotation.h"
#include "romfs_identity.h"
#include <errno.h>
#include <fcntl.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <unistd.h>

extern int front_ios_boot_retry(void);
extern const char *front_ios_boot_message(void);
extern int front_ios_romfs_status(romfs_id_status *out);
extern int front_ios_boot_recoverable(void);

static UIFont *recovery_scaled_bold_font(UIFontTextStyle style) {
    UIFontDescriptor *base = [UIFontDescriptor preferredFontDescriptorWithTextStyle:style];
    UIFontDescriptor *bold = [base fontDescriptorWithSymbolicTraits:UIFontDescriptorTraitBold];
    UIFont *font = bold ? [UIFont fontWithDescriptor:bold size:0] : [UIFont preferredFontForTextStyle:style];
    return [[UIFontMetrics metricsForTextStyle:style] scaledFontForFont:font];
}

static id recovery_bundle_info(NSString *key) {
    return [NSBundle.mainBundle objectForInfoDictionaryKey:key];
}

static UIImage *recovery_app_icon(void) {
    UIImage *icon = [UIImage imageNamed:@"AppIcon"];
    if (icon) return icon;
    NSDictionary *icons = recovery_bundle_info(@"CFBundleIcons");
    NSArray *files = [icons isKindOfClass:NSDictionary.class] ? icons[@"CFBundlePrimaryIcon"][@"CFBundleIconFiles"] : nil;
    for (NSString *file in [files reverseObjectEnumerator]) {
        UIImage *img = [file isKindOfClass:NSString.class] ? [UIImage imageNamed:file] : nil;
        if (img) return img;
    }
    return [UIImage imageNamed:@"AppIcon60x60"];
}

static NSString *recovery_format_bytes(uint64_t bytes) {
    return [NSByteCountFormatter stringFromByteCount:(long long)bytes countStyle:NSByteCountFormatterCountStyleFile];
}

static uint64_t recovery_available_bytes(NSString *dir) {
    NSURL *url = [NSURL fileURLWithPath:dir];
    id val = nil;
    if ([url getResourceValue:&val forKey:NSURLVolumeAvailableCapacityForImportantUsageKey error:nil] && [val isKindOfClass:NSNumber.class]) {
        long long n = [val longLongValue];
        if (n >= 0) return (uint64_t)n;
    }
    val = nil;
    if ([url getResourceValue:&val forKey:NSURLVolumeAvailableCapacityKey error:nil] && [val isKindOfClass:NSNumber.class]) {
        long long n = [val longLongValue];
        if (n >= 0) return (uint64_t)n;
    }
    struct statvfs vfs;
    if (statvfs(dir.fileSystemRepresentation, &vfs) == 0)
        return (uint64_t)vfs.f_bavail * (uint64_t)vfs.f_frsize;
    return 0;
}

static void recovery_announce(NSString *text) {
    if (!text.length) return;
    UIAccessibilityPostNotification(UIAccessibilityAnnouncementNotification, text);
}

@interface DmDataRecoveryVC () <UIDocumentPickerDelegate> {
    _Atomic int _cancelImport;
}
@property (nonatomic, strong) UIImageView *statusIcon;
@property (nonatomic, strong) UILabel *statusTitleLabel;
@property (nonatomic, strong) UILabel *statusBodyLabel;
@property (nonatomic, strong) UILabel *detailsLabel;
@property (nonatomic, strong) UILabel *feedbackLabel;
@property (nonatomic, strong) UIStackView *progressBox;
@property (nonatomic, strong) UILabel *progressTitleLabel;
@property (nonatomic, strong) UIProgressView *progressBar;
@property (nonatomic, strong) UILabel *progressDetailLabel;
@property (nonatomic, strong) UIButton *cancelButton;
@property (nonatomic, strong) UIButton *importButton;
@property (nonatomic, strong) UIButton *checkButton;
@property (nonatomic) BOOL importing;
@property (nonatomic) BOOL recovered;
@end

@implementation DmDataRecoveryVC

- (void)viewDidLoad {
    [super viewDidLoad];
    self.overrideUserInterfaceStyle = UIUserInterfaceStyleDark;
    self.view.backgroundColor = UIColor.systemGroupedBackgroundColor;

    UIScrollView *scroll = [UIScrollView new];
    scroll.translatesAutoresizingMaskIntoConstraints = NO;
    scroll.alwaysBounceVertical = NO;
    scroll.showsHorizontalScrollIndicator = NO;
    [self.view addSubview:scroll];

    UIView *content = [UIView new];
    content.translatesAutoresizingMaskIntoConstraints = NO;
    [scroll addSubview:content];

    UIStackView *column = [UIStackView new];
    column.axis = UILayoutConstraintAxisVertical;
    column.alignment = UIStackViewAlignmentCenter;
    column.spacing = 16;
    column.translatesAutoresizingMaskIntoConstraints = NO;
    [content addSubview:column];

    UIImage *icon = recovery_app_icon();
    if (icon) {
        UIImageView *iv = [[UIImageView alloc] initWithImage:icon];
        iv.layer.cornerRadius = 22;
        iv.layer.cornerCurve = kCACornerCurveContinuous;
        iv.clipsToBounds = YES;
        iv.isAccessibilityElement = NO;
        [NSLayoutConstraint activateConstraints:@[
            [iv.widthAnchor constraintEqualToConstant:96],
            [iv.heightAnchor constraintEqualToConstant:96]]];
        [column addArrangedSubview:iv];
    }

    UILabel *title = [UILabel new];
    title.text = @"Game data needed";
    title.font = recovery_scaled_bold_font(UIFontTextStyleTitle1);
    title.adjustsFontForContentSizeCategory = YES;
    title.numberOfLines = 0;
    title.textAlignment = NSTextAlignmentCenter;
    title.accessibilityTraits |= UIAccessibilityTraitHeader;
    [column addArrangedSubview:title];

    NSString *appName = [recovery_bundle_info(@"CFBundleDisplayName") isKindOfClass:NSString.class] ? recovery_bundle_info(@"CFBundleDisplayName") : @"Game";
    NSString *appVer = [recovery_bundle_info(@"CFBundleShortVersionString") isKindOfClass:NSString.class] ? recovery_bundle_info(@"CFBundleShortVersionString") : @"";
    UILabel *subtitle = [UILabel new];
    subtitle.text = appVer.length ? [NSString stringWithFormat:@"%@ · Version %@", appName, appVer] : appName;
    subtitle.font = [UIFont preferredFontForTextStyle:UIFontTextStyleCallout];
    subtitle.adjustsFontForContentSizeCategory = YES;
    subtitle.numberOfLines = 0;
    subtitle.textAlignment = NSTextAlignmentCenter;
    subtitle.textColor = UIColor.secondaryLabelColor;
    [column addArrangedSubview:subtitle];

    // Diagnostic card
    UIView *card = [UIView new];
    card.translatesAutoresizingMaskIntoConstraints = NO;
    card.backgroundColor = UIColor.secondarySystemGroupedBackgroundColor;
    card.layer.cornerRadius = 16;
    card.layer.cornerCurve = kCACornerCurveContinuous;

    UIStackView *cardStack = [UIStackView new];
    cardStack.axis = UILayoutConstraintAxisVertical;
    cardStack.alignment = UIStackViewAlignmentFill;
    cardStack.spacing = 10;
    cardStack.translatesAutoresizingMaskIntoConstraints = NO;
    [card addSubview:cardStack];

    self.statusIcon = [UIImageView new];
    self.statusIcon.contentMode = UIViewContentModeScaleAspectFit;
    self.statusIcon.translatesAutoresizingMaskIntoConstraints = NO;
    [self.statusIcon setContentHuggingPriority:UILayoutPriorityRequired forAxis:UILayoutConstraintAxisHorizontal];

    self.statusTitleLabel = [UILabel new];
    self.statusTitleLabel.font = recovery_scaled_bold_font(UIFontTextStyleHeadline);
    self.statusTitleLabel.adjustsFontForContentSizeCategory = YES;
    self.statusTitleLabel.numberOfLines = 0;

    UIStackView *statusHeader = [[UIStackView alloc] initWithArrangedSubviews:@[self.statusIcon, self.statusTitleLabel]];
    statusHeader.axis = UILayoutConstraintAxisHorizontal;
    statusHeader.alignment = UIStackViewAlignmentCenter;
    statusHeader.spacing = 8;
    [cardStack addArrangedSubview:statusHeader];

    self.statusBodyLabel = [UILabel new];
    self.statusBodyLabel.font = [UIFont preferredFontForTextStyle:UIFontTextStyleBody];
    self.statusBodyLabel.adjustsFontForContentSizeCategory = YES;
    self.statusBodyLabel.numberOfLines = 0;
    self.statusBodyLabel.textColor = UIColor.secondaryLabelColor;
    [cardStack addArrangedSubview:self.statusBodyLabel];

    self.detailsLabel = [UILabel new];
    self.detailsLabel.font = [UIFont monospacedDigitSystemFontOfSize:13 weight:UIFontWeightRegular];
    self.detailsLabel.adjustsFontForContentSizeCategory = YES;
    self.detailsLabel.numberOfLines = 0;
    self.detailsLabel.textColor = UIColor.tertiaryLabelColor;
    self.detailsLabel.hidden = YES;
    [cardStack addArrangedSubview:self.detailsLabel];

    self.feedbackLabel = [UILabel new];
    self.feedbackLabel.font = [UIFont preferredFontForTextStyle:UIFontTextStyleFootnote];
    self.feedbackLabel.adjustsFontForContentSizeCategory = YES;
    self.feedbackLabel.numberOfLines = 0;
    self.feedbackLabel.textColor = UIColor.systemOrangeColor;
    self.feedbackLabel.hidden = YES;
    [cardStack addArrangedSubview:self.feedbackLabel];

    [NSLayoutConstraint activateConstraints:@[
        [cardStack.topAnchor constraintEqualToAnchor:card.topAnchor constant:16],
        [cardStack.bottomAnchor constraintEqualToAnchor:card.bottomAnchor constant:-16],
        [cardStack.leadingAnchor constraintEqualToAnchor:card.leadingAnchor constant:16],
        [cardStack.trailingAnchor constraintEqualToAnchor:card.trailingAnchor constant:-16]]];
    [column addArrangedSubview:card];

    // Import progress box (shown only while validating / copying)
    self.progressBox = [UIStackView new];
    self.progressBox.axis = UILayoutConstraintAxisVertical;
    self.progressBox.alignment = UIStackViewAlignmentFill;
    self.progressBox.spacing = 10;
    self.progressBox.hidden = YES;

    self.progressTitleLabel = [UILabel new];
    self.progressTitleLabel.font = recovery_scaled_bold_font(UIFontTextStyleSubheadline);
    self.progressTitleLabel.adjustsFontForContentSizeCategory = YES;
    self.progressTitleLabel.textAlignment = NSTextAlignmentCenter;
    self.progressTitleLabel.numberOfLines = 0;

    self.progressBar = [[UIProgressView alloc] initWithProgressViewStyle:UIProgressViewStyleDefault];

    self.progressDetailLabel = [UILabel new];
    self.progressDetailLabel.font = [UIFont monospacedDigitSystemFontOfSize:13 weight:UIFontWeightRegular];
    self.progressDetailLabel.adjustsFontForContentSizeCategory = YES;
    self.progressDetailLabel.textAlignment = NSTextAlignmentCenter;
    self.progressDetailLabel.textColor = UIColor.secondaryLabelColor;
    self.progressDetailLabel.numberOfLines = 0;

    __weak DmDataRecoveryVC *weakSelf = self;
    UIButtonConfiguration *cancelCfg = [UIButtonConfiguration tintedButtonConfiguration];
    cancelCfg.title = @"Cancel import";
    cancelCfg.baseForegroundColor = UIColor.systemRedColor;
    cancelCfg.baseBackgroundColor = UIColor.systemRedColor;
    cancelCfg.cornerStyle = UIButtonConfigurationCornerStyleCapsule;
    cancelCfg.buttonSize = UIButtonConfigurationSizeMedium;
    self.cancelButton = [UIButton buttonWithConfiguration:cancelCfg primaryAction:[UIAction actionWithHandler:^(UIAction *a) {
        (void)a;
        [weakSelf cancelImport];
    }]];
    self.cancelButton.titleLabel.adjustsFontForContentSizeCategory = YES;

    [self.progressBox addArrangedSubview:self.progressTitleLabel];
    [self.progressBox addArrangedSubview:self.progressBar];
    [self.progressBox addArrangedSubview:self.progressDetailLabel];
    [self.progressBox addArrangedSubview:self.cancelButton];
    [column addArrangedSubview:self.progressBox];

    // Primary button: Import RomFS image (styled like DmLauncherVC's Play button)
    UIButtonConfiguration *importCfg = nil;
    SEL glass = NSSelectorFromString(@"prominentGlassButtonConfiguration");
    if ([UIButtonConfiguration respondsToSelector:glass])
        importCfg = ((UIButtonConfiguration *(*)(id, SEL))[UIButtonConfiguration methodForSelector:glass])(UIButtonConfiguration.class, glass);
    if (!importCfg) importCfg = [UIButtonConfiguration filledButtonConfiguration];
    importCfg.buttonSize = UIButtonConfigurationSizeLarge;
    importCfg.cornerStyle = UIButtonConfigurationCornerStyleCapsule;
    importCfg.title = @"Import RomFS image";
    importCfg.titleLineBreakMode = NSLineBreakByWordWrapping;
    importCfg.titleTextAttributesTransformer = ^NSDictionary<NSAttributedStringKey, id> *(NSDictionary<NSAttributedStringKey, id> *incoming) {
        NSMutableDictionary *out = [incoming mutableCopy];
        out[NSFontAttributeName] = recovery_scaled_bold_font(UIFontTextStyleTitle3);
        return out;
    };
    self.importButton = [UIButton buttonWithConfiguration:importCfg primaryAction:[UIAction actionWithHandler:^(UIAction *a) {
        (void)a;
        [weakSelf presentImportPicker];
    }]];
    self.importButton.titleLabel.adjustsFontForContentSizeCategory = YES;
    [column addArrangedSubview:self.importButton];

    // Secondary button: Check again
    UIButtonConfiguration *checkCfg = [UIButtonConfiguration tintedButtonConfiguration];
    checkCfg.buttonSize = UIButtonConfigurationSizeLarge;
    checkCfg.cornerStyle = UIButtonConfigurationCornerStyleCapsule;
    checkCfg.title = @"Check again";
    checkCfg.titleLineBreakMode = NSLineBreakByWordWrapping;
    self.checkButton = [UIButton buttonWithConfiguration:checkCfg primaryAction:[UIAction actionWithHandler:^(UIAction *a) {
        (void)a;
        [weakSelf checkAgainTapped];
    }]];
    self.checkButton.titleLabel.adjustsFontForContentSizeCategory = YES;
    [column addArrangedSubview:self.checkButton];

    UILayoutGuide *safe = self.view.safeAreaLayoutGuide;
    NSLayoutConstraint *colPrefW = [column.widthAnchor constraintEqualToConstant:520];
    colPrefW.priority = UILayoutPriorityDefaultHigh;
    NSLayoutConstraint *colTopHug = [column.topAnchor constraintEqualToAnchor:content.topAnchor constant:24];
    colTopHug.priority = UILayoutPriorityDefaultLow;

    [NSLayoutConstraint activateConstraints:@[
        [scroll.topAnchor constraintEqualToAnchor:safe.topAnchor],
        [scroll.bottomAnchor constraintEqualToAnchor:safe.bottomAnchor],
        [scroll.leadingAnchor constraintEqualToAnchor:safe.leadingAnchor],
        [scroll.trailingAnchor constraintEqualToAnchor:safe.trailingAnchor],
        [content.topAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.topAnchor],
        [content.bottomAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.bottomAnchor],
        [content.leadingAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.leadingAnchor],
        [content.trailingAnchor constraintEqualToAnchor:scroll.contentLayoutGuide.trailingAnchor],
        [content.widthAnchor constraintEqualToAnchor:scroll.frameLayoutGuide.widthAnchor],
        [content.heightAnchor constraintGreaterThanOrEqualToAnchor:scroll.frameLayoutGuide.heightAnchor],

        colPrefW,
        [column.widthAnchor constraintLessThanOrEqualToAnchor:content.widthAnchor constant:-32],
        [column.centerXAnchor constraintEqualToAnchor:content.centerXAnchor],
        [column.topAnchor constraintGreaterThanOrEqualToAnchor:content.topAnchor constant:24],
        [column.bottomAnchor constraintLessThanOrEqualToAnchor:content.bottomAnchor constant:-24],
        [column.centerYAnchor constraintEqualToAnchor:content.centerYAnchor],
        colTopHug,

        [card.widthAnchor constraintEqualToAnchor:column.widthAnchor],
        [self.progressBox.widthAnchor constraintEqualToAnchor:column.widthAnchor],
        [self.importButton.widthAnchor constraintEqualToAnchor:column.widthAnchor],
        [self.importButton.heightAnchor constraintGreaterThanOrEqualToConstant:48],
        [self.checkButton.widthAnchor constraintEqualToAnchor:column.widthAnchor],
        [self.checkButton.heightAnchor constraintGreaterThanOrEqualToConstant:48],
        [self.cancelButton.heightAnchor constraintGreaterThanOrEqualToConstant:44]]];

    [self refreshDiagnostics];
}

- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return dm_rotation_vc_mask(); }
- (BOOL)prefersStatusBarHidden { return YES; }
- (BOOL)prefersHomeIndicatorAutoHidden { return YES; }

- (void)setFeedbackMessage:(nullable NSString *)message isError:(BOOL)isError {
    if (!message.length) {
        self.feedbackLabel.hidden = YES;
        self.feedbackLabel.text = nil;
        return;
    }
    self.feedbackLabel.textColor = isError ? UIColor.systemRedColor : UIColor.systemOrangeColor;
    self.feedbackLabel.text = message;
    self.feedbackLabel.hidden = NO;
    recovery_announce(message);
}

- (void)refreshDiagnostics {
    BOOL recoverable = front_ios_boot_recoverable() != 0;
    self.importButton.hidden = !recoverable || self.importing;
    self.checkButton.hidden = !recoverable || self.importing;

    romfs_id_status st;
    BOOL hasStatus = front_ios_romfs_status(&st) != 0;

    if (!recoverable) {
        self.statusIcon.image = [UIImage systemImageNamed:@"xmark.octagon.fill"];
        self.statusIcon.tintColor = UIColor.systemRedColor;
        self.statusTitleLabel.text = @"App data error";
        const char *msg = front_ios_boot_message();
        self.statusBodyLabel.text = msg ? @(msg) : @"This app's game data configuration is missing or invalid. Rebuild and reinstall the app.";
        self.detailsLabel.hidden = YES;
        return;
    }

    NSString *title = @"RomFS image missing";
    NSString *symbol = @"doc.badge.plus";
    UIColor *tint = UIColor.systemOrangeColor;
    NSString *body = @"This split-data build needs romfs.img in the app's Documents folder. Tap Import RomFS image to select it from Files, or copy romfs.img from your computer using Apple Devices and tap Check again.";

    if (hasStatus) {
        switch (st.kind) {
            case ROMFS_STATUS_INCOMPLETE:
                title = @"RomFS image incomplete";
                symbol = @"exclamationmark.triangle.fill";
                body = @"The romfs.img file in Documents is incomplete (partial copy). Finish copying it or import a complete romfs.img.";
                break;
            case ROMFS_STATUS_MISMATCHED:
                title = @"Wrong RomFS version";
                symbol = @"exclamationmark.triangle.fill";
                tint = UIColor.systemRedColor;
                body = @"The romfs.img file in Documents belongs to a different game or update. Replace it with the image built for this app.";
                break;
            case ROMFS_STATUS_UNREADABLE:
                title = @"RomFS image unreadable";
                symbol = @"xmark.octagon.fill";
                tint = UIColor.systemRedColor;
                body = @"The romfs.img file in Documents could not be read or is not a valid RomFS image. Import a valid romfs.img built for this app.";
                break;
            case ROMFS_STATUS_MISSING:
            case ROMFS_STATUS_NONE:
            case ROMFS_STATUS_OK:
            case ROMFS_STATUS_BAD_ID:
            default:
                break;
        }
    }

    self.statusIcon.image = [UIImage systemImageNamed:symbol];
    self.statusIcon.tintColor = tint;
    self.statusTitleLabel.text = title;
    self.statusBodyLabel.text = body;

    if (hasStatus && st.want.size > 0) {
        NSMutableArray<NSString *> *lines = [NSMutableArray array];
        NSMutableString *expected = [NSMutableString stringWithString:@"Expected: "];
        if (st.want.title[0]) [expected appendFormat:@"%s ", st.want.title];
        if (st.want.version[0]) [expected appendFormat:@"%s ", st.want.version];
        if (st.want.build[0]) [expected appendFormat:@"(build %s) · ", st.want.build];
        [expected appendString:recovery_format_bytes(st.want.size)];
        [lines addObject:expected];

        if (st.kind == ROMFS_STATUS_MISMATCHED) {
            [lines addObject:[NSString stringWithFormat:@"Found: %@ (index %016llx)",
                              recovery_format_bytes(st.got.size), (unsigned long long)st.got.index]];
        } else if (st.kind == ROMFS_STATUS_INCOMPLETE || (st.kind == ROMFS_STATUS_UNREADABLE && st.found_size > 0)) {
            [lines addObject:[NSString stringWithFormat:@"Found: %@ of %@",
                              recovery_format_bytes(st.found_size), recovery_format_bytes(st.want.size)]];
        }
        self.detailsLabel.text = [lines componentsJoinedByString:@"\n"];
        self.detailsLabel.hidden = NO;
    } else {
        self.detailsLabel.hidden = YES;
    }
}

- (void)completeRecovery {
    if (self.recovered) return;
    self.recovered = YES;
    recovery_announce(@"Game data verified. Launching.");
    if (self.onRecovered) self.onRecovered();
}

- (void)checkAgainTapped {
    if (self.importing || self.recovered) return;
    if (front_ios_boot_retry()) {
        [self completeRecovery];
        return;
    }
    [self refreshDiagnostics];
    [self setFeedbackMessage:@"No valid romfs.img found yet. Copy romfs.img into Documents or tap Import RomFS image." isError:NO];
}

- (void)checkAgainAutomatically {
    if (self.importing || self.recovered || self.presentedViewController) return;
    if (front_ios_boot_retry()) {
        [self completeRecovery];
        return;
    }
    [self refreshDiagnostics];
}

- (void)setImportingUI:(BOOL)importing title:(nullable NSString *)title detail:(nullable NSString *)detail progress:(float)progress {
    self.importing = importing;
    self.progressBox.hidden = !importing;
    self.importButton.hidden = importing || !front_ios_boot_recoverable();
    self.checkButton.hidden = importing || !front_ios_boot_recoverable();
    self.importButton.enabled = !importing;
    self.checkButton.enabled = !importing;
    if (importing) {
        self.progressTitleLabel.text = title ?: @"Importing romfs.img…";
        self.progressDetailLabel.text = detail ?: @"";
        self.progressBar.progress = progress;
        self.cancelButton.enabled = YES;
    }
}

- (void)cancelImport {
    if (!self.importing) return;
    atomic_store_explicit(&_cancelImport, 1, memory_order_release);
    self.cancelButton.enabled = NO;
    self.progressTitleLabel.text = @"Cancelling import…";
}

- (void)presentImportPicker {
    if (self.importing || self.recovered) return;
    [self setFeedbackMessage:nil isError:NO];
    UIDocumentPickerViewController *picker = [[UIDocumentPickerViewController alloc] initForOpeningContentTypes:@[UTTypeData] asCopy:NO];
    picker.delegate = self;
    picker.allowsMultipleSelection = NO;
    [self presentViewController:picker animated:YES completion:nil];
}

- (void)documentPicker:(UIDocumentPickerViewController *)controller didPickDocumentsAtURLs:(NSArray<NSURL *> *)urls {
    (void)controller;
    NSURL *url = urls.firstObject;
    if (!url || self.importing || self.recovered) return;
    [self startImportFromURL:url];
}

- (void)documentPickerWasCancelled:(UIDocumentPickerViewController *)controller {
    (void)controller;
}

- (void)finishImportFailure:(NSString *)message isError:(BOOL)isError {
    dispatch_async(dispatch_get_main_queue(), ^{
        [self setImportingUI:NO title:nil detail:nil progress:0];
        [self refreshDiagnostics];
        [self setFeedbackMessage:message isError:isError];
    });
}

- (void)startImportFromURL:(NSURL *)url {
    atomic_store_explicit(&_cancelImport, 0, memory_order_release);
    [self setFeedbackMessage:nil isError:NO];
    [self setImportingUI:YES title:@"Validating romfs.img…" detail:@"Checking file header and index" progress:0];

    NSString *doc = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES)[0];
    NSString *expectedIdPath = [NSBundle.mainBundle.resourcePath stringByAppendingPathComponent:@"romfs.id"];

    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        BOOL scoped = [url startAccessingSecurityScopedResource];
        void (^releaseScope)(void) = ^{ if (scoped) [url stopAccessingSecurityScopedResource]; };

        if (!url.isFileURL || !url.path.length) {
            releaseScope();
            [self finishImportFailure:@"The selected item is not a readable local file." isError:YES];
            return;
        }

        const char *srcPath = url.path.fileSystemRepresentation;
        romfs_id_status st;
        int rc = romfs_id_check_status(expectedIdPath.fileSystemRepresentation, srcPath, &st);
        uint64_t expectedSize = 0;

        if (rc == ROMFS_ID_OK) {
            expectedSize = st.got.size;
        } else if (rc == ROMFS_ID_NONE) {
            romfs_id got;
            if (!romfs_id_of_image(srcPath, &got)) {
                releaseScope();
                [self finishImportFailure:@"The selected file is incomplete or not a valid RomFS image." isError:YES];
                return;
            }
            expectedSize = got.size;
        } else {
            releaseScope();
            NSString *errMsg = nil;
            switch (st.kind) {
                case ROMFS_STATUS_INCOMPLETE:
                    errMsg = [NSString stringWithFormat:@"The selected file is incomplete (%@ of %@). Finish copying it and try again.",
                              recovery_format_bytes(st.found_size), recovery_format_bytes(st.want.size)];
                    break;
                case ROMFS_STATUS_MISMATCHED:
                    errMsg = [NSString stringWithFormat:@"The selected file is for a different game or update. Expected %@ (%@), found %@.",
                              st.want.version[0] ? [NSString stringWithFormat:@"%s %s", st.want.title, st.want.version] : @(st.want.title),
                              recovery_format_bytes(st.want.size), recovery_format_bytes(st.got.size)];
                    break;
                case ROMFS_STATUS_BAD_ID:
                    errMsg = @"This app's romfs.id cannot be read. Rebuild and reinstall the app.";
                    break;
                case ROMFS_STATUS_MISSING:
                    errMsg = @"The selected file could not be found.";
                    break;
                case ROMFS_STATUS_UNREADABLE:
                default:
                    errMsg = @"The selected file is not a valid RomFS image.";
                    break;
            }
            [self finishImportFailure:errMsg isError:YES];
            return;
        }

        if (atomic_load_explicit(&self->_cancelImport, memory_order_acquire)) {
            releaseScope();
            [self finishImportFailure:@"Import cancelled." isError:NO];
            return;
        }

        NSString *dstPathObj = [doc stringByAppendingPathComponent:@"romfs.img"];
        const char *dstPath = dstPathObj.fileSystemRepresentation;

        // If the player picked Documents/romfs.img directly and it already validated, skip copying over itself.
        struct stat stSrc, stDst;
        if (stat(srcPath, &stSrc) == 0 && stat(dstPath, &stDst) == 0 &&
            stSrc.st_dev == stDst.st_dev && stSrc.st_ino == stDst.st_ino) {
            NSURL *dstURL = [NSURL fileURLWithPath:dstPathObj];
            [dstURL setResourceValue:@YES forKey:NSURLIsExcludedFromBackupKey error:nil];
            releaseScope();
            dispatch_async(dispatch_get_main_queue(), ^{
                [self setImportingUI:NO title:nil detail:nil progress:1.0f];
                if (front_ios_boot_retry()) [self completeRecovery];
                else { [self refreshDiagnostics]; [self setFeedbackMessage:@"romfs.img could not be loaded." isError:YES]; }
            });
            return;
        }

        // Check available storage before writing the temporary copy into Documents.
        uint64_t avail = recovery_available_bytes(doc);
        uint64_t headroom = 16ULL << 20;
        uint64_t needed = (expectedSize <= UINT64_MAX - headroom) ? (expectedSize + headroom) : expectedSize;
        if (avail > 0 && avail < needed) {
            releaseScope();
            [self finishImportFailure:[NSString stringWithFormat:@"Not enough free storage to import romfs.img. Need %@, available %@.",
                                       recovery_format_bytes(needed), recovery_format_bytes(avail)] isError:YES];
            return;
        }

        NSString *tmpPathObj = [doc stringByAppendingPathComponent:[NSString stringWithFormat:@".romfs.img.import.%@.tmp", NSUUID.UUID.UUIDString]];
        const char *tmpPath = tmpPathObj.fileSystemRepresentation;

        int srcFd = open(srcPath, O_RDONLY);
        if (srcFd < 0) {
            int e = errno;
            releaseScope();
            [self finishImportFailure:[NSString stringWithFormat:@"Could not open the selected file (%s).", strerror(e)] isError:YES];
            return;
        }

        int dstFd = open(tmpPath, O_WRONLY | O_CREAT | O_EXCL, 0644);
        if (dstFd < 0) {
            int e = errno;
            close(srcFd);
            releaseScope();
            [self finishImportFailure:[NSString stringWithFormat:@"Could not create temporary file in Documents (%s).", strerror(e)] isError:YES];
            return;
        }

        NSURL *tmpURL = [NSURL fileURLWithPath:tmpPathObj];
        [tmpURL setResourceValue:@YES forKey:NSURLIsExcludedFromBackupKey error:nil];

        enum { COPY_BUF = 4 << 20 };
        uint8_t *buf = malloc(COPY_BUF);
        if (!buf) {
            close(srcFd); close(dstFd); unlink(tmpPath); releaseScope();
            [self finishImportFailure:@"Out of memory while importing romfs.img." isError:YES];
            return;
        }

        dispatch_async(dispatch_get_main_queue(), ^{
            self.progressTitleLabel.text = @"Importing romfs.img…";
            self.progressDetailLabel.text = [NSString stringWithFormat:@"0 bytes of %@", recovery_format_bytes(expectedSize)];
            self.progressBar.progress = 0;
        });

        uint64_t copied = 0;
        CFTimeInterval lastUpdate = CACurrentMediaTime();
        BOOL cancelled = NO;
        int copyErr = 0;

        for (;;) {
            if (atomic_load_explicit(&self->_cancelImport, memory_order_acquire)) {
                cancelled = YES;
                break;
            }
            ssize_t r = read(srcFd, buf, COPY_BUF);
            if (r < 0) {
                if (errno == EINTR) continue;
                copyErr = errno;
                break;
            }
            if (r == 0) break;

            size_t off = 0;
            while (off < (size_t)r) {
                ssize_t w = write(dstFd, buf + off, (size_t)r - off);
                if (w < 0) {
                    if (errno == EINTR) continue;
                    copyErr = errno;
                    break;
                }
                off += (size_t)w;
            }
            if (copyErr) break;
            copied += (uint64_t)r;

            CFTimeInterval now = CACurrentMediaTime();
            if (now - lastUpdate >= 0.1 || copied >= expectedSize) {
                lastUpdate = now;
                uint64_t doneBytes = copied;
                float frac = expectedSize > 0 ? (float)((double)doneBytes / (double)expectedSize) : 0.0f;
                if (frac > 1.0f) frac = 1.0f;
                dispatch_async(dispatch_get_main_queue(), ^{
                    self.progressBar.progress = frac;
                    self.progressDetailLabel.text = [NSString stringWithFormat:@"%@ of %@",
                                                     recovery_format_bytes(doneBytes), recovery_format_bytes(expectedSize)];
                });
            }
        }

        free(buf);
        close(srcFd);

        if (cancelled) {
            close(dstFd);
            unlink(tmpPath);
            releaseScope();
            [self finishImportFailure:@"Import cancelled." isError:NO];
            return;
        }

        if (copyErr || fsync(dstFd) != 0) {
            int e = copyErr ? copyErr : errno;
            close(dstFd);
            unlink(tmpPath);
            releaseScope();
            NSString *msg = (e == ENOSPC)
                ? @"Storage ran out of space while copying romfs.img. Free up space and try again."
                : [NSString stringWithFormat:@"Import failed while copying romfs.img (%s).", strerror(e)];
            [self finishImportFailure:msg isError:YES];
            return;
        }
        close(dstFd);

        // Re-verify the completed temporary copy before atomically replacing Documents/romfs.img.
        BOOL verified = NO;
        if (rc == ROMFS_ID_OK) {
            romfs_id_status checkTmp;
            verified = romfs_id_check_status(expectedIdPath.fileSystemRepresentation, tmpPath, &checkTmp) == ROMFS_ID_OK;
        } else {
            romfs_id gotTmp;
            verified = romfs_id_of_image(tmpPath, &gotTmp) != 0;
        }

        if (!verified) {
            unlink(tmpPath);
            releaseScope();
            [self finishImportFailure:@"The copied romfs.img failed verification. Please try importing again." isError:YES];
            return;
        }

        if (rename(tmpPath, dstPath) != 0) {
            int e = errno;
            unlink(tmpPath);
            releaseScope();
            [self finishImportFailure:[NSString stringWithFormat:@"Could not save romfs.img to Documents (%s).", strerror(e)] isError:YES];
            return;
        }

        NSURL *dstURL = [NSURL fileURLWithPath:dstPathObj];
        [dstURL setResourceValue:@YES forKey:NSURLIsExcludedFromBackupKey error:nil];
        releaseScope();

        fprintf(stderr, "recovery: imported Documents/romfs.img (%llu bytes)\n", (unsigned long long)copied);

        dispatch_async(dispatch_get_main_queue(), ^{
            [self setImportingUI:NO title:nil detail:nil progress:1.0f];
            if (front_ios_boot_retry()) {
                [self completeRecovery];
            } else {
                [self refreshDiagnostics];
                [self setFeedbackMessage:@"romfs.img was copied, but the app still could not load it." isError:YES];
            }
        });
    });
}

@end
