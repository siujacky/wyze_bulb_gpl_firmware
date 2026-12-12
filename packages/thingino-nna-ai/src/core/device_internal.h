/*
 * thingino-accel - Internal device interface (T41 nmem/ORAM mmap edition)
 *
 * SPDX-License-Identifier: MIT
 */

#ifndef THINGINO_ACCEL_DEVICE_INTERNAL_H
#define THINGINO_ACCEL_DEVICE_INTERNAL_H

#include <stddef.h>
#include <stdint.h>

/* Get /dev/soc-nna file descriptor */
int nna_device_get_fd(void);

/* Get /dev/mem file descriptor */
int nna_device_get_memfd(void);

/* Get ORAM mapped pointer and size */
void *nna_device_get_oram(void);
uint32_t nna_device_get_oram_pbase(void);
uint32_t nna_device_get_oram_size(void);

/* Get NNA DMA I/O registers */
void *nna_device_get_nndma_io(void);

/* Get NNA DMA descriptor RAM */
void *nna_device_get_nndma_desram(void);

/* Get DDR virtual/physical address & size (weights slice inside nmem) */
void *nna_device_get_ddr(void);
uint32_t nna_device_get_ddr_pbase(void);
uint32_t nna_device_get_ddr_size(void);

/* Get dedicated tensor pool slice inside cached nmem */
void *nna_device_get_nmem_pool(void);
uint32_t nna_device_get_nmem_pool_pbase(void);
size_t nna_device_get_nmem_pool_size(void);

/* Get full nmem physical address and size */
uint32_t nna_device_get_nmem_pbase(void);
uint32_t nna_device_get_nmem_size(void);

/* Get dedicated 4 KB scratch page inside nmem for MXU init */
void *nna_device_get_mxu_scratch(void);

/* Reset memory.c nmem pool allocator on init/deinit */
void nna_mem_pool_reset(void);

/* Quiet mode control (suppress verbose init prints) */
void nna_set_quiet(int quiet);
int nna_get_quiet(void);

#endif /* THINGINO_ACCEL_DEVICE_INTERNAL_H */
