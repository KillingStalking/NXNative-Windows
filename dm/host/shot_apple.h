// Shared Apple PNG encoding, collision-free file publishing, and screenshot capture helpers
// (front_mac.m, front_ios.m, hle_album.c, nvn_mtl.m):
//   - Pure-C section compiles in both C (hle_album.c, t_album.c) and Objective-C ARC translation units
//     using only CoreFoundation, CoreGraphics, and ImageIO (no UniformTypeIdentifiers dependency).
//   - Objective-C section (#ifdef __OBJC__) shares the en_US_POSIX timestamp formatter and the
//     3-second dm_gfx_capture_next / dm_gfx_capture_cancel orchestration.
#pragma once
#include <CoreFoundation/CoreFoundation.h>
#include <CoreGraphics/CoreGraphics.h>
#include <ImageIO/ImageIO.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

typedef enum {
    DM_SHOT_PNG_OK = 0,
    DM_SHOT_PNG_ERR_DEST = -1,      // NULL/empty input, CFURL, or CGImageDestinationCreateWithURL failed
    DM_SHOT_PNG_ERR_FINALIZE = -2,  // CGImageDestinationFinalize returned false
} dm_shot_png_status;

static inline dm_shot_png_status dm_shot_write_png(const char *path, CGImageRef img) {
    if (!path || !*path || !img) {
        errno = EINVAL;
        return DM_SHOT_PNG_ERR_DEST;
    }
    errno = 0;
    CFURLRef url = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)path, (CFIndex)strlen(path), false);
    CGImageDestinationRef dst = url ? CGImageDestinationCreateWithURL(url, CFSTR("public.png"), 1, NULL) : NULL;
    if (!dst) {
        int err = errno;
        if (url) CFRelease(url);
        errno = err;
        return DM_SHOT_PNG_ERR_DEST;
    }
    CGImageDestinationAddImage(dst, img, NULL);
    bool ok = CGImageDestinationFinalize(dst);
    int err = ok ? 0 : errno;
    CFRelease(dst);
    CFRelease(url);
    if (!ok) {
        errno = err;
        return DM_SHOT_PNG_ERR_FINALIZE;
    }
    return DM_SHOT_PNG_OK;
}

enum {
    DM_SHOT_PUBLISH_EXDEV_COPY = 1u << 0,       // on EXDEV, copy tmp exclusively to dst and unlink tmp
    DM_SHOT_PUBLISH_RENAME_FALLBACK = 1u << 1,  // on ENOTSUP/EPERM/EACCES, check lstat()==ENOENT and rename(tmp, dst)
};

typedef enum {
    DM_SHOT_SUFFIX_DASH = 0,           // <dir>/<stem>.png, then <dir>/<stem>-<seq>.png
    DM_SHOT_SUFFIX_UNDERSCORE_02 = 1,  // <dir>/<stem>.png, then <dir>/<stem>_<02u>.png
} dm_shot_suffix_style;

typedef struct {
    dm_shot_suffix_style suffix_style;
    unsigned seq_start;
    unsigned seq_end;                                   // inclusive upper bound
    unsigned flags;                                     // bitmask of DM_SHOT_PUBLISH_*
    int (*link_fn)(const char *src, const char *dst);   // optional; NULL uses POSIX link()
} dm_shot_publish_opts;

static inline int dm_shot_copy_excl(const char *src, const char *dst) {
    int sfd = open(src, O_RDONLY);
    if (sfd < 0) return -1;
    struct stat st;
    mode_t mode = (!fstat(sfd, &st)) ? (mode_t)(st.st_mode & 0666) : (mode_t)0644;
    if (!mode) mode = 0644;
    int dfd = open(dst, O_WRONLY | O_CREAT | O_EXCL, mode);
    if (dfd < 0) {
        int err = errno;
        close(sfd);
        errno = err;
        return -1;
    }
    uint8_t buf[8192];
    int failed = 0, err = 0;
    for (;;) {
        ssize_t nr = read(sfd, buf, sizeof buf);
        if (nr == 0) break;
        if (nr < 0) {
            if (errno == EINTR) continue;
            err = errno;
            failed = 1;
            break;
        }
        size_t off = 0;
        while (off < (size_t)nr) {
            ssize_t nw = write(dfd, buf + off, (size_t)nr - off);
            if (nw < 0) {
                if (errno == EINTR) continue;
                err = errno;
                failed = 1;
                break;
            }
            off += (size_t)nw;
        }
        if (failed) break;
    }
    if (close(dfd) && !failed) {
        err = errno;
        failed = 1;
    }
    close(sfd);
    if (failed) {
        unlink(dst);
        errno = err;
        return -1;
    }
    return 0;
}

static inline int dm_shot_format_path(char *out, size_t cap, const char *dir, const char *stem,
                                      unsigned seq, unsigned seq_start, dm_shot_suffix_style style) {
    if (!out || !cap || !dir || !*dir || !stem || !*stem) return -1;
    size_t dlen = strlen(dir);
    while (dlen > 1 && dir[dlen - 1] == '/') dlen--;
    int root_only = (dlen == 1 && dir[0] == '/');
    int n;
    if (seq == seq_start) {
        n = root_only ? snprintf(out, cap, "/%s.png", stem)
                      : snprintf(out, cap, "%.*s/%s.png", (int)dlen, dir, stem);
    } else if (style == DM_SHOT_SUFFIX_UNDERSCORE_02) {
        n = root_only ? snprintf(out, cap, "/%s_%02u.png", stem, seq)
                      : snprintf(out, cap, "%.*s/%s_%02u.png", (int)dlen, dir, stem, seq);
    } else {
        n = root_only ? snprintf(out, cap, "/%s-%u.png", stem, seq)
                      : snprintf(out, cap, "%.*s/%s-%u.png", (int)dlen, dir, stem, seq);
    }
    return (n < 0 || (size_t)n >= cap) ? -1 : 0;
}

// Publish tmp into dir under <stem>.png (or collision suffix within [seq_start, seq_end]).
// On success: removes tmp (via unlink or rename), writes the destination path to final_path, and returns 0.
// If unlink_err is non-NULL, receives any unlink(tmp) errno after a successful link/copy (0 otherwise).
// On failure: leaves tmp in place, sets errno, and returns -1.
static inline int dm_shot_publish_unique(const char *tmp, const char *dir, const char *stem,
                                         const dm_shot_publish_opts *opts, char *final_path, size_t cap,
                                         int *unlink_err) {
    if (unlink_err) *unlink_err = 0;
    if (!tmp || !*tmp || !dir || !*dir || !stem || !*stem || !opts || !final_path || !cap ||
        opts->seq_start > opts->seq_end) {
        errno = EINVAL;
        return -1;
    }
    int (*do_link)(const char *, const char *) = opts->link_fn ? opts->link_fn : link;
    int published = 0, last_err = EEXIST;
    for (unsigned seq = opts->seq_start; ; seq++) {
        if (dm_shot_format_path(final_path, cap, dir, stem, seq, opts->seq_start, opts->suffix_style) != 0) {
            last_err = ENAMETOOLONG;
            break;
        }
        if (do_link(tmp, final_path) == 0) {
            if (unlink(tmp) && unlink_err) *unlink_err = errno;
            published = 1;
            break;
        }
        int err = errno;
        if (err == EEXIST) {
            if (seq == opts->seq_end) break;
            continue;
        }
        if ((opts->flags & DM_SHOT_PUBLISH_EXDEV_COPY) && err == EXDEV) {
            if (dm_shot_copy_excl(tmp, final_path) == 0) {
                if (unlink(tmp) && unlink_err) *unlink_err = errno;
                published = 1;
                break;
            }
            if (errno == EEXIST) {
                if (seq == opts->seq_end) break;
                continue;
            }
            last_err = errno;
            break;
        }
        if ((opts->flags & DM_SHOT_PUBLISH_RENAME_FALLBACK) && (err == ENOTSUP || err == EPERM || err == EACCES)) {
            struct stat st;
            if (!lstat(final_path, &st)) {
                if (seq == opts->seq_end) break;
                continue;
            }
            if (errno != ENOENT) {
                last_err = errno;
                break;
            }
            if (!rename(tmp, final_path)) {
                published = 1;
                break;
            }
            last_err = errno;
            break;
        }
        last_err = err;
        break;
    }
    if (!published) {
        errno = last_err;
        return -1;
    }
    return 0;
}

#ifdef __OBJC__
#import <Foundation/Foundation.h>
#import <dispatch/dispatch.h>

#define DM_SHOT_CAPTURE_TIMEOUT_NS ((int64_t)(3.0 * NSEC_PER_SEC))

typedef uint64_t (*dm_shot_capture_next_fn)(void (*cb)(void *cgimage, void *ctx), void *ctx);
typedef void (*dm_shot_capture_cancel_fn)(uint64_t id);

static inline NSString *dm_shot_timestamp_for_date(NSDate *date) {
    NSDateFormatter *df = [NSDateFormatter new];
    df.dateFormat = @"yyyy-MM-dd 'at' HH.mm.ss";
    df.locale = [NSLocale localeWithLocaleIdentifier:@"en_US_POSIX"];
    return [df stringFromDate:date ?: NSDate.date];
}

static inline NSString *dm_shot_timestamp(void) {
    return dm_shot_timestamp_for_date(NSDate.date);
}

static inline void dm_shot_capture_handle(void *cgimage, uint64_t seq, const uint64_t *cur_seq,
                                          void (*on_image)(CGImageRef), void (*on_fail)(void)) {
    if (!cgimage) {
        dispatch_async(dispatch_get_main_queue(), ^{
            if (cur_seq && seq == *cur_seq && on_fail) on_fail();
        });
        return;
    }
    CGImageRef img = CGImageRetain((CGImageRef)cgimage);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        if (on_image) on_image(img);
        CGImageRelease(img);
    });
}

static inline uint64_t dm_shot_capture_begin_timeout(dm_shot_capture_next_fn capture_next,
                                                     dm_shot_capture_cancel_fn capture_cancel,
                                                     void (*cb)(void *cgimage, void *ctx), void *ctx,
                                                     int64_t timeout_ns, dispatch_queue_t cancel_queue) {
    if (!capture_next) return 0;
    uint64_t cap = capture_next(cb, ctx);
    if (cap && capture_cancel) {
        dispatch_queue_t q = cancel_queue ?: dispatch_get_main_queue();
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, timeout_ns), q, ^{
            capture_cancel(cap);
        });
    }
    return cap;
}

static inline uint64_t dm_shot_capture_begin(dm_shot_capture_next_fn capture_next,
                                             dm_shot_capture_cancel_fn capture_cancel,
                                             void (*cb)(void *cgimage, void *ctx), void *ctx) {
    return dm_shot_capture_begin_timeout(capture_next, capture_cancel, cb, ctx,
                                         DM_SHOT_CAPTURE_TIMEOUT_NS, dispatch_get_main_queue());
}
#endif
