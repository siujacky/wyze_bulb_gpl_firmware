/*
 * thingino-accel - Open Source NNA Library for Ingenic T41/T31
 *
 * NNA device interface - /dev/soc-nna direct mmap (cached nmem + WC ORAM)
 *
 * Uses soc-nna.ko's native mmap():
 *   - ORAM   (0x12620000, 384 KB) -> _CACHE_UNCACHED_ACCELERATED (write-combining)
 *   - DESRAM (0x12500000,  32 KB) -> _CACHE_UNCACHED_ACCELERATED
 *   - nmem   (cmdline nmem=8M@0x07800000) -> _CACHE_CACHABLE_WB_WA (full L1/L2 cache!)
 *
 * Avoids IOCTL_SOC_NNA_MALLOC (which calls dma_alloc_coherent from Linux RAM
 * and runs SetPageReserved on KSEG1 addresses in older 4.4 SDK drivers).
 *
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <unistd.h>

#include "nna.h"
#include "device_internal.h"

#define NNA_DEVICE_PATH      "/dev/soc-nna"
#define SOC_NNA_MAGIC        'c'
#define IOCTL_SOC_NNA_VERSION _IOWR(SOC_NNA_MAGIC, 6, int)

#define L2CACHE_SIZE_PADDR   0x12200000
#define L2CACHE_SIZE_OFFSET  0x60
#define ORAM_BASE_ADDR       0x12600000
#define NNDMA_IO_PADDR       0x12508000
#define NNDMA_IO_SIZE        0x20
#define NNDMA_DESRAM_PADDR   0x12500000
#define NNDMA_DESRAM_SIZE    0x8000
#define MXU_SCRATCH_SIZE     0x1000

static int g_nna_quiet = 0;

void nna_set_quiet(int quiet) {
    g_nna_quiet = quiet;
}

int nna_get_quiet(void) {
    return g_nna_quiet;
}

static int get_nmem_info(uint32_t *size, uint32_t *paddr) {
    char cmdline[4096];
    FILE *fp = fopen("/proc/cmdline", "r");
    if (!fp) {
        fprintf(stderr, "get_nmem_info: open /proc/cmdline failed\n");
        return -1;
    }

    size_t read_size = fread(cmdline, 1, sizeof(cmdline) - 1, fp);
    fclose(fp);
    if (read_size == 0) {
        fprintf(stderr, "get_nmem_info: empty /proc/cmdline\n");
        return -1;
    }
    cmdline[read_size] = '\0';

    char *nmem_str = strstr(cmdline, "nmem=");
    if (!nmem_str) {
        fprintf(stderr, "get_nmem_info: nmem= not found in /proc/cmdline\n");
        return -1;
    }

    uint32_t nmem_size = 0;
    uint32_t nmem_addr = 0;
    char unit = 0;
    if (sscanf(nmem_str, "nmem=%u%c@%x", &nmem_size, &unit, &nmem_addr) == 3) {
        if (unit == 'M' || unit == 'm') {
            nmem_size <<= 20;
        } else if (unit == 'K' || unit == 'k') {
            nmem_size <<= 10;
        } else {
            return -1;
        }
    } else {
        return -1;
    }

    if (nmem_addr == 0 || nmem_size == 0) {
        fprintf(stderr, "get_nmem_info: invalid nmem size=%u addr=0x%08x\n", nmem_size, nmem_addr);
        return -1;
    }

    *size = nmem_size;
    *paddr = nmem_addr;
    return 0;
}

static struct {
    int fd;
    int memfd;
    int initialized;
    uint32_t version;
    void *l2cache_size_vaddr;
    void *nndma_io_mapped;
    void *nndma_desram_mapped;
    void *oram_mapped;
    uint32_t oram_pbase;
    uint32_t oram_size;
    void *nmem_mapped;
    uint32_t nmem_pbase;
    uint32_t nmem_size;
    /* Slices inside nmem_mapped */
    void *ddr_mapped;
    uint32_t ddr_pbase;
    uint32_t ddr_size;
    void *pool_mapped;
    uint32_t pool_pbase;
    size_t pool_size;
    void *mxu_scratch;
} g_nna_dev = {
    .fd = -1,
    .memfd = -1,
};

int nna_init(void) {
    if (g_nna_dev.initialized) {
        return NNA_SUCCESS;
    }

    /* Open /dev/soc-nna first: enables NNA clock and CP0 ST0_CU2 (MXUv3) */
    g_nna_dev.fd = open(NNA_DEVICE_PATH, O_RDWR);
    if (g_nna_dev.fd < 0) {
        fprintf(stderr, "Error: %s open failed: %s\n", NNA_DEVICE_PATH, strerror(errno));
        return NNA_ERROR_DEVICE;
    }

    /* Open /dev/mem for L2 cache size register and NNDMA I/O registers */
    g_nna_dev.memfd = open("/dev/mem", O_RDWR | O_SYNC);
    if (g_nna_dev.memfd < 0) {
        fprintf(stderr, "Error: /dev/mem open failed: %s\n", strerror(errno));
        close(g_nna_dev.fd);
        g_nna_dev.fd = -1;
        return NNA_ERROR_DEVICE;
    }

    /* Step 1: Read L2 cache size register to compute ORAM physical base & size */
    g_nna_dev.l2cache_size_vaddr = mmap(NULL, 0x1000, PROT_READ | PROT_WRITE,
                                        MAP_SHARED, g_nna_dev.memfd, L2CACHE_SIZE_PADDR);
    if (g_nna_dev.l2cache_size_vaddr == MAP_FAILED) {
        g_nna_dev.l2cache_size_vaddr = NULL;
        fprintf(stderr, "Error: l2cache_size mmap failed: %s\n", strerror(errno));
        goto cleanup_devices;
    }

    uint32_t l2cache_gpio = *(volatile uint32_t *)((char *)g_nna_dev.l2cache_size_vaddr + L2CACHE_SIZE_OFFSET);
    uint32_t l2cache_bits = (l2cache_gpio >> 10) & 0x7;
    uint32_t l2cache_size_val;
    switch (l2cache_bits) {
        case 1: l2cache_size_val = 0x20000; break;   /* 128 KB */
        case 2: l2cache_size_val = 0x40000; break;   /* 256 KB */
        case 3: l2cache_size_val = 0x80000; break;   /* 512 KB */
        case 4: l2cache_size_val = 0x100000; break;  /* 1 MB */
        default: l2cache_size_val = 0x20000; break;  /* T41NQ default 128 KB */
    }

    /* T41 has 512 KB total L2+ORAM: 128 KB L2 -> 384 KB ORAM at 0x12620000 */
    g_nna_dev.oram_pbase = ORAM_BASE_ADDR + l2cache_size_val;
    if (l2cache_size_val < 0x80000) {
        g_nna_dev.oram_size = 0x80000 - l2cache_size_val;
    } else {
        g_nna_dev.oram_pbase = ORAM_BASE_ADDR + 0x20000;
        g_nna_dev.oram_size = 0x60000;
    }

    /* Step 2: Map NNDMA I/O registers via /dev/mem */
    g_nna_dev.nndma_io_mapped = mmap(NULL, NNDMA_IO_SIZE, PROT_READ | PROT_WRITE,
                                     MAP_SHARED, g_nna_dev.memfd, NNDMA_IO_PADDR);
    if (g_nna_dev.nndma_io_mapped == MAP_FAILED) {
        g_nna_dev.nndma_io_mapped = NULL;
        fprintf(stderr, "Error: NNDMA IO mmap failed: %s\n", strerror(errno));
        goto cleanup_l2cache;
    }

    /* Step 3: Map NNDMA DESRAM via /dev/soc-nna (_CACHE_UNCACHED_ACCELERATED) */
    g_nna_dev.nndma_desram_mapped = mmap(NULL, NNDMA_DESRAM_SIZE, PROT_READ | PROT_WRITE,
                                         MAP_SHARED, g_nna_dev.fd, NNDMA_DESRAM_PADDR);
    if (g_nna_dev.nndma_desram_mapped == MAP_FAILED) {
        g_nna_dev.nndma_desram_mapped = mmap(NULL, NNDMA_DESRAM_SIZE, PROT_READ | PROT_WRITE,
                                             MAP_SHARED, g_nna_dev.memfd, NNDMA_DESRAM_PADDR);
    }
    if (g_nna_dev.nndma_desram_mapped == MAP_FAILED) {
        g_nna_dev.nndma_desram_mapped = NULL;
        fprintf(stderr, "Error: NNDMA DESRAM mmap failed: %s\n", strerror(errno));
        goto cleanup_nndma_io;
    }

    /* Step 4: Map ORAM via /dev/soc-nna (_CACHE_UNCACHED_ACCELERATED) */
    g_nna_dev.oram_mapped = mmap(NULL, g_nna_dev.oram_size, PROT_READ | PROT_WRITE,
                                 MAP_SHARED, g_nna_dev.fd, g_nna_dev.oram_pbase);
    if (g_nna_dev.oram_mapped == MAP_FAILED) {
        g_nna_dev.oram_mapped = mmap(NULL, g_nna_dev.oram_size, PROT_READ | PROT_WRITE,
                                     MAP_SHARED, g_nna_dev.memfd, g_nna_dev.oram_pbase);
    }
    if (g_nna_dev.oram_mapped == MAP_FAILED) {
        g_nna_dev.oram_mapped = NULL;
        fprintf(stderr, "Error: ORAM mmap paddr=0x%08x size=0x%08x failed: %s\n",
                g_nna_dev.oram_pbase, g_nna_dev.oram_size, strerror(errno));
        goto cleanup_nndma_desram;
    }

    /* Step 5: Query NNA hardware version */
    struct {
        uint32_t version_buf;
        uint32_t nmem_extension_buf;
        uint32_t nmem_paddr;
        uint32_t nmem_size;
    } version_info;
    memset(&version_info, 0, sizeof(version_info));
    if (ioctl(g_nna_dev.fd, IOCTL_SOC_NNA_VERSION, &version_info) == 0 && version_info.version_buf != 0) {
        g_nna_dev.version = version_info.version_buf;
    } else {
        g_nna_dev.version = 0x41;
    }

    /* Step 6: Parse & map dedicated nmem via /dev/soc-nna (_CACHE_CACHABLE_WB_WA) */
    if (get_nmem_info(&g_nna_dev.nmem_size, &g_nna_dev.nmem_pbase) < 0) {
        goto cleanup_oram;
    }
    if (g_nna_dev.nmem_size < 2 * 1024 * 1024) {
        fprintf(stderr, "Error: nmem too small (%u bytes)\n", g_nna_dev.nmem_size);
        goto cleanup_oram;
    }

    g_nna_dev.nmem_mapped = mmap(NULL, g_nna_dev.nmem_size, PROT_READ | PROT_WRITE,
                                 MAP_SHARED, g_nna_dev.fd, g_nna_dev.nmem_pbase);
    if (g_nna_dev.nmem_mapped == MAP_FAILED) {
        g_nna_dev.nmem_mapped = NULL;
        fprintf(stderr, "Error: nmem mmap via /dev/soc-nna paddr=0x%08x size=%u failed: %s\n",
                g_nna_dev.nmem_pbase, g_nna_dev.nmem_size, strerror(errno));
        goto cleanup_oram;
    }

    /* Partition nmem into:
     *   [0 .. weights_size)               -> DDR weights buffer (2.5 MB on 8 MB nmem)
     *   [weights_size .. nmem_size - 4KB) -> Dynamic tensor pool (5.5 MB on 8 MB nmem)
     *   [nmem_size - 4KB .. nmem_size)    -> Dedicated MXU init scratch page
     */
    uint32_t weights_size = (g_nna_dev.nmem_size >= 8 * 1024 * 1024)
                            ? (2560U * 1024U)
                            : ((g_nna_dev.nmem_size / 3U) & ~0xFFFU);

    g_nna_dev.ddr_mapped  = g_nna_dev.nmem_mapped;
    g_nna_dev.ddr_pbase   = g_nna_dev.nmem_pbase;
    g_nna_dev.ddr_size    = weights_size;

    g_nna_dev.pool_mapped = (uint8_t *)g_nna_dev.nmem_mapped + weights_size;
    g_nna_dev.pool_pbase  = g_nna_dev.nmem_pbase + weights_size;
    g_nna_dev.pool_size   = g_nna_dev.nmem_size - weights_size - MXU_SCRATCH_SIZE;

    g_nna_dev.mxu_scratch = (uint8_t *)g_nna_dev.nmem_mapped + (g_nna_dev.nmem_size - MXU_SCRATCH_SIZE);
    memset(g_nna_dev.mxu_scratch, 0, MXU_SCRATCH_SIZE);

    g_nna_dev.initialized = 1;
    nna_mem_pool_reset();

    if (!g_nna_quiet) {
        fprintf(stderr, "NNA: T41 v0x%02x ready | ORAM %u KB @ 0x%08x | nmem %u MB @ 0x%08x (WB_WA cached: %u KB weights + %u KB pool)\n",
                g_nna_dev.version,
                g_nna_dev.oram_size / 1024, g_nna_dev.oram_pbase,
                g_nna_dev.nmem_size / (1024 * 1024), g_nna_dev.nmem_pbase,
                g_nna_dev.ddr_size / 1024, (unsigned)(g_nna_dev.pool_size / 1024));
    }

    return NNA_SUCCESS;

cleanup_oram:
    if (g_nna_dev.oram_mapped) {
        munmap(g_nna_dev.oram_mapped, g_nna_dev.oram_size);
        g_nna_dev.oram_mapped = NULL;
    }
cleanup_nndma_desram:
    if (g_nna_dev.nndma_desram_mapped) {
        munmap(g_nna_dev.nndma_desram_mapped, NNDMA_DESRAM_SIZE);
        g_nna_dev.nndma_desram_mapped = NULL;
    }
cleanup_nndma_io:
    if (g_nna_dev.nndma_io_mapped) {
        munmap(g_nna_dev.nndma_io_mapped, NNDMA_IO_SIZE);
        g_nna_dev.nndma_io_mapped = NULL;
    }
cleanup_l2cache:
    if (g_nna_dev.l2cache_size_vaddr) {
        munmap(g_nna_dev.l2cache_size_vaddr, 0x1000);
        g_nna_dev.l2cache_size_vaddr = NULL;
    }
cleanup_devices:
    if (g_nna_dev.memfd >= 0) { close(g_nna_dev.memfd); g_nna_dev.memfd = -1; }
    if (g_nna_dev.fd >= 0)    { close(g_nna_dev.fd);    g_nna_dev.fd = -1; }
    return NNA_ERROR_INIT;
}

void nna_deinit(void) {
    if (!g_nna_dev.initialized) {
        return;
    }

    nna_mem_pool_reset();

    if (g_nna_dev.nmem_mapped) {
        munmap(g_nna_dev.nmem_mapped, g_nna_dev.nmem_size);
        g_nna_dev.nmem_mapped = NULL;
    }
    g_nna_dev.ddr_mapped = NULL;
    g_nna_dev.ddr_size = 0;
    g_nna_dev.pool_mapped = NULL;
    g_nna_dev.pool_size = 0;
    g_nna_dev.mxu_scratch = NULL;

    if (g_nna_dev.oram_mapped) {
        munmap(g_nna_dev.oram_mapped, g_nna_dev.oram_size);
        g_nna_dev.oram_mapped = NULL;
    }
    if (g_nna_dev.nndma_desram_mapped) {
        munmap(g_nna_dev.nndma_desram_mapped, NNDMA_DESRAM_SIZE);
        g_nna_dev.nndma_desram_mapped = NULL;
    }
    if (g_nna_dev.nndma_io_mapped) {
        munmap(g_nna_dev.nndma_io_mapped, NNDMA_IO_SIZE);
        g_nna_dev.nndma_io_mapped = NULL;
    }
    if (g_nna_dev.l2cache_size_vaddr) {
        munmap(g_nna_dev.l2cache_size_vaddr, 0x1000);
        g_nna_dev.l2cache_size_vaddr = NULL;
    }
    if (g_nna_dev.memfd >= 0) { close(g_nna_dev.memfd); g_nna_dev.memfd = -1; }
    if (g_nna_dev.fd >= 0)    { close(g_nna_dev.fd);    g_nna_dev.fd = -1; }

    g_nna_dev.initialized = 0;
}

int nna_get_hw_info(nna_hw_info_t *info) {
    if (!info) return NNA_ERROR_INVALID;
    if (!g_nna_dev.initialized) return NNA_ERROR_INIT;

    info->oram_vbase = (uint32_t)(uintptr_t)g_nna_dev.oram_mapped;
    info->oram_pbase = g_nna_dev.oram_pbase;
    info->oram_size  = g_nna_dev.oram_size;
    info->version    = g_nna_dev.version;
    return NNA_SUCCESS;
}

int nna_is_ready(void) { return g_nna_dev.initialized; }
const char *nna_get_version(void) { return "1.0.0-t41-nmem"; }

int nna_device_get_fd(void) { return g_nna_dev.fd; }
int nna_device_get_memfd(void) { return g_nna_dev.memfd; }
void *nna_device_get_oram(void) { return g_nna_dev.oram_mapped; }
uint32_t nna_device_get_oram_pbase(void) { return g_nna_dev.oram_pbase; }
uint32_t nna_device_get_oram_size(void) { return g_nna_dev.oram_size; }
void *nna_device_get_nndma_io(void) { return g_nna_dev.nndma_io_mapped; }
void *nna_device_get_nndma_desram(void) { return g_nna_dev.nndma_desram_mapped; }
void *nna_device_get_ddr(void) { return g_nna_dev.ddr_mapped; }
uint32_t nna_device_get_ddr_pbase(void) { return g_nna_dev.ddr_pbase; }
uint32_t nna_device_get_ddr_size(void) { return g_nna_dev.ddr_size; }
void *nna_device_get_nmem_pool(void) { return g_nna_dev.pool_mapped; }
uint32_t nna_device_get_nmem_pool_pbase(void) { return g_nna_dev.pool_pbase; }
size_t nna_device_get_nmem_pool_size(void) { return g_nna_dev.pool_size; }
uint32_t nna_device_get_nmem_pbase(void) { return g_nna_dev.nmem_pbase; }
uint32_t nna_device_get_nmem_size(void) { return g_nna_dev.nmem_size; }
void *nna_device_get_mxu_scratch(void) { return g_nna_dev.mxu_scratch; }

static int g_nna_lock_fd = -1;

int nna_lock(void) {
    if (g_nna_lock_fd < 0) {
        g_nna_lock_fd = open("/run/nna.lock", O_CREAT | O_RDWR | O_CLOEXEC, 0600);
        if (g_nna_lock_fd < 0) {
            g_nna_lock_fd = open("/tmp/nna.lock", O_CREAT | O_RDWR | O_CLOEXEC, 0600);
        }
    }
    if (g_nna_lock_fd >= 0) {
        while (flock(g_nna_lock_fd, LOCK_EX) < 0 && errno == EINTR) {}
    }
    return NNA_SUCCESS;
}

int nna_unlock(void) {
    if (g_nna_lock_fd >= 0) {
        (void)flock(g_nna_lock_fd, LOCK_UN);
    }
    return NNA_SUCCESS;
}
