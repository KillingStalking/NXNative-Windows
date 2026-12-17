// Shared Apple PNG encoding, collision-free file publishing, timestamp, and capture timeout tests (../shot_apple.h).
#import "../shot_apple.h"
#include <dirent.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int checks, fails;
#define CHECK(c, msg) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: %s (line %d)\n", msg, __LINE__); } } while (0)

static void rm_tree(const char *path) {
    DIR *d = opendir(path);
    if (!d) { unlink(path); return; }
    struct dirent *de;
    while ((de = readdir(d))) {
        if (!strcmp(de->d_name, ".") || !strcmp(de->d_name, "..")) continue;
        char sub[PATH_MAX];
        if ((size_t)snprintf(sub, sizeof sub, "%s/%s", path, de->d_name) < sizeof sub) rm_tree(sub);
    }
    closedir(d);
    rmdir(path);
}

static int write_text_file(const char *path, const char *text) {
    FILE *fp = fopen(path, "wb");
    if (!fp) return -1;
    size_t n = strlen(text);
    int ok = fwrite(text, 1, n, fp) == n && fclose(fp) == 0;
    return ok ? 0 : -1;
}

static int file_has_text(const char *path, const char *want) {
    FILE *fp = fopen(path, "rb");
    if (!fp) return 0;
    char buf[128];
    size_t n = fread(buf, 1, sizeof buf - 1, fp);
    fclose(fp);
    buf[n] = 0;
    return strcmp(buf, want) == 0;
}

static int link_fail_exdev(const char *src, const char *dst) { (void)src; (void)dst; errno = EXDEV; return -1; }
static int link_fail_enotsup(const char *src, const char *dst) { (void)src; (void)dst; errno = ENOTSUP; return -1; }
static int link_fail_eperm(const char *src, const char *dst) { (void)src; (void)dst; errno = EPERM; return -1; }
static int link_fail_eacces(const char *src, const char *dst) { (void)src; (void)dst; errno = EACCES; return -1; }

static CGImageRef make_test_image(void) {
    uint8_t px[4 * 4 * 4];
    memset(px, 0, sizeof px);
    // Top-left red, top-right green, bottom-left blue, bottom-right yellow
    px[(0 * 4 + 0) * 4 + 0] = 255; px[(0 * 4 + 0) * 4 + 3] = 255;
    px[(0 * 4 + 3) * 4 + 1] = 255; px[(0 * 4 + 3) * 4 + 3] = 255;
    px[(3 * 4 + 0) * 4 + 2] = 255; px[(3 * 4 + 0) * 4 + 3] = 255;
    px[(3 * 4 + 3) * 4 + 0] = 255; px[(3 * 4 + 3) * 4 + 1] = 255; px[(3 * 4 + 3) * 4 + 3] = 255;
    CGColorSpaceRef cs = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGContextRef ctx = cs ? CGBitmapContextCreate(px, 4, 4, 8, 16, cs,
                                                  (CGBitmapInfo)kCGImageAlphaNoneSkipLast | (CGBitmapInfo)kCGBitmapByteOrderDefault) : NULL;
    CGImageRef img = ctx ? CGBitmapContextCreateImage(ctx) : NULL;
    if (ctx) CGContextRelease(ctx);
    if (cs) CGColorSpaceRelease(cs);
    return img;
}

static int decode_png_size(const char *path, size_t *out_w, size_t *out_h) {
    CFURLRef url = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)path, (CFIndex)strlen(path), false);
    CGImageSourceRef src = url ? CGImageSourceCreateWithURL(url, NULL) : NULL;
    CGImageRef img = src ? CGImageSourceCreateImageAtIndex(src, 0, NULL) : NULL;
    int ok = 0;
    if (img) {
        *out_w = CGImageGetWidth(img);
        *out_h = CGImageGetHeight(img);
        ok = 1;
        CGImageRelease(img);
    }
    if (src) CFRelease(src);
    if (url) CFRelease(url);
    return ok;
}

static _Atomic uint64_t g_cancel_id;
static _Atomic int g_cancel_count;
static dispatch_semaphore_t g_cancel_sem;
static uint64_t g_cap_ret;

static uint64_t mock_capture_next(void (*cb)(void *cgimage, void *ctx), void *ctx) {
    (void)cb; (void)ctx;
    return g_cap_ret;
}

static void mock_capture_cancel(uint64_t id) {
    atomic_store(&g_cancel_id, id);
    atomic_fetch_add(&g_cancel_count, 1);
    if (g_cancel_sem) dispatch_semaphore_signal(g_cancel_sem);
}

static uint64_t g_test_seq;
static int g_fail_called;
static dispatch_semaphore_t g_img_sem;
static _Atomic size_t g_img_w;
static _Atomic size_t g_img_h;

static void mock_on_fail(void) { g_fail_called++; }

static void mock_on_image(CGImageRef img) {
    atomic_store(&g_img_w, CGImageGetWidth(img));
    atomic_store(&g_img_h, CGImageGetHeight(img));
    if (g_img_sem) dispatch_semaphore_signal(g_img_sem);
}

static void pump_main_queue(void) {
    __block int drained = 0;
    dispatch_async(dispatch_get_main_queue(), ^{ drained = 1; });
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:1.0];
    while (!drained && [deadline timeIntervalSinceNow] > 0) {
        [[NSRunLoop mainRunLoop] runMode:NSDefaultRunLoopMode beforeDate:[NSDate dateWithTimeIntervalSinceNow:0.005]];
    }
}

int main(void) {
    @autoreleasepool {
        const char *base_tmp = getenv("TMPDIR");
        if (!base_tmp || !*base_tmp) base_tmp = "/tmp";
        char root[PATH_MAX];
        snprintf(root, sizeof root, "%s/t_shot_apple_XXXXXX", base_tmp);
        CHECK(mkdtemp(root) != NULL, "created temp test root");

        // 1. PNG encoding and error reporting
        CGImageRef img = make_test_image();
        CHECK(img != NULL, "created 4x4 test CGImage");
        char png_path[PATH_MAX];
        snprintf(png_path, sizeof png_path, "%s/out.png", root);
        CHECK(dm_shot_write_png(png_path, img) == DM_SHOT_PNG_OK, "dm_shot_write_png succeeds");
        size_t dec_w = 0, dec_h = 0;
        CHECK(decode_png_size(png_path, &dec_w, &dec_h) && dec_w == 4 && dec_h == 4, "decoded PNG dimensions match 4x4");

        errno = 0;
        CHECK(dm_shot_write_png(NULL, img) == DM_SHOT_PNG_ERR_DEST && errno == EINVAL, "NULL path returns ERR_DEST with EINVAL");
        errno = 0;
        CHECK(dm_shot_write_png("", img) == DM_SHOT_PNG_ERR_DEST && errno == EINVAL, "empty path returns ERR_DEST with EINVAL");
        errno = 0;
        CHECK(dm_shot_write_png(png_path, NULL) == DM_SHOT_PNG_ERR_DEST && errno == EINVAL, "NULL image returns ERR_DEST with EINVAL");

        char missing_path[PATH_MAX];
        snprintf(missing_path, sizeof missing_path, "%s/no_such_dir/out.png", root);
        CHECK(dm_shot_write_png(missing_path, img) == DM_SHOT_PNG_ERR_DEST, "missing directory returns ERR_DEST");

        // 2. Dash suffix collision publishing (front_mac / front_ios policy: 1..N)
        char dash_dir[PATH_MAX], tmp[PATH_MAX], out[PATH_MAX], want[PATH_MAX];
        snprintf(dash_dir, sizeof dash_dir, "%s/dash", root);
        CHECK(mkdir(dash_dir, 0755) == 0, "created dash dir");
        dm_shot_publish_opts dash_opts = {
            .suffix_style = DM_SHOT_SUFFIX_DASH,
            .seq_start = 1,
            .seq_end = 3,
            .flags = 0,
        };
        snprintf(tmp, sizeof tmp, "%s/.tmp1", dash_dir);
        CHECK(write_text_file(tmp, "one") == 0, "wrote tmp1");
        CHECK(dm_shot_publish_unique(tmp, dash_dir, "2026-12-16 at 15.10.29", &dash_opts, out, sizeof out, NULL) == 0, "dash publish #1");
        snprintf(want, sizeof want, "%s/2026-12-16 at 15.10.29.png", dash_dir);
        CHECK(strcmp(out, want) == 0 && file_has_text(out, "one") && access(tmp, F_OK) != 0, "dash #1 path, content, and tmp cleanup");

        snprintf(tmp, sizeof tmp, "%s/.tmp2", dash_dir);
        CHECK(write_text_file(tmp, "two") == 0, "wrote tmp2");
        CHECK(dm_shot_publish_unique(tmp, dash_dir, "2026-12-16 at 15.10.29", &dash_opts, out, sizeof out, NULL) == 0, "dash publish #2");
        snprintf(want, sizeof want, "%s/2026-12-16 at 15.10.29-2.png", dash_dir);
        CHECK(strcmp(out, want) == 0 && file_has_text(out, "two") && access(tmp, F_OK) != 0, "dash #2 suffix -2");

        snprintf(tmp, sizeof tmp, "%s/.tmp3", dash_dir);
        CHECK(write_text_file(tmp, "three") == 0, "wrote tmp3");
        CHECK(dm_shot_publish_unique(tmp, dash_dir, "2026-12-16 at 15.10.29", &dash_opts, out, sizeof out, NULL) == 0, "dash publish #3");
        snprintf(want, sizeof want, "%s/2026-12-16 at 15.10.29-3.png", dash_dir);
        CHECK(strcmp(out, want) == 0 && file_has_text(out, "three"), "dash #3 suffix -3");

        snprintf(tmp, sizeof tmp, "%s/.tmp4", dash_dir);
        CHECK(write_text_file(tmp, "four") == 0, "wrote tmp4");
        errno = 0;
        CHECK(dm_shot_publish_unique(tmp, dash_dir, "2026-12-16 at 15.10.29", &dash_opts, out, sizeof out, NULL) == -1 && errno == EEXIST,
              "dash exhaustion fails with EEXIST");
        CHECK(access(tmp, F_OK) == 0, "failed publish leaves tmp in place for caller cleanup");
        unlink(tmp);

        // 3. Underscore-02 suffix collision publishing (hle_album policy: 0..N)
        char alb_dir[PATH_MAX], alb_dir_slash[PATH_MAX];
        snprintf(alb_dir, sizeof alb_dir, "%s/album", root);
        snprintf(alb_dir_slash, sizeof alb_dir_slash, "%s///", alb_dir);
        CHECK(mkdir(alb_dir, 0755) == 0, "created album dir");
        dm_shot_publish_opts alb_opts = {
            .suffix_style = DM_SHOT_SUFFIX_UNDERSCORE_02,
            .seq_start = 0,
            .seq_end = 2,
            .flags = 0,
        };
        snprintf(tmp, sizeof tmp, "%s/.a0", alb_dir);
        CHECK(write_text_file(tmp, "a0") == 0, "wrote a0");
        CHECK(dm_shot_publish_unique(tmp, alb_dir_slash, "20261216_151029_0100", &alb_opts, out, sizeof out, NULL) == 0, "album publish #0");
        snprintf(want, sizeof want, "%s/20261216_151029_0100.png", alb_dir);
        CHECK(strcmp(out, want) == 0 && file_has_text(out, "a0"), "album #0 trims trailing slashes");

        snprintf(tmp, sizeof tmp, "%s/.a1", alb_dir);
        CHECK(write_text_file(tmp, "a1") == 0, "wrote a1");
        CHECK(dm_shot_publish_unique(tmp, alb_dir, "20261216_151029_0100", &alb_opts, out, sizeof out, NULL) == 0, "album publish #1");
        snprintf(want, sizeof want, "%s/20261216_151029_0100_01.png", alb_dir);
        CHECK(strcmp(out, want) == 0 && file_has_text(out, "a1"), "album #1 suffix _01");

        // 4. EXDEV copy fallback (off on macOS, on for iOS Files fallback)
        char exdev_dir[PATH_MAX];
        snprintf(exdev_dir, sizeof exdev_dir, "%s/exdev", root);
        CHECK(mkdir(exdev_dir, 0755) == 0, "created exdev dir");
        dm_shot_publish_opts exdev_off = {
            .suffix_style = DM_SHOT_SUFFIX_DASH,
            .seq_start = 1,
            .seq_end = 5,
            .flags = 0,
            .link_fn = link_fail_exdev,
        };
        snprintf(tmp, sizeof tmp, "%s/.ex0", exdev_dir);
        CHECK(write_text_file(tmp, "exdev-body") == 0, "wrote ex0");
        errno = 0;
        CHECK(dm_shot_publish_unique(tmp, exdev_dir, "exdev", &exdev_off, out, sizeof out, NULL) == -1 && errno == EXDEV,
              "EXDEV without flag fails with EXDEV");
        CHECK(access(tmp, F_OK) == 0, "EXDEV failure preserves tmp");

        dm_shot_publish_opts exdev_on = exdev_off;
        exdev_on.flags = DM_SHOT_PUBLISH_EXDEV_COPY;
        CHECK(dm_shot_publish_unique(tmp, exdev_dir, "exdev", &exdev_on, out, sizeof out, NULL) == 0, "EXDEV with flag copies #1");
        snprintf(want, sizeof want, "%s/exdev.png", exdev_dir);
        CHECK(strcmp(out, want) == 0 && file_has_text(out, "exdev-body") && access(tmp, F_OK) != 0, "EXDEV #1 content and tmp removal");

        snprintf(tmp, sizeof tmp, "%s/.ex1", exdev_dir);
        CHECK(write_text_file(tmp, "exdev-second") == 0, "wrote ex1");
        CHECK(dm_shot_publish_unique(tmp, exdev_dir, "exdev", &exdev_on, out, sizeof out, NULL) == 0, "EXDEV with flag skips existing");
        snprintf(want, sizeof want, "%s/exdev-2.png", exdev_dir);
        CHECK(strcmp(out, want) == 0 && file_has_text(out, "exdev-second") && access(tmp, F_OK) != 0, "EXDEV #2 suffix -2");

        // 5. ENOTSUP / EPERM / EACCES rename fallback (hle_album policy)
        char ren_dir[PATH_MAX];
        snprintf(ren_dir, sizeof ren_dir, "%s/rename", root);
        CHECK(mkdir(ren_dir, 0755) == 0, "created rename dir");
        dm_shot_publish_opts ren_opts = {
            .suffix_style = DM_SHOT_SUFFIX_UNDERSCORE_02,
            .seq_start = 0,
            .seq_end = 5,
            .flags = 0,
            .link_fn = link_fail_enotsup,
        };
        snprintf(tmp, sizeof tmp, "%s/.r0", ren_dir);
        CHECK(write_text_file(tmp, "r0") == 0, "wrote r0");
        errno = 0;
        CHECK(dm_shot_publish_unique(tmp, ren_dir, "ren", &ren_opts, out, sizeof out, NULL) == -1 && errno == ENOTSUP,
              "ENOTSUP without flag fails with ENOTSUP");

        ren_opts.flags = DM_SHOT_PUBLISH_RENAME_FALLBACK;
        CHECK(dm_shot_publish_unique(tmp, ren_dir, "ren", &ren_opts, out, sizeof out, NULL) == 0, "ENOTSUP rename fallback #0");
        snprintf(want, sizeof want, "%s/ren.png", ren_dir);
        CHECK(strcmp(out, want) == 0 && file_has_text(out, "r0") && access(tmp, F_OK) != 0, "ENOTSUP moved tmp to ren.png");

        ren_opts.link_fn = link_fail_eperm;
        snprintf(tmp, sizeof tmp, "%s/.r1", ren_dir);
        CHECK(write_text_file(tmp, "r1") == 0, "wrote r1");
        CHECK(dm_shot_publish_unique(tmp, ren_dir, "ren", &ren_opts, out, sizeof out, NULL) == 0, "EPERM rename fallback #1");
        snprintf(want, sizeof want, "%s/ren_01.png", ren_dir);
        CHECK(strcmp(out, want) == 0 && file_has_text(out, "r1"), "EPERM skipped existing and moved to ren_01.png");

        ren_opts.link_fn = link_fail_eacces;
        snprintf(tmp, sizeof tmp, "%s/.r2", ren_dir);
        CHECK(write_text_file(tmp, "r2") == 0, "wrote r2");
        CHECK(dm_shot_publish_unique(tmp, ren_dir, "ren", &ren_opts, out, sizeof out, NULL) == 0, "EACCES rename fallback #2");
        snprintf(want, sizeof want, "%s/ren_02.png", ren_dir);
        CHECK(strcmp(out, want) == 0 && file_has_text(out, "r2"), "EACCES skipped existing and moved to ren_02.png");

        // 6. Buffer too small -> ENAMETOOLONG
        char tiny[8];
        snprintf(tmp, sizeof tmp, "%s/.tiny", ren_dir);
        CHECK(write_text_file(tmp, "tiny") == 0, "wrote tiny");
        errno = 0;
        CHECK(dm_shot_publish_unique(tmp, ren_dir, "ren", &alb_opts, tiny, sizeof tiny, NULL) == -1 && errno == ENAMETOOLONG,
              "small buffer returns ENAMETOOLONG");
        unlink(tmp);

        // 7. Timestamp format (yyyy-MM-dd 'at' HH.mm.ss, en_US_POSIX)
        NSString *ts = dm_shot_timestamp();
        CHECK(ts.length == 22, "timestamp length is 22");
        CHECK(ts.length == 22 &&
              [ts characterAtIndex:4] == '-' && [ts characterAtIndex:7] == '-' &&
              [[ts substringWithRange:NSMakeRange(10, 4)] isEqualToString:@" at "] &&
              [ts characterAtIndex:16] == '.' && [ts characterAtIndex:19] == '.',
              "timestamp matches yyyy-MM-dd 'at' HH.mm.ss");
        NSString *epoch_ts = dm_shot_timestamp_for_date([NSDate dateWithTimeIntervalSince1970:0]);
        CHECK(epoch_ts.length == 22 && [epoch_ts containsString:@" at "], "dm_shot_timestamp_for_date formats explicit NSDate");

        // 8. Capture timeout cancellation
        dispatch_queue_t bg = dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0);
        g_cancel_sem = dispatch_semaphore_create(0);
        atomic_store(&g_cancel_id, 0);
        atomic_store(&g_cancel_count, 0);
        g_cap_ret = 42;
        uint64_t cap = dm_shot_capture_begin_timeout(mock_capture_next, mock_capture_cancel, NULL, NULL,
                                                     (int64_t)(20 * NSEC_PER_MSEC), bg);
        CHECK(cap == 42, "capture_begin returns capture id");
        long waited = dispatch_semaphore_wait(g_cancel_sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2 * NSEC_PER_SEC)));
        CHECK(waited == 0 && atomic_load(&g_cancel_id) == 42 && atomic_load(&g_cancel_count) == 1,
              "capture timeout invokes capture_cancel with matching id");

        atomic_store(&g_cancel_count, 0);
        g_cap_ret = 0;
        cap = dm_shot_capture_begin_timeout(mock_capture_next, mock_capture_cancel, NULL, NULL,
                                            (int64_t)(20 * NSEC_PER_MSEC), bg);
        CHECK(cap == 0, "capture_begin returns 0 when capture_next returns 0");
        usleep(50000);
        CHECK(atomic_load(&g_cancel_count) == 0, "capture_cancel is not scheduled when cap == 0");

        // 9. Capture callback handling (sequence-guarded failure + async image handoff)
        g_test_seq = 7;
        g_fail_called = 0;
        dm_shot_capture_handle(NULL, 6, &g_test_seq, mock_on_image, mock_on_fail);
        pump_main_queue();
        CHECK(g_fail_called == 0, "stale NULL capture does not invoke on_fail");

        dm_shot_capture_handle(NULL, 7, &g_test_seq, mock_on_image, mock_on_fail);
        pump_main_queue();
        CHECK(g_fail_called == 1, "current NULL capture invokes on_fail on main queue");

        g_img_sem = dispatch_semaphore_create(0);
        atomic_store(&g_img_w, 0);
        atomic_store(&g_img_h, 0);
        dm_shot_capture_handle((void *)img, 7, &g_test_seq, mock_on_image, mock_on_fail);
        waited = dispatch_semaphore_wait(g_img_sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(2 * NSEC_PER_SEC)));
        CHECK(waited == 0 && atomic_load(&g_img_w) == 4 && atomic_load(&g_img_h) == 4,
              "valid capture retains and dispatches image to on_image");

        CGImageRelease(img);
        rm_tree(root);
        printf("shot_apple: %d checks, %d failed\n", checks, fails);
        return fails != 0;
    }
}
