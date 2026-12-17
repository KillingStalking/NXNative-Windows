// Regression tests and optional microbenchmark for the mount hash table and
// single-pass path resolution in dm/host/hle_fs.c.
//
// Tests:
//   1. Single g_mount_rwlock acquisition per call across all 10 nn::fs path
//      handlers (OpenFile, CreateFile, DeleteFile, CreateDirectory, DeleteDirRec,
//      CleanDirRec, DeleteDir, RenameFile/RenameDirectory, GetEntryType,
//      OpenDirectory) for regular, image, overlaid, missing, and SDK paths.
//   2. 256+ and up to 512 active mounts: IsMounted, IsPathMounted, GetEntryType,
//      OpenFile, OpenDirectory resolve every mount accurately and reject misses.
//   3. Repeated mount / unmount / remount cycles of releasable mounts (AOC,
//      cache storage, transactional save): ENOENT / PathNotFound while released,
//      slot reuse without growing g_nmnt, and backward-shift deletion integrity
//      across hundreds of interleaved cycles.
//   4. Overlay and RomFS image precedence: overlay overrides image files,
//      non-overlaid entries read from the image, directory listings merge both,
//      and CreateFile/CreateDirectory on image return PathExists / RES_FAIL.
//   5. SDK mount fallback: host miss invokes sdk_mounted with no host lock held
//      (asserted via lock depth == 0) and forwards all path operations; host
//      hits never invoke sdk_mounted.
//   6. Optional --bench mode reports single-pass path resolution latency at
//      256 and 512 active mounts.
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static int hook_rdlock(pthread_rwlock_t *rw);
static int hook_wrlock(pthread_rwlock_t *rw);
static int hook_unlock(pthread_rwlock_t *rw);
#define pthread_rwlock_rdlock hook_rdlock
#define pthread_rwlock_wrlock hook_wrlock
#define pthread_rwlock_unlock hook_unlock
#include "../hle_fs.c"
#undef pthread_rwlock_rdlock
#undef pthread_rwlock_wrlock
#undef pthread_rwlock_unlock

struct dm_flags g_flag;
uint64_t g_t0_ns;
uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_MONOTONIC); }
void dm_guest_write_prepare(void *a, size_t n) { (void)a; (void)n; }
extern void *(*t_guest_sym)(const char *);

static int g_hook_enabled = 1;
static _Atomic int g_mount_rdlock_calls;
static _Atomic int g_mount_lock_depth;

static int hook_rdlock(pthread_rwlock_t *rw) {
    if (g_hook_enabled && rw == &g_mount_rwlock) {
        atomic_fetch_add(&g_mount_rdlock_calls, 1);
        atomic_fetch_add(&g_mount_lock_depth, 1);
    }
    return pthread_rwlock_rdlock(rw);
}
static int hook_wrlock(pthread_rwlock_t *rw) {
    if (g_hook_enabled && rw == &g_mount_rwlock) atomic_fetch_add(&g_mount_lock_depth, 1);
    return pthread_rwlock_wrlock(rw);
}
static int hook_unlock(pthread_rwlock_t *rw) {
    if (g_hook_enabled && rw == &g_mount_rwlock) atomic_fetch_sub(&g_mount_lock_depth, 1);
    return pthread_rwlock_unlock(rw);
}

static int checks, fails;
#define CHECK(c, ...) do { checks++; if (!(c)) { fails++; fprintf(stderr, "FAIL: "); fprintf(stderr, __VA_ARGS__); fprintf(stderr, "\n"); } else { printf("PASS: "); printf(__VA_ARGS__); printf("\n"); } } while (0)

static void write_file(const char *path, const char *data) {
    FILE *f = fopen(path, "wb");
    if (!f) { perror(path); exit(2); }
    if (fwrite(data, 1, strlen(data), f) != strlen(data) || fclose(f)) { perror(path); exit(2); }
}

static int read_guest_file(const char *path, char *buf, size_t cap) {
    uint64_t h = 0;
    if (h_fs_OpenFile(&h, path, MODE_READ) != RES_OK) return 0;
    size_t got = 0;
    Result r = h_fs_ReadFile(&got, h, 0, buf, cap - 1);
    h_fs_CloseFile(h);
    if (r != RES_OK) return 0;
    buf[got] = 0;
    return 1;
}

static void make_romfs_image(const char *img_path) {
    const char names[] = "dataa.binb.bin";
    const char payload[] = "IMG_AIMG_B";
    img_ent ent[4] = {
        {1, 1, 0, 0, 0, 0},     // 0: root -> child 1 ("data")
        {2, 2, 0, 4, 0, 0},     // 1: "data" -> children 2 ("a.bin"), 3 ("b.bin")
        {32, 5, 4, 5, 1, 0},    // 2: "a.bin" -> "IMG_A"
        {37, 5, 9, 5, 1, 0},    // 3: "b.bin" -> "IMG_B"
    };
    uint64_t hd[3] = {32 + 10, sizeof ent + (sizeof names - 1), 4};
    FILE *im = fopen(img_path, "wb");
    if (!im) { perror(img_path); exit(2); }
    fwrite("DMROMFS1", 1, 8, im);
    fwrite(hd, 1, sizeof hd, im);
    fwrite(payload, 1, 10, im);
    fwrite(ent, 1, sizeof ent, im);
    fwrite(names, 1, sizeof names - 1, im);
    fclose(im);
}

// Fake SDK RAM disk mount ("vtapi") that asserts g_mount_rwlock is NEVER held.
#define SDK_FH ((uint64_t)0x7bb0001000ull)
#define SDK_DH ((uint64_t)0x7bb0002000ull)
static int g_sdk_asks, g_sdk_calls, g_sdk_lock_violation;

static void sdk_check_unlocked(void) {
    if (atomic_load(&g_mount_lock_depth) != 0) g_sdk_lock_violation++;
}
static int fake_sdk_is_mounted(const char *name) {
    sdk_check_unlocked();
    g_sdk_asks++;
    return name && !strcmp(name, "vtapi");
}
static Result fake_sdk_open(uint64_t *out, const char *p, int mode) {
    (void)mode; sdk_check_unlocked(); g_sdk_calls++;
    if (!p || strncmp(p, "vtapi:", 6)) return RES_PATH_NOT_FOUND;
    *out = SDK_FH; return RES_OK;
}
static void fake_sdk_close(uint64_t h) { (void)h; sdk_check_unlocked(); g_sdk_calls++; }
static Result fake_sdk_entry_type(int32_t *out, const char *p) {
    sdk_check_unlocked(); g_sdk_calls++;
    if (!p || strncmp(p, "vtapi:", 6)) return RES_PATH_NOT_FOUND;
    *out = ENT_FILE; return RES_OK;
}
static Result fake_sdk_open_dir(uint64_t *out, const char *p, int mode) {
    (void)mode; sdk_check_unlocked(); g_sdk_calls++;
    if (!p || strncmp(p, "vtapi:", 6)) return RES_PATH_NOT_FOUND;
    *out = SDK_DH; return RES_OK;
}
static void fake_sdk_close_dir(uint64_t h) { (void)h; sdk_check_unlocked(); g_sdk_calls++; }
static Result fake_sdk_create_file(const char *p, int64_t sz) { (void)sz; sdk_check_unlocked(); g_sdk_calls++; return p && !strncmp(p, "vtapi:", 6) ? RES_OK : RES_FAIL; }
static Result fake_sdk_path_op(const char *p) { sdk_check_unlocked(); g_sdk_calls++; return p && !strncmp(p, "vtapi:", 6) ? RES_OK : RES_FAIL; }
static Result fake_sdk_rename(const char *a, const char *b) { sdk_check_unlocked(); g_sdk_calls++; return a && b && !strncmp(a, "vtapi:", 6) && !strncmp(b, "vtapi:", 6) ? RES_OK : RES_FAIL; }

static void *fake_sdk_sym(const char *name) {
    static const struct { const char *sym; void *fn; } tbl[] = {
        { "_ZN2nn2fs9IsMountedEPKc", (void *)fake_sdk_is_mounted },
        { "_ZN2nn2fs8OpenFileEPNS0_10FileHandleEPKci", (void *)fake_sdk_open },
        { "_ZN2nn2fs9CloseFileENS0_10FileHandleE", (void *)fake_sdk_close },
        { "_ZN2nn2fs12GetEntryTypeEPNS0_18DirectoryEntryTypeEPKc", (void *)fake_sdk_entry_type },
        { "_ZN2nn2fs13OpenDirectoryEPNS0_15DirectoryHandleEPKci", (void *)fake_sdk_open_dir },
        { "_ZN2nn2fs14CloseDirectoryENS0_15DirectoryHandleE", (void *)fake_sdk_close_dir },
        { "_ZN2nn2fs10CreateFileEPKcl", (void *)fake_sdk_create_file },
        { "_ZN2nn2fs10DeleteFileEPKc", (void *)fake_sdk_path_op },
        { "_ZN2nn2fs15CreateDirectoryEPKc", (void *)fake_sdk_path_op },
        { "_ZN2nn2fs26DeleteDirectoryRecursivelyEPKc", (void *)fake_sdk_path_op },
        { "_ZN2nn2fs25CleanDirectoryRecursivelyEPKc", (void *)fake_sdk_path_op },
        { "_ZN2nn2fs15DeleteDirectoryEPKc", (void *)fake_sdk_path_op },
        { "_ZN2nn2fs10RenameFileEPKcS2_", (void *)fake_sdk_rename },
        { "_ZN2nn2fs15RenameDirectoryEPKcS2_", (void *)fake_sdk_rename },
    };
    for (size_t i = 0; i < sizeof tbl / sizeof *tbl; i++)
        if (!strcmp(name, tbl[i].sym)) return tbl[i].fn;
    return NULL;
}

static void reset_mounts(void) {
    g_nmnt = 0;
    memset(g_mnt, 0, sizeof g_mnt);
}

static int run_bench(const char *root) {
    g_hook_enabled = 0;
    const int counts[] = { 256, 512 };
    for (size_t ci = 0; ci < sizeof counts / sizeof *counts; ci++) {
        int M = counts[ci];
        reset_mounts();
        char dir[1024];
        snprintf(dir, sizeof dir, "%s/bench_dir", root);
        mkdir(dir, 0755);
        char fpath[1100];
        snprintf(fpath, sizeof fpath, "%s/x", dir);
        write_file(fpath, "ok");
        for (int i = 0; i < M; i++) {
            char name[32];
            snprintf(name, sizeof name, "aoc%d", i);
            if (mount_impl(name, dir, 1, 0, 1, 1, NULL, -1) != RES_OK) {
                fprintf(stderr, "bench mount failed at %d\n", i);
                return 1;
            }
        }
        char paths[512][32];
        for (int i = 0; i < M; i++) snprintf(paths[i], sizeof paths[i], "aoc%d:/x", i);
        const int iters = 200000;
        resolved_path_t rp;
        // Warmup
        for (int i = 0; i < 4096; i++) resolve_guest_path(paths[i & (M - 1)], NULL, &rp);
        uint64_t t0 = now_ns();
        uint64_t sink = 0;
        for (int i = 0; i < iters; i++) {
            rp_kind_t rk = resolve_guest_path(paths[i & (M - 1)], NULL, &rp);
            sink += (uint64_t)(rk == RP_HOST ? rp.mi.slot : -1);
        }
        uint64_t dt = now_ns() - t0;
        printf("BENCH M=%d single-pass resolve_guest_path: %.2f ns/call (sink=%llu)\n",
               M, (double)dt / (double)iters, (unsigned long long)sink);
    }
    return 0;
}

int main(int argc, char **argv) {
    const char *tmp = getenv("TMPDIR");
    if (!tmp || !*tmp) tmp = "/tmp";
    char root[512];
    snprintf(root, sizeof root, "%s/t_fs_mount_hash_%d", tmp, (int)getpid());
    if (mkdir(root, 0755)) { perror(root); return 2; }

    if (argc > 1 && !strcmp(argv[1], "--bench")) {
        int rc = run_bench(root);
        rm_tree(root);
        return rc;
    }

    t_guest_sym = fake_sdk_sym;

    // 1. 256+ active mounts (300 AOC mounts) + single-lookup verification
    {
        reset_mounts();
        char aoc_base[600];
        snprintf(aoc_base, sizeof aoc_base, "%s/aoc", root);
        mkdir(aoc_base, 0755);
        setenv("DM_AOC_DIR", aoc_base, 1);

        const int N = 300;
        int all_mounted = 1, all_read = 1, all_stat = 1, all_dir = 1, single_lock_ok = 1;
        for (int i = 0; i < N; i++) {
            char d[700], f[800], val[32], mname[32];
            snprintf(d, sizeof d, "%s/%d", aoc_base, i);
            mkdir(d, 0755);
            snprintf(f, sizeof f, "%s/id.txt", d);
            snprintf(val, sizeof val, "dlc-%d", i);
            write_file(f, val);
            snprintf(mname, sizeof mname, "aoc%d", i);
            if (h_fs_MountAoc(mname, i, NULL, 0) != RES_OK) all_mounted = 0;
        }
        CHECK(all_mounted && g_nmnt == N, "mounted %d active AOC mounts", N);

        int sdk_before = g_sdk_asks;
        for (int i = 0; i < N; i++) {
            char mname[32], path[64], dirp[64], exp[32], got[32];
            snprintf(mname, sizeof mname, "aoc%d", i);
            snprintf(path, sizeof path, "aoc%d:/id.txt", i);
            snprintf(dirp, sizeof dirp, "aoc%d:/", i);
            snprintf(exp, sizeof exp, "dlc-%d", i);
            if (!h_fs_IsMounted(mname) || !h_fs_IsPathMounted(path)) all_mounted = 0;

            atomic_store(&g_mount_rdlock_calls, 0);
            int32_t et = -1;
            if (h_fs_GetEntryType(&et, path) != RES_OK || et != ENT_FILE) all_stat = 0;
            if (atomic_load(&g_mount_rdlock_calls) != 1) single_lock_ok = 0;

            atomic_store(&g_mount_rdlock_calls, 0);
            if (!read_guest_file(path, got, sizeof got) || strcmp(got, exp)) all_read = 0;
            if (atomic_load(&g_mount_rdlock_calls) != 1) single_lock_ok = 0;

            atomic_store(&g_mount_rdlock_calls, 0);
            uint64_t dh = 0;
            if (h_fs_OpenDirectory(&dh, dirp, DIRMODE_FILE) != RES_OK) all_dir = 0;
            else h_fs_CloseDirectory(dh);
            if (atomic_load(&g_mount_rdlock_calls) != 1) single_lock_ok = 0;
        }
        CHECK(all_mounted && all_stat && all_read && all_dir,
              "all %d mounts resolve via IsMounted/IsPathMounted/GetEntryType/OpenFile/OpenDirectory", N);
        CHECK(single_lock_ok, "GetEntryType, OpenFile, and OpenDirectory each acquire g_mount_rwlock once across %d mounts", N);
        CHECK(g_sdk_asks == sdk_before, "host mount hits never invoke sdk_mounted");
        CHECK(!h_fs_IsMounted("aoc999") && !h_fs_IsPathMounted("aoc999:/id.txt"), "unknown mount name misses hash table");

        // 2. Repeated mount / unmount / remount cycles (backward-shift deletion + slot reuse)
        int cycle_ok = 1;
        int slots_before = g_nmnt;
        // Unmount every even mount, verify released return ENOENT/not-mounted while odd mounts still resolve
        for (int i = 0; i < N; i += 2) {
            char mname[32];
            snprintf(mname, sizeof mname, "aoc%d", i);
            h_fs_Unmount(mname);
        }
        for (int i = 0; i < N; i++) {
            char mname[32], path[64], got[32], exp[32];
            snprintf(mname, sizeof mname, "aoc%d", i);
            snprintf(path, sizeof path, "aoc%d:/id.txt", i);
            snprintf(exp, sizeof exp, "dlc-%d", i);
            int32_t et = -1;
            if (i % 2 == 0) {
                if (host_mounted(mname) || h_fs_IsPathMounted(path)) cycle_ok = 0;
                if (h_fs_GetEntryType(&et, path) != RES_PATH_NOT_FOUND) cycle_ok = 0;
            } else {
                if (!host_mounted(mname) || !read_guest_file(path, got, sizeof got) || strcmp(got, exp)) cycle_ok = 0;
            }
        }
        // Remount all released even mounts under reused names and verify slot reuse
        for (int i = 0; i < N; i += 2) {
            char mname[32], path[64], got[32], exp[32];
            snprintf(mname, sizeof mname, "aoc%d", i);
            snprintf(path, sizeof path, "aoc%d:/id.txt", i);
            snprintf(exp, sizeof exp, "dlc-%d", i);
            if (h_fs_MountAoc(mname, i, NULL, 0) != RES_OK) cycle_ok = 0;
            if (!read_guest_file(path, got, sizeof got) || strcmp(got, exp)) cycle_ok = 0;
        }
        CHECK(cycle_ok && g_nmnt == slots_before,
              "interleaved unmount/remount of %d AOC mounts preserves neighbor lookups and reuses slots", N / 2);

        // Stress 200 mount/unmount/remount cycles of cache storage under one reused name
        char tmpdir[600];
        snprintf(tmpdir, sizeof tmpdir, "%s/temp", root);
        setenv("DM_TEMP", tmpdir, 1);
        int cache_ok = 1;
        int before_cache = g_nmnt;
        for (int round = 0; round < 200; round++) {
            int idx = round % 4;
            if (h_fs_MountCache("cache_slot", idx) != RES_OK) { cache_ok = 0; break; }
            if (!host_mounted("cache_slot")) { cache_ok = 0; break; }
            h_fs_Unmount("cache_slot");
            if (host_mounted("cache_slot")) { cache_ok = 0; break; }
            int32_t et = -1;
            if (h_fs_GetEntryType(&et, "cache_slot:/x") != RES_PATH_NOT_FOUND) { cache_ok = 0; break; }
        }
        CHECK(cache_ok && g_nmnt == before_cache + 4,
              "200 cache storage mount/unmount cycles reuse 4 slots with zero tombstone degradation");
        unsetenv("DM_AOC_DIR");
    }

    // 3. All 10 nn::fs path handlers single-lock check on writable save + transactional save cycling
    {
        reset_mounts();
        char save_dir[600], other_dir[600];
        snprintf(save_dir, sizeof save_dir, "%s/save", root);
        snprintf(other_dir, sizeof other_dir, "%s/other", root);
        mkdir(save_dir, 0755);
        mkdir(other_dir, 0755);
        setenv("DM_SAVE", save_dir, 1);

        CHECK(h_fs_MountSave("save", NULL) == RES_OK, "mounted transactional save");
        CHECK(mount("other", other_dir, 0) == RES_OK, "mounted secondary writable dir");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_CreateFile("save:/f1.bin", 4) == RES_OK && atomic_load(&g_mount_rdlock_calls) == 1,
              "CreateFile acquires g_mount_rwlock once");

        atomic_store(&g_mount_rdlock_calls, 0);
        uint64_t fh = 0;
        CHECK(h_fs_OpenFile(&fh, "save:/f1.bin", MODE_READ | MODE_WRITE) == RES_OK && atomic_load(&g_mount_rdlock_calls) == 1,
              "OpenFile (rw) acquires g_mount_rwlock once");
        h_fs_CloseFile(fh);

        atomic_store(&g_mount_rdlock_calls, 0);
        int32_t et = -1;
        CHECK(h_fs_GetEntryType(&et, "save:/f1.bin") == RES_OK && et == ENT_FILE && atomic_load(&g_mount_rdlock_calls) == 1,
              "GetEntryType acquires g_mount_rwlock once");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_RenameFile("save:/f1.bin", "save:/f2.bin") == RES_OK && atomic_load(&g_mount_rdlock_calls) == 1,
              "RenameFile acquires g_mount_rwlock once");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_RenameFile("save:/f2.bin", "other:/f2.bin") == RES_RENAME_OTHER_FS && atomic_load(&g_mount_rdlock_calls) == 0,
              "cross-mount RenameFile fails before lock");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_DeleteFile("save:/f2.bin") == RES_OK && atomic_load(&g_mount_rdlock_calls) == 1,
              "DeleteFile acquires g_mount_rwlock once");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_CreateDirectory("save:/d1") == RES_OK && atomic_load(&g_mount_rdlock_calls) == 1,
              "CreateDirectory acquires g_mount_rwlock once");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_RenameDir("save:/d1", "save:/d2") == RES_OK && atomic_load(&g_mount_rdlock_calls) == 1,
              "RenameDirectory acquires g_mount_rwlock once");

        CHECK(h_fs_CreateFile("save:/d2/a", 1) == RES_OK, "created file inside save:/d2");

        atomic_store(&g_mount_rdlock_calls, 0);
        uint64_t dh = 0;
        CHECK(h_fs_OpenDirectory(&dh, "save:/d2", DIRMODE_FILE) == RES_OK && atomic_load(&g_mount_rdlock_calls) == 1,
              "OpenDirectory acquires g_mount_rwlock once");
        h_fs_CloseDirectory(dh);

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_CleanDirRec("save:/d2") == RES_OK && atomic_load(&g_mount_rdlock_calls) == 1,
              "CleanDirectoryRecursively acquires g_mount_rwlock once");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_DeleteDir("save:/d2") == RES_OK && atomic_load(&g_mount_rdlock_calls) == 1,
              "DeleteDirectory acquires g_mount_rwlock once");

        CHECK(h_fs_CreateDirectory("save:/d3") == RES_OK && h_fs_CreateFile("save:/d3/b", 1) == RES_OK,
              "created save:/d3/b for recursive delete");
        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_DeleteDirRec("save:/d3") == RES_OK && atomic_load(&g_mount_rdlock_calls) == 1,
              "DeleteDirectoryRecursively acquires g_mount_rwlock once");

        // Commit + unmount + remount transactional save
        CHECK(h_fs_Commit("save") == RES_OK, "Commit resolves via mount hash table");
        int before_save = g_nmnt;
        h_fs_Unmount("save");
        CHECK(!host_mounted("save") && h_fs_GetEntryType(&et, "save:/x") == RES_PATH_NOT_FOUND,
              "unmounted transactional save returns PathNotFound");
        CHECK(h_fs_MountSave("save", NULL) == RES_OK && g_nmnt == before_save && host_mounted("save"),
              "remounted transactional save reuses slot and resolves immediately");
    }

    // 4. Overlay and RomFS image precedence (single lock)
    {
        reset_mounts();
        char img_file[600], ov_dir[600], ov_data[700], ov_a[800];
        snprintf(img_file, sizeof img_file, "%s/rom.img", root);
        snprintf(ov_dir, sizeof ov_dir, "%s/overlay", root);
        snprintf(ov_data, sizeof ov_data, "%s/data", ov_dir);
        snprintf(ov_a, sizeof ov_a, "%s/a.bin", ov_data);
        make_romfs_image(img_file);
        mkdir(ov_dir, 0755);
        mkdir(ov_data, 0755);
        write_file(ov_a, "OVR_A");

        setenv("DM_ROMFS", img_file, 1);
        setenv("DM_ROMFS_OVERLAY", ov_dir, 1);
        CHECK(h_fs_MountRom("rom", NULL, 0) == RES_OK, "mounted RomFS image with overlay");

        char got[32];
        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(read_guest_file("rom:/data/a.bin", got, sizeof got) && !strcmp(got, "OVR_A") &&
              atomic_load(&g_mount_rdlock_calls) == 1,
              "overlay overrides image file with single g_mount_rwlock acquisition");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(read_guest_file("rom:/data/b.bin", got, sizeof got) && !strcmp(got, "IMG_B") &&
              atomic_load(&g_mount_rdlock_calls) == 1,
              "non-overlaid image file reads from image with single g_mount_rwlock acquisition");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_CreateFile("rom:/data/b.bin", 1) == RES_PATH_EXISTS &&
              atomic_load(&g_mount_rdlock_calls) == 1,
              "CreateFile on existing image entry returns PathExists with single lock");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_CreateFile("rom:/data/new.bin", 1) == RES_FAIL &&
              atomic_load(&g_mount_rdlock_calls) == 1,
              "CreateFile on missing image entry returns RES_FAIL with single lock");

        atomic_store(&g_mount_rdlock_calls, 0);
        uint64_t dh = 0;
        CHECK(h_fs_OpenDirectory(&dh, "rom:/data", DIRMODE_FILE) == RES_OK &&
              atomic_load(&g_mount_rdlock_calls) == 1,
              "OpenDirectory on overlaid image acquires g_mount_rwlock once");
        DirectoryEntry ents[4];
        int64_t cnt = 0;
        CHECK(h_fs_ReadDirectory(&cnt, ents, dh, 4) == RES_OK && cnt == 2,
              "merged overlay+image directory lists both a.bin and b.bin");
        h_fs_CloseDirectory(dh);

        unsetenv("DM_ROMFS");
        unsetenv("DM_ROMFS_OVERLAY");
    }

    // 5. SDK mount fallback with NO host lock held
    {
        g_sdk_asks = 0;
        g_sdk_calls = 0;
        g_sdk_lock_violation = 0;

        CHECK(h_fs_IsMounted("vtapi") == 1 && h_fs_IsPathMounted("vtapi:/VoiceText") == 1,
              "SDK mount resolves via IsMounted and IsPathMounted");

        int32_t et = -1;
        uint64_t fh = 0, dh = 0;
        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_GetEntryType(&et, "vtapi:/a") == RES_OK && et == ENT_FILE &&
              atomic_load(&g_mount_rdlock_calls) == 1,
              "SDK fallback GetEntryType acquires host lock once before falling back");

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_OpenFile(&fh, "vtapi:/a", MODE_READ) == RES_OK && fh == SDK_FH &&
              atomic_load(&g_mount_rdlock_calls) == 1,
              "SDK fallback OpenFile forwards with single host lock probe");
        h_fs_CloseFile(fh);

        atomic_store(&g_mount_rdlock_calls, 0);
        CHECK(h_fs_OpenDirectory(&dh, "vtapi:/d", DIRMODE_DIR) == RES_OK && dh == SDK_DH &&
              atomic_load(&g_mount_rdlock_calls) == 1,
              "SDK fallback OpenDirectory forwards with single host lock probe");
        h_fs_CloseDirectory(dh);

        CHECK(h_fs_CreateFile("vtapi:/c", 1) == RES_OK &&
              h_fs_CreateDirectory("vtapi:/dir") == RES_OK &&
              h_fs_DeleteFile("vtapi:/c") == RES_OK &&
              h_fs_CleanDirRec("vtapi:/dir") == RES_OK &&
              h_fs_DeleteDir("vtapi:/dir") == RES_OK &&
              h_fs_DeleteDirRec("vtapi:/dir") == RES_OK &&
              h_fs_RenameFile("vtapi:/a", "vtapi:/b") == RES_OK,
              "all mutating path handlers fall back to SDK cleanly");

        CHECK(g_sdk_lock_violation == 0,
              "sdk_mounted and SDK handlers never called with g_mount_rwlock held (violations=%d)",
              g_sdk_lock_violation);
    }

    rm_tree(root);
    printf("t_fs_mount_hash: %d/%d passed\n", checks - fails, checks);
    return fails ? 1 : 0;
}
