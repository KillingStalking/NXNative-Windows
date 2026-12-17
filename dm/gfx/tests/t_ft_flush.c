// CPU-only unit, regression, lock-order, and benchmark tests for ft_flush's sorted interval index
// and deferred mtl_tex_cpu_flushed dispatch in dm/gfx/nvn/hle_nvn.c.
#include "game_profile.h"
#undef DM_GAME_TEX_DIRTY_UPLOAD
#define DM_GAME_TEX_DIRTY_UPLOAD 0
#define mtl_tex_cpu_flushed test_mtl_tex_cpu_flushed
#include "../nvn/hle_nvn.c"
#undef mtl_tex_cpu_flushed

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

module_t *g_mod; int g_nmod;
void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }

static int g_checks, g_fail;
#define CHECK(cond, label) do { \
    g_checks++; \
    if (!(cond)) { g_fail++; fprintf(stderr, "FAIL: %s\n", label); } \
} while (0)

// Recorded mtl_tex_cpu_flushed callbacks and lock-order check
enum { MAX_CB_HITS = 8192 };
static tex_t g_cb_hits[MAX_CB_HITS];
static size_t g_cb_nhits;
static int g_cb_saw_ft_mu_locked;
static int g_cb_return_how = MTL_REWRITE_UPLOADED;
static pthread_mutex_t g_sim_smu = PTHREAD_MUTEX_INITIALIZER;
static int g_cb_take_sim_smu;

int test_mtl_tex_cpu_flushed(const tex_t *t) {
    if (g_cb_take_sim_smu) {
        // Concurrent phase: acquire g_sim_smu -> g_ft_mu (would self-deadlock if ft_flush held g_ft_mu).
        pthread_mutex_lock(&g_sim_smu);
        pthread_mutex_lock(&g_ft_mu);
        pthread_mutex_unlock(&g_ft_mu);
        pthread_mutex_unlock(&g_sim_smu);
    } else {
        // Single-threaded phase: verify g_ft_mu is NOT held when mtl_tex_cpu_flushed runs.
        int tr = pthread_mutex_trylock(&g_ft_mu);
        if (tr == 0) pthread_mutex_unlock(&g_ft_mu);
        else g_cb_saw_ft_mu_locked++;
    }
    if (g_cb_nhits < MAX_CB_HITS) g_cb_hits[g_cb_nhits++] = *t;
    return g_cb_return_how;
}

static void ft_reset_state(void) {
    pthread_mutex_lock(&g_ft_mu);
    g_nft = 0;
    if (g_ft_hk && g_ft_hcap) memset(g_ft_hk, 0, g_ft_hcap * sizeof *g_ft_hk);
    g_ft_min = UINTPTR_MAX;
    g_ft_max = 0;
    atomic_store_explicit(&g_ft_n, 0, memory_order_release);
    pthread_mutex_unlock(&g_ft_mu);
    g_cb_nhits = 0;
    g_cb_saw_ft_mu_locked = 0;
    g_cb_return_how = MTL_REWRITE_UPLOADED;
}

static int cmp_u64(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return (x > y) - (x < y);
}

static uint64_t xorshift64(uint64_t *s) {
    uint64_t x = *s;
    x ^= x << 13; x ^= x >> 7; x ^= x << 17;
    return *s = x;
}

static tex_t make_tex(pool_t *pool, uint8_t *mem, uint64_t size, uint64_t serial) {
    tex_t t;
    memset(&t, 0, sizeof t);
    t.magic = MAGIC('T', 'E', 'X', 0);
    t.pool = pool;
    t.mem = mem;
    t.L.size = size;
    t.serial = serial;
    t.d.target = NVN_TEXTURE_TARGET_2D;
    t.d.width = 64; t.d.height = 64; t.d.depth = 1; t.d.levels = 1;
    return t;
}

typedef struct {
    const uint8_t *mem;
    uint64_t size;
    pool_t *pool;
    uint64_t serial;
} oracle_entry_t;

static void verify_index_invariants(const oracle_entry_t *ref, size_t nref) {
    pthread_mutex_lock(&g_ft_mu);
    CHECK(g_nft == nref && atomic_load_explicit(&g_ft_n, memory_order_acquire) == nref, "g_nft and g_ft_n match oracle count");
    uintptr_t ref_min = UINTPTR_MAX, ref_max = 0;
    for (size_t i = 0; i < nref; i++) {
        uintptr_t lo = (uintptr_t)ref[i].mem;
        uintptr_t hi = lo + (uintptr_t)ref[i].size;
        if (lo < ref_min) ref_min = lo;
        if (hi > ref_max) ref_max = hi;
    }
    CHECK(g_ft_min == ref_min && g_ft_max == ref_max, "g_ft_min/g_ft_max match exact live bounds");
    uintptr_t cur_max = 0;
    for (size_t i = 0; i < g_nft; i++) {
        if (i > 0) {
            int ordered = (g_ft_idx[i - 1].start < g_ft_idx[i].start) ||
                          (g_ft_idx[i - 1].start == g_ft_idx[i].start && g_ft_idx[i - 1].serial < g_ft_idx[i].serial);
            if (!ordered) { CHECK(0, "g_ft_idx sorted by (start, serial)"); break; }
        }
        if (g_ft_idx[i].end > cur_max) cur_max = g_ft_idx[i].end;
        if (g_ft_idx[i].max_end != cur_max) { CHECK(0, "g_ft_idx prefix max_end invariant"); break; }
        size_t fi = ft_ht_find(g_ft_idx[i].serial);
        if (fi == SIZE_MAX || fi >= g_nft || (uintptr_t)g_ft[fi].mem != g_ft_idx[i].start ||
            (uintptr_t)g_ft[fi].mem + (uintptr_t)g_ft[fi].size != g_ft_idx[i].end) {
            CHECK(0, "g_ft_idx entry matches g_ft via ft_ht_find");
            break;
        }
    }
    pthread_mutex_unlock(&g_ft_mu);
}

static void test_differential_oracle(void) {
    ft_reset_state();
    enum { NPOOLS = 6, MAX_REF = 1024 };
    static uint8_t backing[1 << 20];
    pool_t pools[NPOOLS];
    for (int p = 0; p < NPOOLS; p++) {
        memset(&pools[p], 0, sizeof pools[p]);
        pools[p].mem = backing;
        pools[p].size = sizeof backing;
        pools[p].flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED | NVN_MEMORY_POOL_FLAGS_GPU_CACHED;
    }
    oracle_entry_t ref[MAX_REF];
    size_t nref = 0;
    uint64_t rng = 0x9e3779b97f4a7c15ull;
    uint64_t next_serial = 1;

    // 1. Explicitly exercise overlapping/aliased ranges across pools and >FT_FLUSH_STACK_CAP heap fallback.
    for (int i = 0; i < 40; i++) {
        uint8_t *addr = backing + 0x10000 + (size_t)(i % 4) * 64;
        uint64_t sz = (i % 5 == 0) ? 0 : (uint64_t)(256 + (i % 7) * 128);
        pool_t *pl = &pools[i % NPOOLS];
        tex_t t = make_tex(pl, addr, sz, next_serial++);
        ft_add(&t);
        ref[nref++] = (oracle_entry_t){ addr, sz, pl, t.serial };
    }
    verify_index_invariants(ref, nref);

    // Boundary-touching non-overlapping flushes: just before and just after
    g_cb_nhits = 0;
    ft_flush(backing + 0x0f000, 0x1000);   // ends exactly at 0x10000
    CHECK(g_cb_nhits == 0, "boundary-touching flush before start yields 0 hits");
    ft_flush(backing + 0x40000, 0x1000);   // past max_end
    CHECK(g_cb_nhits == 0, "flush past g_ft_max yields 0 hits");

    // Verify MTL_REWRITE_GPU_NOW keeps matching entries tracked in g_ft and g_ft_idx
    g_cb_nhits = 0;
    g_cb_return_how = MTL_REWRITE_GPU_NOW;
    ft_flush(backing + 0x0fff0, 0x2000);
    CHECK(g_cb_nhits == 40, "GPU_NOW flush reports all 40 overlapping/aliased entries");
    verify_index_invariants(ref, nref);
    g_cb_return_how = MTL_REWRITE_UPLOADED;

    // Wide flush hitting all 40 overlapping/aliased entries (> FT_FLUSH_STACK_CAP = 16 -> heap fallback)
    g_cb_nhits = 0;
    ft_flush(backing + 0x0fff0, 0x2000);
    CHECK(g_cb_nhits == 40, "wide flush hits all 40 overlapping/aliased entries via heap fallback");
    CHECK(g_cb_saw_ft_mu_locked == 0, "mtl_tex_cpu_flushed never sees g_ft_mu locked (heap fallback)");
    uint64_t got_s[40], want_s[40];
    for (size_t i = 0; i < 40; i++) { got_s[i] = g_cb_hits[i].serial; want_s[i] = ref[i].serial; }
    qsort(got_s, 40, sizeof *got_s, cmp_u64);
    qsort(want_s, 40, sizeof *want_s, cmp_u64);
    CHECK(memcmp(got_s, want_s, sizeof got_s) == 0, "heap fallback flush returns exact serial set");
    nref = 0;
    verify_index_invariants(ref, nref);

    // 2. Randomized differential fuzzing against linear scan
    for (int step = 0; step < 2500; step++) {
        uint64_t op = xorshift64(&rng) % 100;
        if (op < 48 && nref < MAX_REF) {
            // Insert (mix of clustered/overlapping and scattered addresses)
            size_t off;
            if ((xorshift64(&rng) & 3) == 0 && nref > 0) {
                off = (size_t)(ref[xorshift64(&rng) % nref].mem - backing);
            } else {
                off = (size_t)(xorshift64(&rng) % (sizeof backing - 0x4000));
            }
            uint64_t sz = (xorshift64(&rng) % 20 == 0) ? 0 : (1 + (xorshift64(&rng) % 0x3000));
            pool_t *pl = &pools[xorshift64(&rng) % NPOOLS];
            tex_t t = make_tex(pl, backing + off, sz, next_serial++);
            ft_add(&t);
            ref[nref++] = (oracle_entry_t){ t.mem, sz, pl, t.serial };
        } else if (op < 62 && nref > 0) {
            // Delete random existing entry (or occasionally non-existent)
            if ((xorshift64(&rng) & 7) == 0) {
                ft_del(next_serial + 99999);
            } else {
                size_t k = (size_t)(xorshift64(&rng) % nref);
                ft_del(ref[k].serial);
                ref[k] = ref[--nref];
            }
        } else if (op < 68) {
            // Drop a pool
            pool_t *pl = &pools[xorshift64(&rng) % NPOOLS];
            ft_drop_pool(pl);
            for (size_t i = 0; i < nref;) {
                if (ref[i].pool == pl) ref[i] = ref[--nref];
                else i++;
            }
        } else {
            // Flush: mix of zero-hit, narrow, and wide multi-hit ranges
            size_t off = (size_t)(xorshift64(&rng) % (sizeof backing - 0x8000));
            uint64_t len = (xorshift64(&rng) % 10 == 0) ? (1 + (xorshift64(&rng) % 0x8000))
                                                       : (1 + (xorshift64(&rng) % 0x400));
            const uint8_t *a = backing + off;
            uint64_t want[MAX_REF];
            size_t nwant = 0;
            for (size_t i = 0; i < nref;) {
                if (ref[i].mem < a + len && a < ref[i].mem + ref[i].size) {
                    want[nwant++] = ref[i].serial;
                    ref[i] = ref[--nref];
                } else {
                    i++;
                }
            }
            g_cb_nhits = 0;
            ft_flush(a, len);
            if (g_cb_nhits != nwant) {
                CHECK(0, "differential ft_flush hit count matches linear scan");
                break;
            }
            if (nwant > 0) {
                uint64_t got[MAX_REF];
                for (size_t i = 0; i < nwant; i++) got[i] = g_cb_hits[i].serial;
                qsort(got, nwant, sizeof *got, cmp_u64);
                qsort(want, nwant, sizeof *want, cmp_u64);
                if (memcmp(got, want, nwant * sizeof *got) != 0) {
                    CHECK(0, "differential ft_flush serial set matches linear scan");
                    break;
                }
            }
        }
        if ((step & 31) == 0) verify_index_invariants(ref, nref);
    }
    CHECK(g_cb_saw_ft_mu_locked == 0, "mtl_tex_cpu_flushed never sees g_ft_mu locked across differential fuzz");
    verify_index_invariants(ref, nref);
    ft_reset_state();
}

static void test_bounds_shrink_and_reset(void) {
    ft_reset_state();
    static uint8_t backing[0x40000];
    pool_t p1 = { .mem = backing, .size = sizeof backing, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED };
    pool_t p2 = { .mem = backing, .size = sizeof backing, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED };
    tex_t t1 = make_tex(&p1, backing + 0x01000, 0x1000, 101);   // [0x01000, 0x02000)
    tex_t t2 = make_tex(&p1, backing + 0x10000, 0x2000, 102);   // [0x10000, 0x12000)
    tex_t t3 = make_tex(&p2, backing + 0x20000, 0x3000, 103);   // [0x20000, 0x23000)
    tex_t t4 = make_tex(&p2, backing + 0x30000, 0x4000, 104);   // [0x30000, 0x34000)
    ft_add(&t1); ft_add(&t2); ft_add(&t3); ft_add(&t4);
    CHECK(g_ft_min == (uintptr_t)(backing + 0x01000), "initial g_ft_min");
    CHECK(g_ft_max == (uintptr_t)(backing + 0x34000), "initial g_ft_max");

    ft_del(101);
    CHECK(g_ft_min == (uintptr_t)(backing + 0x10000), "g_ft_min shrinks after ft_del of lowest entry");
    CHECK(g_ft_max == (uintptr_t)(backing + 0x34000), "g_ft_max unchanged after ft_del of lowest entry");

    ft_del(104);
    CHECK(g_ft_min == (uintptr_t)(backing + 0x10000), "g_ft_min unchanged after ft_del of highest entry");
    CHECK(g_ft_max == (uintptr_t)(backing + 0x23000), "g_ft_max shrinks after ft_del of highest entry");

    ft_drop_pool(&p2);
    CHECK(g_nft == 1 && g_ft_min == (uintptr_t)(backing + 0x10000) && g_ft_max == (uintptr_t)(backing + 0x12000),
          "g_ft_min/g_ft_max shrink after ft_drop_pool");

    ft_drop_pool(&p1);
    CHECK(g_nft == 0 && g_ft_min == UINTPTR_MAX && g_ft_max == 0,
          "g_ft_min/g_ft_max reset to UINTPTR_MAX/0 when g_nft reaches 0");
}

static _Atomic int g_lock_stop;
static void *reverse_lock_worker(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_lock_stop, memory_order_relaxed)) {
        pthread_mutex_lock(&g_sim_smu);
        pthread_mutex_lock(&g_ft_mu);
        pthread_mutex_unlock(&g_ft_mu);
        pthread_mutex_unlock(&g_sim_smu);
    }
    return NULL;
}

static void test_lock_order(void) {
    ft_reset_state();
    static uint8_t backing[0x10000];
    pool_t p = { .mem = backing, .size = sizeof backing, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED };
    atomic_store(&g_lock_stop, 0);
    g_cb_take_sim_smu = 1;
    pthread_t th;
    pthread_create(&th, NULL, reverse_lock_worker, NULL);
    for (uint64_t iter = 1; iter <= 500; iter++) {
        tex_t t = make_tex(&p, backing + (iter % 32) * 512, 256, iter);
        ft_add(&t);
        ft_flush(t.mem, 256);
    }
    atomic_store(&g_lock_stop, 1);
    pthread_join(th, NULL);
    g_cb_take_sim_smu = 0;
    CHECK(g_cb_saw_ft_mu_locked == 0, "concurrent lock-order test: mtl_tex_cpu_flushed never called under g_ft_mu");
    CHECK(g_nft == 0 && g_ft_min == UINTPTR_MAX && g_ft_max == 0, "concurrent lock-order test cleaned up all entries");
}

static double now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e3 + (double)ts.tv_nsec * 1e-6;
}

static size_t linear_scan_ref(const uint8_t *a, uint64_t n) {
    size_t hits = 0;
    pthread_mutex_lock(&g_ft_mu);
    if (g_nft && (uintptr_t)a < g_ft_max && (uintptr_t)a + n > g_ft_min) {
        for (size_t i = 0; i < g_nft; i++)
            if (g_ft[i].mem < a + n && a < g_ft[i].mem + g_ft[i].size) hits++;
    }
    pthread_mutex_unlock(&g_ft_mu);
    return hits;
}

static void test_benchmark_speedup(void) {
    static const size_t counts[] = { 512, 2048, 4096 };
    enum { NFLUSH = 10000 };
    static uint8_t arena_base[1];
    uintptr_t base = (uintptr_t)arena_base + 0x10000000ull;
    pool_t p = { .mem = (uint8_t *)base, .size = 0x20000000ull, .flags = NVN_MEMORY_POOL_FLAGS_CPU_CACHED };

    for (size_t ci = 0; ci < sizeof counts / sizeof counts[0]; ci++) {
        size_t T = counts[ci];
        ft_reset_state();
        // Place T textures spaced by 64 KB (each 32 KB), leaving 32 KB gaps inside [g_ft_min, g_ft_max).
        for (size_t i = 0; i < T; i++) {
            uint8_t *mem = (uint8_t *)(base + i * 65536ull);
            tex_t t = make_tex(&p, mem, 32768ull, i + 1);
            ft_add(&t);
        }
        // Build 10,000 non-hitting flushes inside [g_ft_min, g_ft_max) (gap ranges, simulating vertex/uniform buffer flushes).
        uint64_t rng = 0x123456789abcdef0ull ^ T;
        uint8_t *qaddr[NFLUSH];
        for (size_t q = 0; q < NFLUSH; q++) {
            size_t slot = (size_t)(xorshift64(&rng) % (T - 1));
            qaddr[q] = (uint8_t *)(base + slot * 65536ull + 40960ull);
        }
        // Warmup
        for (size_t q = 0; q < 200; q++) ft_flush(qaddr[q], 4096);

        double t0 = now_ms();
        volatile size_t lin_hits = 0;
        for (size_t q = 0; q < NFLUSH; q++) lin_hits += linear_scan_ref(qaddr[q], 4096);
        double lin_ms = now_ms() - t0;

        t0 = now_ms();
        for (size_t q = 0; q < NFLUSH; q++) ft_flush(qaddr[q], 4096);
        double idx_ms = now_ms() - t0;

        double speedup = idx_ms > 0.0 ? lin_ms / idx_ms : 9999.0;
        printf("bench T=%4zu (%d flushes): linear=%.3f ms  indexed=%.3f ms  speedup=%.1fx\n",
               T, NFLUSH, lin_ms, idx_ms, speedup);
        CHECK(lin_hits == 0 && g_cb_nhits == 0, "benchmark gap flushes produce 0 hits");
        if (T == 4096) CHECK(speedup >= 15.0, "T=4096 achieves >= 15x speedup over linear scan (regression guard)");
    }
    ft_reset_state();
}

int main(void) {
    test_differential_oracle();
    test_bounds_shrink_and_reset();
    test_lock_order();
    test_benchmark_speedup();
    printf("ft_flush: %d checks, %d failed\n", g_checks, g_fail);
    return g_fail != 0;
}
