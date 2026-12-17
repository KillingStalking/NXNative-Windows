// Equivalence, step-count regression, and latency benchmark suite for g_pidx_max_hi prefix-max bounds
// in dm/gfx/nvn/nvn_mtl.m (pidx_sort, pidx_le, pool_held_impl, vseg_contig_locked, pool_find_ex_pc,
// pool_wired_bytes_locked).
#define _POSIX_C_SOURCE 200809L
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

enum {
    REACH_WHOLE = 0,
    REACH_END = 1,
    REACH_SHORT = 2,
    REACH_SPAN = 3,
};

#define MTL_LEN_UNKNOWN UINT64_MAX
#define NVN_MEMORY_POOL_FLAGS_VIRTUAL 0x200u
#define MIN_U64(a, b) ((a) < (b) ? (a) : (b))

typedef struct {
    uintptr_t lo;
    uintptr_t hi;
    int res;
    int reach;
    uint32_t flags;
} pool_ent;

typedef struct {
    pool_ent *pools;
    int npool;
    int cap;
    int *pidx;
    uintptr_t *pidx_max_hi;
    int pidx_cap;
    int pidx_ok;
    int plast;

    // Deterministic instrumentation counters for regression checks.
    uint64_t walk_steps;
    uint64_t bsearch_steps;
    uint64_t base_lookups;
    uint64_t vseg_calls;
} pool_table;

static const pool_ent *g_sort_pools;

static int pidx_cmp(const void *a, const void *b) {
    uintptr_t x = g_sort_pools[*(const int *)a].lo;
    uintptr_t y = g_sort_pools[*(const int *)b].lo;
    return x < y ? -1 : x > y;
}

static void *xrealloc(void *p, size_t n) {
    void *r = realloc(p, n);
    if (!r) {
        fprintf(stderr, "oom allocating %zu bytes\n", n);
        abort();
    }
    return r;
}

static void pt_init(pool_table *t) {
    memset(t, 0, sizeof *t);
    t->plast = -1;
}

static void pt_free(pool_table *t) {
    free(t->pools);
    free(t->pidx);
    free(t->pidx_max_hi);
    memset(t, 0, sizeof *t);
    t->plast = -1;
}

static void pt_reset_counters(pool_table *t) {
    t->walk_steps = 0;
    t->bsearch_steps = 0;
    t->base_lookups = 0;
    t->vseg_calls = 0;
}

static int pt_add(pool_table *t, uintptr_t lo, uintptr_t hi, int res, int reach, uint32_t flags) {
    if (t->npool == t->cap) {
        t->cap = t->cap ? t->cap * 2 : 64;
        t->pools = xrealloc(t->pools, (size_t)t->cap * sizeof *t->pools);
    }
    t->pidx_ok = 0;
    t->plast = -1;
    t->pools[t->npool] = (pool_ent){.lo = lo, .hi = hi, .res = res, .reach = reach, .flags = flags};
    return t->npool++;
}

static void pt_clear(pool_table *t) {
    t->npool = 0;
    t->pidx_ok = 0;
    t->plast = -1;
}

// ---------- New bounded implementation (mirrors dm/gfx/nvn/nvn_mtl.m) ----------

static void pidx_sort_new(pool_table *t) {
    if (t->pidx_ok) return;
    if (t->pidx_cap < t->npool) {
        t->pidx_cap = t->npool * 2;
        t->pidx = xrealloc(t->pidx, (size_t)t->pidx_cap * sizeof *t->pidx);
        t->pidx_max_hi = xrealloc(t->pidx_max_hi, (size_t)t->pidx_cap * sizeof *t->pidx_max_hi);
    }
    for (int i = 0; i < t->npool; i++) t->pidx[i] = i;
    if (t->npool > 1) {
        g_sort_pools = t->pools;
        qsort(t->pidx, (size_t)t->npool, sizeof *t->pidx, pidx_cmp);
    }
    uintptr_t mhi = 0;
    for (int i = 0; i < t->npool; i++) {
        uintptr_t h = t->pools[t->pidx[i]].hi;
        if (h > mhi) mhi = h;
        t->pidx_max_hi[i] = mhi;
    }
    t->pidx_ok = 1;
}

static int pidx_le_new(pool_table *t, uint64_t addr) {
    pidx_sort_new(t);
    int lo = 0, hi = t->npool - 1, hit = -1;
    while (lo <= hi) {
        t->bsearch_steps++;
        int m = lo + (hi - lo) / 2;
        if (t->pools[t->pidx[m]].lo <= addr) {
            hit = m;
            lo = m + 1;
        } else {
            hi = m - 1;
        }
    }
    return hit;
}

static int pool_held_impl_new(pool_table *t, uint64_t addr, uint64_t len, int skip_span, int *hit_span) {
    uint64_t span = (len == MTL_LEN_UNKNOWN || !len) ? 1 : len;
    if (span > UINT64_MAX - addr) return -1;
    uint64_t end = addr + span;
    if (t->plast >= 0 && t->plast < t->npool &&
        (!skip_span || t->pools[t->plast].reach != REACH_SPAN) &&
        addr >= t->pools[t->plast].lo && end <= t->pools[t->plast].hi) {
        return t->plast;
    }
    for (int k = pidx_le_new(t, addr); k >= 0 && t->pidx_max_hi[k] >= end; k--) {
        t->walk_steps++;
        int idx = t->pidx[k];
        if (end <= t->pools[idx].hi) {
            if (!skip_span || t->pools[idx].reach != REACH_SPAN) return t->plast = idx;
            if (hit_span) *hit_span = 1;
        }
    }
    return -1;
}

static int pool_held_new(pool_table *t, uint64_t addr, uint64_t len) {
    return pool_held_impl_new(t, addr, len, 0, NULL);
}

static int pool_held_base_new(pool_table *t, uint64_t addr, uint64_t len) {
    t->base_lookups++;
    return pool_held_impl_new(t, addr, len, 1, NULL);
}

static int vseg_contig_locked_new(pool_table *t, uint64_t addr, uintptr_t *out_lo, uintptr_t *out_hi, int *out_base) {
    t->vseg_calls++;
    int pos = -1;
    for (int k = pidx_le_new(t, addr); k >= 0 && t->pidx_max_hi[k] > addr; k--) {
        t->walk_steps++;
        const pool_ent *p = &t->pools[t->pidx[k]];
        if (p->reach == REACH_SPAN) continue;
        if (addr >= p->lo && addr < p->hi) {
            pos = k;
            break;
        }
    }
    if (pos < 0) return 0;
    int bi = t->pidx[pos];
    if (!(t->pools[bi].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) return 0;
    uintptr_t clo = t->pools[bi].lo, chi = t->pools[bi].hi;
    for (int k = pos - 1; k >= 0; k--) {
        const pool_ent *p = &t->pools[t->pidx[k]];
        if (p->reach == REACH_SPAN) continue;
        if (!(p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) || p->hi != clo) break;
        clo = p->lo;
    }
    for (int k = pos + 1; k < t->npool; k++) {
        const pool_ent *p = &t->pools[t->pidx[k]];
        if (p->reach == REACH_SPAN) continue;
        if (!(p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) || p->lo != chi) break;
        chi = p->hi;
    }
    if (out_lo) *out_lo = clo;
    if (out_hi) *out_hi = chi;
    if (out_base) *out_base = bi;
    return 1;
}

// Simulated vspan_get_locked: returns an existing covering REACH_SPAN or -2 to indicate a new span would be created.
static int vspan_find_existing(pool_table *t, uintptr_t lo, uintptr_t hi) {
    for (int i = 0; i < t->npool; i++) {
        if (t->pools[i].reach == REACH_SPAN && t->pools[i].lo <= lo && t->pools[i].hi >= hi) return i;
    }
    return -2;
}

static int pool_find_ex_pc_new(pool_table *t, uint64_t addr, uint64_t len) {
    int saw_span = 0;
    t->base_lookups++;
    int bi = pool_held_impl_new(t, addr, 1, 1, &saw_span);
    if (bi < 0) return saw_span ? pool_held_new(t, addr, len) : -1;
    if (!(t->pools[bi].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) {
        uint64_t span = (len == MTL_LEN_UNKNOWN || !len) ? 1 : len;
        if (span <= UINT64_MAX - addr && addr + span <= t->pools[bi].hi) return bi;
        return pool_held_base_new(t, addr, len);
    }
    uintptr_t clo = 0, chi = 0;
    if (vseg_contig_locked_new(t, addr, &clo, &chi, &bi)) {
        if (len == MTL_LEN_UNKNOWN) {
            uintptr_t want_lo = (uintptr_t)addr, want_hi = chi;
            if (want_hi <= t->pools[bi].hi) return bi;
            return vspan_find_existing(t, want_lo, want_hi);
        }
        uint64_t span = len ? len : 1;
        if (span > UINT64_MAX - addr || addr + span > chi) return -1;
        if (addr + span <= t->pools[bi].hi) return bi;
        return vspan_find_existing(t, (uintptr_t)addr, (uintptr_t)(addr + span));
    }
    return pool_held_new(t, addr, len);
}

static uint64_t pool_wired_bytes_locked_new(pool_table *t, uintptr_t lo, uintptr_t hi) {
    uint64_t wired = 0;
    uintptr_t cur = lo;
    while (cur < hi) {
        int q = pool_held_base_new(t, cur, 1);
        if (q < 0) break;
        uintptr_t seg_hi = MIN_U64(hi, t->pools[q].hi);
        int is_res = t->pools[q].res;
        if (!is_res && (t->pools[q].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) {
            for (int k = pidx_le_new(t, cur); k >= 0 && t->pidx_max_hi[k] > cur; k--) {
                t->walk_steps++;
                const pool_ent *p = &t->pools[t->pidx[k]];
                if (p->reach == REACH_SPAN && p->res && p->hi > cur) {
                    seg_hi = MIN_U64(seg_hi, p->hi);
                    is_res = 1;
                    break;
                }
            }
        }
        if (is_res) wired += seg_hi - cur;
        cur = seg_hi > cur ? seg_hi : hi;
    }
    return wired;
}

// ---------- Reference (old linear-fallback) implementation ----------

static void pidx_sort_old(pool_table *t) {
    if (t->pidx_ok) return;
    if (t->pidx_cap < t->npool) {
        t->pidx_cap = t->npool * 2;
        t->pidx = xrealloc(t->pidx, (size_t)t->pidx_cap * sizeof *t->pidx);
    }
    for (int i = 0; i < t->npool; i++) t->pidx[i] = i;
    if (t->npool > 1) {
        g_sort_pools = t->pools;
        qsort(t->pidx, (size_t)t->npool, sizeof *t->pidx, pidx_cmp);
    }
    t->pidx_ok = 1;
}

static int pool_held_impl_old(pool_table *t, uint64_t addr, uint64_t len, int skip_span) {
    uint64_t span = (len == MTL_LEN_UNKNOWN || !len) ? 1 : len;
    if (span > UINT64_MAX - addr) return -1;
    if (t->plast >= 0 && t->plast < t->npool &&
        (!skip_span || t->pools[t->plast].reach != REACH_SPAN) &&
        addr >= t->pools[t->plast].lo && addr + span <= t->pools[t->plast].hi) {
        return t->plast;
    }
    pidx_sort_old(t);
    int lo = 0, hi = t->npool - 1, hit = -1;
    while (lo <= hi) {
        int m = lo + (hi - lo) / 2;
        if (t->pools[t->pidx[m]].lo <= addr) {
            hit = m;
            lo = m + 1;
        } else {
            hi = m - 1;
        }
    }
    if (hit >= 0) {
        int idx = t->pidx[hit];
        if ((!skip_span || t->pools[idx].reach != REACH_SPAN) && addr + span <= t->pools[idx].hi) {
            return t->plast = idx;
        }
    }
    for (int i = 0; i < t->npool; i++) {
        t->walk_steps++;
        if ((!skip_span || t->pools[i].reach != REACH_SPAN) &&
            addr >= t->pools[i].lo && addr + span <= t->pools[i].hi) {
            return t->plast = i;
        }
    }
    return -1;
}

static int pool_held_old(pool_table *t, uint64_t addr, uint64_t len) {
    return pool_held_impl_old(t, addr, len, 0);
}

static int pool_held_base_old(pool_table *t, uint64_t addr, uint64_t len) {
    t->base_lookups++;
    return pool_held_impl_old(t, addr, len, 1);
}

static int vseg_contig_locked_old(pool_table *t, uint64_t addr, uintptr_t *out_lo, uintptr_t *out_hi, int *out_base) {
    t->vseg_calls++;
    pidx_sort_old(t);
    int lo = 0, hi = t->npool - 1, hit = -1;
    while (lo <= hi) {
        int m = lo + (hi - lo) / 2;
        if (t->pools[t->pidx[m]].lo <= addr) {
            hit = m;
            lo = m + 1;
        } else {
            hi = m - 1;
        }
    }
    int pos = -1;
    for (int k = hit; k >= 0; k--) {
        const pool_ent *p = &t->pools[t->pidx[k]];
        if (p->reach == REACH_SPAN) continue;
        if (addr >= p->lo && addr < p->hi) {
            pos = k;
            break;
        }
        if (p->hi <= addr) break;
    }
    if (pos < 0) return 0;
    int bi = t->pidx[pos];
    if (!(t->pools[bi].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) return 0;
    uintptr_t clo = t->pools[bi].lo, chi = t->pools[bi].hi;
    for (int k = pos - 1; k >= 0; k--) {
        const pool_ent *p = &t->pools[t->pidx[k]];
        if (p->reach == REACH_SPAN) continue;
        if (!(p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) || p->hi != clo) break;
        clo = p->lo;
    }
    for (int k = pos + 1; k < t->npool; k++) {
        const pool_ent *p = &t->pools[t->pidx[k]];
        if (p->reach == REACH_SPAN) continue;
        if (!(p->flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL) || p->lo != chi) break;
        chi = p->hi;
    }
    if (out_lo) *out_lo = clo;
    if (out_hi) *out_hi = chi;
    if (out_base) *out_base = bi;
    return 1;
}

static int pool_find_ex_pc_old(pool_table *t, uint64_t addr, uint64_t len) {
    int bi = pool_held_base_old(t, addr, 1);
    if (bi >= 0 && !(t->pools[bi].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) {
        uint64_t span = (len == MTL_LEN_UNKNOWN || !len) ? 1 : len;
        if (span <= UINT64_MAX - addr && addr + span <= t->pools[bi].hi) return bi;
        return pool_held_base_old(t, addr, len);
    }
    uintptr_t clo = 0, chi = 0;
    if (vseg_contig_locked_old(t, addr, &clo, &chi, &bi)) {
        if (len == MTL_LEN_UNKNOWN) {
            uintptr_t want_lo = (uintptr_t)addr, want_hi = chi;
            if (want_hi <= t->pools[bi].hi) return bi;
            return vspan_find_existing(t, want_lo, want_hi);
        }
        uint64_t span = len ? len : 1;
        if (span > UINT64_MAX - addr || addr + span > chi) return -1;
        if (addr + span <= t->pools[bi].hi) return bi;
        return vspan_find_existing(t, (uintptr_t)addr, (uintptr_t)(addr + span));
    }
    return pool_held_old(t, addr, len);
}

static uint64_t pool_wired_bytes_locked_old(pool_table *t, uintptr_t lo, uintptr_t hi) {
    uint64_t wired = 0;
    uintptr_t cur = lo;
    while (cur < hi) {
        int q = pool_held_base_old(t, cur, 1);
        if (q < 0) break;
        uintptr_t seg_hi = MIN_U64(hi, t->pools[q].hi);
        int is_res = t->pools[q].res;
        if (!is_res && (t->pools[q].flags & NVN_MEMORY_POOL_FLAGS_VIRTUAL)) {
            for (int i = 0; i < t->npool; i++) {
                t->walk_steps++;
                if (t->pools[i].reach == REACH_SPAN && t->pools[i].res &&
                    t->pools[i].lo <= cur && t->pools[i].hi > cur) {
                    seg_hi = MIN_U64(seg_hi, t->pools[i].hi);
                    is_res = 1;
                    break;
                }
            }
        }
        if (is_res) wired += seg_hi - cur;
        cur = seg_hi > cur ? seg_hi : hi;
    }
    return wired;
}

// ---------- Test fixtures and helpers ----------

static int g_checks, g_failed;
#define CHECK(label, cond) do { \
    g_checks++; \
    if (!(cond)) { \
        g_failed++; \
        fprintf(stderr, "FAIL: %s (line %d)\n", label, __LINE__); \
    } \
} while (0)

static uint64_t g_rng = 0x9e3779b97f4a7c15ull;
static uint64_t rnd64(void) {
    g_rng ^= g_rng << 13;
    g_rng ^= g_rng >> 7;
    g_rng ^= g_rng << 17;
    return g_rng;
}

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

typedef struct {
    uintptr_t first_lo;
    uintptr_t last_hi;
    uintptr_t span_seg0_lo;
    uintptr_t span_seg1_lo;
    uintptr_t span_seg2_lo;
    uintptr_t nested_outer_lo;
    uintptr_t nested_inner_lo;
    uintptr_t nested_inner_hi;
    uintptr_t nested_outer_hi;
    uintptr_t *gap_addrs;
    int ngaps;
    uintptr_t *hit_addrs;
    int nhits;
} fixture_info;

static void build_fixture(pool_table *t_old, pool_table *t_new, int n_target, fixture_info *info) {
    pt_clear(t_old);
    pt_clear(t_new);
    memset(info, 0, sizeof *info);
    info->gap_addrs = xrealloc(NULL, (size_t)n_target * sizeof *info->gap_addrs);
    info->hit_addrs = xrealloc(NULL, (size_t)n_target * sizeof *info->hit_addrs);

    uintptr_t cursor = 0x100000000ull;
    info->first_lo = cursor;

    // Reserve slots for:
    // - 3 contiguous sparse virtual segments + 1 covering REACH_SPAN (4 entries)
    // - 1 nested outer/inner ordinary pool pair (2 entries)
    // - remaining ordinary disjoint pools with gaps
    int n_ordinary = n_target - 6;
    int mid_span = n_ordinary / 3;
    int mid_nested = (2 * n_ordinary) / 3;

    // Build in pseudo-random shuffled insertion order so pidx_sort is genuinely exercised.
    typedef struct { uintptr_t lo, hi; int res, reach; uint32_t flags; } spec;
    spec *specs = xrealloc(NULL, (size_t)n_target * sizeof *specs);
    int ns = 0;

    for (int i = 0; i < n_ordinary; i++) {
        if (i == mid_span) {
            // 3 contiguous 4 MiB sparse virtual segments, seg0 resident, seg1/seg2 non-resident,
            // plus a resident REACH_SPAN starting inside seg0 (at s0 + 0x1000) and covering seg1 + half of seg2.
            const uintptr_t seg = 4u << 20;
            uintptr_t s0 = cursor;
            uintptr_t s1 = s0 + seg;
            uintptr_t s2 = s1 + seg;
            info->span_seg0_lo = s0;
            info->span_seg1_lo = s1;
            info->span_seg2_lo = s2;
            specs[ns++] = (spec){s0, s1, 1, REACH_SHORT, NVN_MEMORY_POOL_FLAGS_VIRTUAL};
            specs[ns++] = (spec){s1, s2, 0, REACH_SHORT, NVN_MEMORY_POOL_FLAGS_VIRTUAL};
            specs[ns++] = (spec){s2, s2 + seg, 0, REACH_SHORT, NVN_MEMORY_POOL_FLAGS_VIRTUAL};
            specs[ns++] = (spec){s0 + 0x1000, s2 + seg / 2, 1, REACH_SPAN, NVN_MEMORY_POOL_FLAGS_VIRTUAL};
            cursor = s2 + seg + (1u << 20);
        }
        if (i == mid_nested) {
            // Outer ordinary pool [outer_lo, outer_hi) enclosing a shorter inner pool [inner_lo, inner_hi).
            uintptr_t olo = cursor;
            uintptr_t ilo = olo + (64u << 10);
            uintptr_t ihi = ilo + (128u << 10);
            uintptr_t ohi = olo + (1u << 20);
            info->nested_outer_lo = olo;
            info->nested_inner_lo = ilo;
            info->nested_inner_hi = ihi;
            info->nested_outer_hi = ohi;
            specs[ns++] = (spec){olo, ohi, 1, REACH_END, 0};
            specs[ns++] = (spec){ilo, ihi, 1, REACH_END, 0};
            cursor = ohi + (64u << 10);
        }
        uintptr_t sz = ((uintptr_t)16u + (uintptr_t)(rnd64() % 240u)) << 10;
        uintptr_t gap = ((uintptr_t)16u + (uintptr_t)(rnd64() % 112u)) << 10;
        specs[ns++] = (spec){cursor, cursor + sz, 1, REACH_END, 0};
        info->hit_addrs[info->nhits++] = cursor + sz / 2;
        info->gap_addrs[info->ngaps++] = cursor + sz + gap / 2;
        cursor += sz + gap;
    }
    info->last_hi = cursor;

    // Fisher-Yates shuffle insertion order.
    for (int i = ns - 1; i > 0; i--) {
        int j = (int)(rnd64() % (uint64_t)(i + 1));
        spec tmp = specs[i];
        specs[i] = specs[j];
        specs[j] = tmp;
    }

    for (int i = 0; i < ns; i++) {
        pt_add(t_old, specs[i].lo, specs[i].hi, specs[i].res, specs[i].reach, specs[i].flags);
        pt_add(t_new, specs[i].lo, specs[i].hi, specs[i].res, specs[i].reach, specs[i].flags);
    }
    free(specs);
}

static void free_fixture(fixture_info *info) {
    free(info->gap_addrs);
    free(info->hit_addrs);
}

static void check_equivalence_at_n(int n_target) {
    pool_table t_old, t_new;
    pt_init(&t_old);
    pt_init(&t_new);
    fixture_info info;
    build_fixture(&t_old, &t_new, n_target, &info);

    int mismatches = 0;

    // 1. Ordinary hits (cold and g_plast warm)
    for (int i = 0; i < info.nhits; i++) {
        t_old.plast = -1;
        t_new.plast = -1;
        int r_old = pool_held_old(&t_old, info.hit_addrs[i], 64);
        int r_new = pool_held_new(&t_new, info.hit_addrs[i], 64);
        if (r_old != r_new || r_new < 0 || t_old.plast != t_new.plast) mismatches++;
        // Warm g_plast hit
        int w_old = pool_held_old(&t_old, info.hit_addrs[i] + 16, 16);
        int w_new = pool_held_new(&t_new, info.hit_addrs[i] + 16, 16);
        if (w_old != w_new || w_new != r_new) mismatches++;
    }

    // 2. Gap misses + step-count regression assertion
    pidx_sort_new(&t_new);
    pidx_sort_old(&t_old);
    pt_reset_counters(&t_new);
    pt_reset_counters(&t_old);
    for (int i = 0; i < info.ngaps; i++) {
        int r_old = pool_held_old(&t_old, info.gap_addrs[i], 64);
        int r_new = pool_held_new(&t_new, info.gap_addrs[i], 64);
        if (r_old != -1 || r_new != -1) mismatches++;
        if (t_old.plast != t_new.plast) mismatches++;
    }
    // Bounded walk must take 0 backward steps on gap misses (old linear fallback takes N * ngaps).
    CHECK("gap misses take 0 backward-walk steps with g_pidx_max_hi", t_new.walk_steps == 0);
    CHECK("reference linear fallback indeed scanned O(N) on gap misses", t_old.walk_steps == (uint64_t)t_old.npool * (uint64_t)info.ngaps);

    // 3. Before-first and past-end misses + overflow protection
    const uint64_t edge_addrs[] = {0, info.first_lo - 4096, info.last_hi, info.last_hi + 0x100000, UINT64_MAX - 8, UINT64_MAX};
    const uint64_t edge_lens[] = {0, 1, 64, MTL_LEN_UNKNOWN, UINT64_MAX - 16};
    pt_reset_counters(&t_new);
    for (size_t a = 0; a < sizeof edge_addrs / sizeof *edge_addrs; a++) {
        for (size_t l = 0; l < sizeof edge_lens / sizeof *edge_lens; l++) {
            int r_old = pool_held_old(&t_old, edge_addrs[a], edge_lens[l]);
            int r_new = pool_held_new(&t_new, edge_addrs[a], edge_lens[l]);
            if (r_old != -1 || r_new != -1) mismatches++;
        }
    }
    CHECK("before-first/past-end/overflow misses take 0 backward-walk steps", t_new.walk_steps == 0);

    // 4. pool_find_ex_pc misses: verify at most 1 base lookup and 0 vseg_contig_locked calls
    pt_reset_counters(&t_new);
    for (int i = 0; i < info.ngaps; i++) {
        uint64_t prev_base = t_new.base_lookups;
        uint64_t prev_vseg = t_new.vseg_calls;
        int r_old = pool_find_ex_pc_old(&t_old, info.gap_addrs[i], 64);
        int r_new = pool_find_ex_pc_new(&t_new, info.gap_addrs[i], 64);
        if (r_old != -1 || r_new != -1) mismatches++;
        if (t_new.base_lookups - prev_base > 1 || t_new.vseg_calls != prev_vseg) mismatches++;
    }
    CHECK("pool_find_ex_pc skips vseg_contig_locked on misses", t_new.vseg_calls == 0);
    CHECK("pool_find_ex_pc executes at most 1 base lookup per miss", t_new.base_lookups == (uint64_t)info.ngaps);
    CHECK("pool_find_ex_pc takes 0 backward-walk steps on misses", t_new.walk_steps == 0);

    // 5. REACH_SPAN collisions (skip_span=1 must find base virtual segment, not REACH_SPAN)
    const uintptr_t span_probes[] = {
        info.span_seg0_lo + 0x1000,
        info.span_seg1_lo + 0x1000,
        info.span_seg2_lo + 0x1000,
        info.span_seg2_lo + (3u << 20),
    };
    for (size_t i = 0; i < sizeof span_probes / sizeof *span_probes; i++) {
        t_old.plast = -1;
        t_new.plast = -1;
        int b_old = pool_held_base_old(&t_old, span_probes[i], 64);
        int b_new = pool_held_base_new(&t_new, span_probes[i], 64);
        if (b_old != b_new || b_new < 0 || t_new.pools[b_new].reach == REACH_SPAN) mismatches++;

        uintptr_t lo_o = 0, hi_o = 0, lo_n = 0, hi_n = 0;
        int bi_o = -1, bi_n = -1;
        int v_old = vseg_contig_locked_old(&t_old, span_probes[i], &lo_o, &hi_o, &bi_o);
        int v_new = vseg_contig_locked_new(&t_new, span_probes[i], &lo_n, &hi_n, &bi_n);
        if (v_old != v_new || lo_o != lo_n || hi_o != hi_n || bi_o != bi_n) mismatches++;
    }

    // Cross-segment lookup through pool_find_ex_pc hits the covering REACH_SPAN
    {
        int r_old = pool_find_ex_pc_old(&t_old, info.span_seg0_lo + (3u << 20), 2u << 20);
        int r_new = pool_find_ex_pc_new(&t_new, info.span_seg0_lo + (3u << 20), 2u << 20);
        if (r_old != r_new || r_new < 0 || t_new.pools[r_new].reach != REACH_SPAN) mismatches++;
    }

    // 6. Nested pools: querying past inner_hi inside [outer_lo, outer_hi) must find outer pool
    {
        uintptr_t after_inner = info.nested_inner_hi + 4096;
        t_old.plast = -1;
        t_new.plast = -1;
        pt_reset_counters(&t_new);
        int r_old = pool_held_old(&t_old, after_inner, 64);
        int r_new = pool_held_new(&t_new, after_inner, 64);
        if (r_old != r_new || r_new < 0 || t_new.pools[r_new].lo != info.nested_outer_lo) mismatches++;
        CHECK("nested pool hit walks past inner pool in <= 2 steps", t_new.walk_steps <= 2);

        // Querying inside inner pool with len overflowing inner_hi but fitting outer_hi
        t_old.plast = -1;
        t_new.plast = -1;
        r_old = pool_held_old(&t_old, info.nested_inner_lo, (uint64_t)(info.nested_inner_hi - info.nested_inner_lo + 4096));
        r_new = pool_held_new(&t_new, info.nested_inner_lo, (uint64_t)(info.nested_inner_hi - info.nested_inner_lo + 4096));
        if (r_old != r_new || r_new < 0 || t_new.pools[r_new].lo != info.nested_outer_lo) mismatches++;
    }

    // 7. pool_wired_bytes_locked across the 3 virtual segments (seg0 res=1, seg1 res=0 covered by REACH_SPAN,
    //    seg2 res=0 half covered by REACH_SPAN -> expected 2.5 * 4 MiB = 10 MiB wired)
    {
        uintptr_t wlo = info.span_seg0_lo;
        uintptr_t whi = info.span_seg2_lo + (4u << 20);
        pt_reset_counters(&t_new);
        pt_reset_counters(&t_old);
        uint64_t w_old = pool_wired_bytes_locked_old(&t_old, wlo, whi);
        uint64_t w_new = pool_wired_bytes_locked_new(&t_new, wlo, whi);
        uint64_t want = (4u << 20) + (4u << 20) + (2u << 20);
        if (w_old != want || w_new != want) mismatches++;
        // Bounded walk checks only local entries overlapping cur, never scanning all N pools.
        CHECK("pool_wired_bytes_locked uses bounded walk instead of O(N) scan", t_new.walk_steps < 16);
    }

    char msg[128];
    snprintf(msg, sizeof msg, "N=%d zero equivalence mismatches", n_target);
    CHECK(msg, mismatches == 0);

    free_fixture(&info);
    pt_free(&t_old);
    pt_free(&t_new);
}

static void check_special_edge_cases(void) {
    // A. Empty table (N=0) and rebuild after invalidation
    pool_table t;
    pt_init(&t);
    CHECK("empty table pool_held returns -1", pool_held_new(&t, 0x1000, 16) == -1);
    CHECK("empty table vseg_contig_locked returns 0", !vseg_contig_locked_new(&t, 0x1000, NULL, NULL, NULL));
    CHECK("empty table pool_find_ex_pc returns -1", pool_find_ex_pc_new(&t, 0x1000, 16) == -1);
    CHECK("empty table pool_wired_bytes_locked returns 0", pool_wired_bytes_locked_new(&t, 0x1000, 0x2000) == 0);

    // B. vseg_contig_locked with an enclosed shorter non-virtual pool inside a larger virtual segment:
    //    g_pidx_max_hi[k] > addr must continue past the shorter pool to find the enclosing virtual segment.
    int v_outer = pt_add(&t, 0x200000000ull, 0x200400000ull, 1, REACH_SHORT, NVN_MEMORY_POOL_FLAGS_VIRTUAL);
    pt_add(&t, 0x200010000ull, 0x200020000ull, 1, REACH_END, 0);   // enclosed shorter pool
    uintptr_t clo = 0, chi = 0;
    int bi = -1;
    int found = vseg_contig_locked_new(&t, 0x200030000ull, &clo, &chi, &bi);
    CHECK("vseg_contig_locked finds enclosing virtual segment past enclosed shorter pool",
          found && bi == v_outer && clo == 0x200000000ull && chi == 0x200400000ull);

    // C. Orphan REACH_SPAN fallback in pool_find_ex_pc when no base pool holds addr
    pt_clear(&t);
    int orphan = pt_add(&t, 0x300000000ull, 0x300100000ull, 1, REACH_SPAN, NVN_MEMORY_POOL_FLAGS_VIRTUAL);
    pt_reset_counters(&t);
    int res = pool_find_ex_pc_new(&t, 0x300001000ull, 64);
    CHECK("pool_find_ex_pc still finds orphan REACH_SPAN via bounded fallback",
          res == orphan && t.vseg_calls == 0 && t.base_lookups == 1);

    // D. Rebuild after growth and shrink (0 -> 300 -> 10)
    pt_clear(&t);
    for (int i = 0; i < 300; i++) {
        uintptr_t base = 0x400000000ull + (uintptr_t)i * 0x20000ull;
        pt_add(&t, base, base + 0x10000ull, 1, REACH_END, 0);
    }
    CHECK("grown table finds entry 299", pool_held_new(&t, 0x400000000ull + 299ull * 0x20000ull + 128, 64) >= 0);
    t.npool = 10;
    t.pidx_ok = 0;
    t.plast = -1;
    CHECK("shrunk table misses removed entry 299", pool_held_new(&t, 0x400000000ull + 299ull * 0x20000ull + 128, 64) == -1);
    CHECK("shrunk table still finds entry 5", pool_held_new(&t, 0x400000000ull + 5ull * 0x20000ull + 128, 64) >= 0);

    pt_free(&t);
}

typedef struct {
    double single_miss_old_ns;
    double single_miss_new_ns;
    double find_miss_old_ns;
    double find_miss_new_ns;
    double span_coll_old_ns;
    double span_coll_new_ns;
    double nested_hit_old_ns;
    double nested_hit_new_ns;
    double ord_hit_old_ns;
    double ord_hit_new_ns;
} bench_res;

static volatile int g_sink;

static bench_res run_benchmark(int n_target, int iters) {
    pool_table t_old, t_new;
    pt_init(&t_old);
    pt_init(&t_new);
    fixture_info info;
    build_fixture(&t_old, &t_new, n_target, &info);
    if (info.ngaps <= 0 || info.nhits <= 0) abort();
    pidx_sort_old(&t_old);
    pidx_sort_new(&t_new);

    bench_res r;
    memset(&r, 0, sizeof r);
    int acc = 0;

    // 1. Single miss (pool_held_impl)
    {
        uint64_t t0 = now_ns();
        for (int i = 0; i < iters; i++) acc += pool_held_old(&t_old, info.gap_addrs[i % info.ngaps], 64);
        uint64_t t1 = now_ns();
        r.single_miss_old_ns = (double)(t1 - t0) / (double)iters;

        t0 = now_ns();
        for (int i = 0; i < iters; i++) acc += pool_held_new(&t_new, info.gap_addrs[i % info.ngaps], 64);
        t1 = now_ns();
        r.single_miss_new_ns = (double)(t1 - t0) / (double)iters;
    }

    // 2. Double-scan miss (pool_find_ex_pc)
    {
        uint64_t t0 = now_ns();
        for (int i = 0; i < iters; i++) acc += pool_find_ex_pc_old(&t_old, info.gap_addrs[i % info.ngaps], 64);
        uint64_t t1 = now_ns();
        r.find_miss_old_ns = (double)(t1 - t0) / (double)iters;

        t0 = now_ns();
        for (int i = 0; i < iters; i++) acc += pool_find_ex_pc_new(&t_new, info.gap_addrs[i % info.ngaps], 64);
        t1 = now_ns();
        r.find_miss_new_ns = (double)(t1 - t0) / (double)iters;
    }

    // 3. REACH_SPAN collision (pool_held_base with cold g_plast inside REACH_SPAN starting at s0 + 0x1000)
    {
        uintptr_t a = info.span_seg0_lo + 0x2000;
        uint64_t t0 = now_ns();
        for (int i = 0; i < iters; i++) { t_old.plast = -1; acc += pool_held_base_old(&t_old, a, 64); }
        uint64_t t1 = now_ns();
        r.span_coll_old_ns = (double)(t1 - t0) / (double)iters;

        t0 = now_ns();
        for (int i = 0; i < iters; i++) { t_new.plast = -1; acc += pool_held_base_new(&t_new, a, 64); }
        t1 = now_ns();
        r.span_coll_new_ns = (double)(t1 - t0) / (double)iters;
    }

    // 4. Nested pool hit (after inner_hi inside outer pool, cold g_plast)
    {
        uintptr_t a = info.nested_inner_hi + 4096;
        uint64_t t0 = now_ns();
        for (int i = 0; i < iters; i++) { t_old.plast = -1; acc += pool_held_old(&t_old, a, 64); }
        uint64_t t1 = now_ns();
        r.nested_hit_old_ns = (double)(t1 - t0) / (double)iters;

        t0 = now_ns();
        for (int i = 0; i < iters; i++) { t_new.plast = -1; acc += pool_held_new(&t_new, a, 64); }
        t1 = now_ns();
        r.nested_hit_new_ns = (double)(t1 - t0) / (double)iters;
    }

    // 5. Ordinary hit (cold g_plast)
    {
        uint64_t t0 = now_ns();
        for (int i = 0; i < iters; i++) { t_old.plast = -1; acc += pool_held_old(&t_old, info.hit_addrs[i % info.nhits], 64); }
        uint64_t t1 = now_ns();
        r.ord_hit_old_ns = (double)(t1 - t0) / (double)iters;

        t0 = now_ns();
        for (int i = 0; i < iters; i++) { t_new.plast = -1; acc += pool_held_new(&t_new, info.hit_addrs[i % info.nhits], 64); }
        t1 = now_ns();
        r.ord_hit_new_ns = (double)(t1 - t0) / (double)iters;
    }

    g_sink = acc;
    free_fixture(&info);
    pt_free(&t_old);
    pt_free(&t_new);
    return r;
}

int main(int argc, char **argv) {
    int do_bench = 0;
    int check_perf = 0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--bench")) do_bench = 1;
        else if (!strcmp(argv[i], "--check-perf")) { do_bench = 1; check_perf = 1; }
    }

    const int sizes[] = {256, 1760, 4096};
    for (size_t i = 0; i < sizeof sizes / sizeof *sizes; i++) {
        check_equivalence_at_n(sizes[i]);
    }
    check_special_edge_cases();

    if (do_bench) {
        const int iters = 200000;
        printf("\nBenchmark (%d iters per scenario):\n", iters);
        printf("%-6s | %-18s | %10s | %10s | %8s\n", "N", "Scenario", "Old (ns)", "New (ns)", "Speedup");
        printf("-------+--------------------+------------+------------+---------\n");
        for (size_t i = 0; i < sizeof sizes / sizeof *sizes; i++) {
            int n = sizes[i];
            bench_res r = run_benchmark(n, iters);
            printf("%-6d | %-18s | %10.1f | %10.1f | %7.2fx\n", n, "single miss", r.single_miss_old_ns, r.single_miss_new_ns, r.single_miss_old_ns / r.single_miss_new_ns);
            printf("%-6d | %-18s | %10.1f | %10.1f | %7.2fx\n", n, "pool_find_ex_pc", r.find_miss_old_ns, r.find_miss_new_ns, r.find_miss_old_ns / r.find_miss_new_ns);
            printf("%-6d | %-18s | %10.1f | %10.1f | %7.2fx\n", n, "REACH_SPAN coll.", r.span_coll_old_ns, r.span_coll_new_ns, r.span_coll_old_ns / r.span_coll_new_ns);
            printf("%-6d | %-18s | %10.1f | %10.1f | %7.2fx\n", n, "nested hit", r.nested_hit_old_ns, r.nested_hit_new_ns, r.nested_hit_old_ns / r.nested_hit_new_ns);
            printf("%-6d | %-18s | %10.1f | %10.1f | %7.2fx\n", n, "ordinary hit", r.ord_hit_old_ns, r.ord_hit_new_ns, r.ord_hit_old_ns / r.ord_hit_new_ns);
            if (check_perf && n == 1760) {
                CHECK("N=1760 single-miss latency < 120 ns", r.single_miss_new_ns < 120.0);
                CHECK("N=1760 pool_find_ex_pc miss latency < 120 ns", r.find_miss_new_ns < 120.0);
            }
        }
    }

    printf("t_pidx_bounds: %d checks, %d failed\n", g_checks, g_failed);
    return g_failed != 0;
}
