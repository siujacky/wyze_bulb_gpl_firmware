/*
 * thingino-accel - Cached nmem pool & ORAM memory allocator for Ingenic T41
 *
 * Allocates 64-byte aligned tensor buffers directly out of the kernel-reserved
 * `nmem` region mapped via /dev/soc-nna (_CACHE_CACHABLE_WB_WA). Zero Linux
 * kernel RAM is consumed and zero per-allocation mmap/ioctl calls are needed.
 *
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef __mips__
#include <sys/cachectl.h>
#endif

#include "nna.h"
#include "nna_memory.h"
#include "device_internal.h"

#define NNA_ALIGNMENT 64U
#define MAX_POOL_BLOCKS 128

struct pool_block {
    size_t offset;
    size_t size;
    int in_use;
};

static struct pool_block g_blocks[MAX_POOL_BLOCKS];
static int g_num_blocks = 0;
static int g_pool_ready = 0;

static struct {
    size_t total;
    size_t used;
    int initialized;
} g_oram = {0, 0, 0};

void nna_mem_pool_reset(void) {
    size_t pool_sz = nna_device_get_nmem_pool_size();
    g_num_blocks = 0;
    g_pool_ready = 0;
    if (pool_sz > 0 && nna_device_get_nmem_pool() != NULL) {
        g_blocks[0].offset = 0;
        g_blocks[0].size   = pool_sz;
        g_blocks[0].in_use = 0;
        g_num_blocks = 1;
        g_pool_ready = 1;
    }
    g_oram.total = 0;
    g_oram.used = 0;
    g_oram.initialized = 0;
}

static size_t align_up(size_t n, size_t align) {
    return (n + align - 1U) & ~(align - 1U);
}

void *nna_malloc(size_t size) {
    return nna_memalign(NNA_ALIGNMENT, size);
}

void *nna_memalign(size_t alignment, size_t size) {
    if (size == 0) return NULL;
    if (!g_pool_ready) {
        nna_mem_pool_reset();
        if (!g_pool_ready) {
            fprintf(stderr, "nna_malloc: nmem pool not initialized\n");
            return NULL;
        }
    }

    if (alignment < NNA_ALIGNMENT) alignment = NNA_ALIGNMENT;
    /* Reject non-power-of-two alignments or size_t overflow */
    if ((alignment & (alignment - 1U)) != 0 || size > SIZE_MAX - alignment) {
        return NULL;
    }
    size_t req = align_up(size, alignment);
    uint8_t *base = (uint8_t *)nna_device_get_nmem_pool();

    for (int i = 0; i < g_num_blocks; i++) {
        if (g_blocks[i].in_use) continue;
        if (g_blocks[i].offset > SIZE_MAX - alignment) continue;
        size_t aligned_off = align_up(g_blocks[i].offset, alignment);
        size_t pad = aligned_off - g_blocks[i].offset;
        if (pad > g_blocks[i].size || req > g_blocks[i].size - pad) continue;

        /* Split leading pad if non-zero and slots allow */
        if (pad > 0 && g_num_blocks + 1 < MAX_POOL_BLOCKS) {
            memmove(&g_blocks[i + 1], &g_blocks[i],
                    (size_t)(g_num_blocks - i) * sizeof(g_blocks[0]));
            g_blocks[i].size = pad;
            g_blocks[i].in_use = 0;
            g_blocks[i + 1].offset = aligned_off;
            g_blocks[i + 1].size -= pad;
            g_num_blocks++;
            i++;
        } else if (pad > 0) {
            continue;
        }

        size_t rem = g_blocks[i].size - req;
        if (rem >= NNA_ALIGNMENT && g_num_blocks + 1 < MAX_POOL_BLOCKS) {
            memmove(&g_blocks[i + 1], &g_blocks[i],
                    (size_t)(g_num_blocks - i) * sizeof(g_blocks[0]));
            g_blocks[i].size = req;
            g_blocks[i].in_use = 1;
            g_blocks[i + 1].offset = g_blocks[i].offset + req;
            g_blocks[i + 1].size = rem;
            g_blocks[i + 1].in_use = 0;
            g_num_blocks++;
        } else {
            g_blocks[i].in_use = 1;
        }

        return base + g_blocks[i].offset;
    }

    fprintf(stderr, "nna_malloc: out of nmem pool for %zu bytes (pool=%zu bytes)\n",
            req, nna_device_get_nmem_pool_size());
    return NULL;
}

void nna_free(void *ptr) {
    if (!ptr || !g_pool_ready) return;

    uint8_t *base = (uint8_t *)nna_device_get_nmem_pool();
    size_t pool_sz = nna_device_get_nmem_pool_size();
    if ((uint8_t *)ptr < base || (uint8_t *)ptr >= base + pool_sz) {
        return;
    }
    size_t off = (size_t)((uint8_t *)ptr - base);

    for (int i = 0; i < g_num_blocks; i++) {
        if (g_blocks[i].offset == off && g_blocks[i].in_use) {
            g_blocks[i].in_use = 0;
            /* Coalesce with next free block */
            if (i + 1 < g_num_blocks && !g_blocks[i + 1].in_use) {
                g_blocks[i].size += g_blocks[i + 1].size;
                memmove(&g_blocks[i + 1], &g_blocks[i + 2],
                        (size_t)(g_num_blocks - i - 2) * sizeof(g_blocks[0]));
                g_num_blocks--;
            }
            /* Coalesce with previous free block */
            if (i > 0 && !g_blocks[i - 1].in_use) {
                g_blocks[i - 1].size += g_blocks[i].size;
                memmove(&g_blocks[i], &g_blocks[i + 1],
                        (size_t)(g_num_blocks - i - 1) * sizeof(g_blocks[0]));
                g_num_blocks--;
            }
            return;
        }
    }
}

void *nna_get_paddr(void *vaddr) {
    if (!vaddr) return NULL;
    uint8_t *pool_base = (uint8_t *)nna_device_get_nmem_pool();
    size_t pool_sz = nna_device_get_nmem_pool_size();
    if (pool_base && (uint8_t *)vaddr >= pool_base && (uint8_t *)vaddr < pool_base + pool_sz) {
        size_t off = (size_t)((uint8_t *)vaddr - pool_base);
        return (void *)(uintptr_t)(nna_device_get_nmem_pool_pbase() + off);
    }
    uint8_t *ddr_base = (uint8_t *)nna_device_get_ddr();
    uint32_t ddr_sz = nna_device_get_ddr_size();
    if (ddr_base && (uint8_t *)vaddr >= ddr_base && (uint8_t *)vaddr < ddr_base + ddr_sz) {
        size_t off = (size_t)((uint8_t *)vaddr - ddr_base);
        return (void *)(uintptr_t)(nna_device_get_ddr_pbase() + off);
    }
    return NULL;
}

void *nna_malloc_phys(size_t size, void **paddr_out) {
    void *vaddr = nna_malloc(size);
    if (!vaddr) {
        if (paddr_out) *paddr_out = NULL;
        return NULL;
    }
    if (paddr_out) {
        *paddr_out = nna_get_paddr(vaddr);
    }
    return vaddr;
}

static int oram_init(void) {
    if (g_oram.initialized) return 0;
    nna_hw_info_t hw_info;
    if (nna_get_hw_info(&hw_info) != NNA_SUCCESS) return -1;
    g_oram.total = hw_info.oram_size;
    g_oram.used = 0;
    g_oram.initialized = 1;
    return 0;
}

void *nna_oram_malloc(size_t size) {
    if (size == 0 || size > SIZE_MAX - NNA_ALIGNMENT) return NULL;
    if (oram_init() != 0) return NULL;
    uint8_t *oram = (uint8_t *)nna_device_get_oram();
    if (!oram) return NULL;
    size_t aligned_size = align_up(size, NNA_ALIGNMENT);
    if (aligned_size > g_oram.total || g_oram.used > g_oram.total - aligned_size) return NULL;
    void *ptr = (void *)(oram + g_oram.used);
    g_oram.used += aligned_size;
    return ptr;
}

void nna_oram_free(void *ptr) {
    (void)ptr;
}

int nna_oram_get_stats(size_t *total, size_t *used, size_t *free_out) {
    if (oram_init() != 0) return NNA_ERROR_INIT;
    if (total) *total = g_oram.total;
    if (used) *used = g_oram.used;
    if (free_out) *free_out = g_oram.total - g_oram.used;
    return NNA_SUCCESS;
}

void nna_cache_flush(void *ptr, size_t size) {
#ifdef __mips__
    if (!ptr || size == 0) return;
    char *p = (char *)ptr;
    size_t rem = size;
    while (rem > 0) {
        int chunk = (rem > (size_t)INT_MAX) ? INT_MAX : (int)rem;
        (void)cacheflush(p, chunk, DCACHE);
        p += chunk;
        rem -= (size_t)chunk;
    }
#else
    (void)ptr;
    (void)size;
#endif
}

void nna_cache_invalidate(void *ptr, size_t size) {
    nna_cache_flush(ptr, size);
}
