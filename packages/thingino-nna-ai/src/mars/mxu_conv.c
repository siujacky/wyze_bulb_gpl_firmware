/**
 * @file mxu_conv.c
 * @brief MXUv3-accelerated convolution for Mars Runtime
 *
 * This file implements Conv2D using the Ingenic XBurst2 MXUv3 SIMD unit.
 * The MXUv3 is a 512-bit vector processing unit with 32 VPR registers,
 * enabling processing of 16 float32 values per instruction.
 *
 * ## MXUv3 Architecture (T41)
 *
 * - **32 VPR Registers**: Each 512-bit (64 bytes)
 *   - 16 x float32 per register
 *   - 64 x int8 per register
 * - **4 VSR Sum Registers**: Accumulator registers for MAC operations
 * - **Key Instructions Used**:
 *   - `LA0_VPR(reg, addr)`: Load 64 bytes to VPR register
 *   - `SA0_VPR(reg, addr)`: Store 64 bytes from VPR register
 *   - `VPR_MUL(dst, src)`: VPR[dst] = VPR[src] * VPR[dst] (elementwise)
 *   - `VPR_ADD(dst, src)`: VPR[dst] = VPR[src] + VPR[dst] (elementwise)
 *
 * ## Optimization Strategy
 *
 * The key insight is that Conv2D is **compute-bound** when weights are reused:
 *
 * ```
 * For each output position (oh, ow):
 *   1. Gather kernel window -> im2col buffer (once)
 *   2. For each output channel (oc):
 *      - Load weights for this channel
 *      - MXU dot product with im2col buffer
 *      - Store result
 * ```
 *
 * This gives O(kH * kW * in_C) gathers but O(kH * kW * in_C * out_C) MACs,
 * so weights are reused `out_C` times per spatial position.
 *
 * ## Performance Results
 *
 * | Config         | Scalar    | MXU      | Speedup |
 * |----------------|-----------|----------|---------|
 * | 3x3 Conv, 64ch | 35s       | 4s       | ~9x     |
 * | + ORAM weights | 4s        | 1.75s    | ~2.3x   |
 * | **Total**      | **35s**   | **1.75s**| **20x** |
 *
 * ## Memory Layout
 *
 * - **Input**: NHWC format [batch, height, width, channels]
 * - **Weights**: OHWI format [out_ch, kH, kW, in_ch]
 * - **Output**: NHWC format [batch, height, width, out_channels]
 *
 * NHWC is preferred because consecutive channels are contiguous in memory,
 * enabling efficient 64-byte aligned loads into VPR registers.
 *
 * @copyright 2025 OpenSensor Project
 * @license GPLv3
 */

#include <stdint.h>
#include <string.h>
#include <stdlib.h>
#include <stdio.h>
#include <pthread.h>

#ifdef __mips__
#include "mxuv3.h"

/*
 * Lightweight persistent 2-thread row dispatcher for dual-core T41 XBurst2.
 * Each core has its own independent 512-bit MXUv3 SIMD unit; the kernel
 * saves/restores MXUv3 state per thread on CONFIG_SMP=y.
 */
typedef struct {
    void (*fn)(const void *ctx, int oh_start, int oh_end);
    const void *ctx;
    int oh_start;
    int oh_end;
    int has_job;
    int done;
    int shutdown;
} mxu_worker_state_t;

static pthread_mutex_t g_mxu_mt_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_mxu_mt_wake = PTHREAD_COND_INITIALIZER;
static pthread_cond_t  g_mxu_mt_done = PTHREAD_COND_INITIALIZER;
static mxu_worker_state_t g_mxu_mt = {0};
static int g_mxu_mt_started = 0;

static void *mxu_worker_main(void *arg) {
    (void)arg;
    pthread_mutex_lock(&g_mxu_mt_lock);
    for (;;) {
        while (!g_mxu_mt.has_job && !g_mxu_mt.shutdown) {
            pthread_cond_wait(&g_mxu_mt_wake, &g_mxu_mt_lock);
        }
        if (g_mxu_mt.shutdown) break;
        void (*fn)(const void *, int, int) = g_mxu_mt.fn;
        const void *ctx = g_mxu_mt.ctx;
        int y0 = g_mxu_mt.oh_start;
        int y1 = g_mxu_mt.oh_end;
        g_mxu_mt.has_job = 0;
        pthread_mutex_unlock(&g_mxu_mt_lock);

        fn(ctx, y0, y1);

        pthread_mutex_lock(&g_mxu_mt_lock);
        g_mxu_mt.done = 1;
        pthread_cond_signal(&g_mxu_mt_done);
    }
    pthread_mutex_unlock(&g_mxu_mt_lock);
    return NULL;
}

static void mxu_mt_dispatch(void (*fn)(const void *, int, int),
                            const void *ctx, int out_h, int work_est) {
    if (out_h < 4 || work_est < 4096) {
        fn(ctx, 0, out_h);
        return;
    }
    pthread_mutex_lock(&g_mxu_mt_lock);
    if (!g_mxu_mt_started) {
        pthread_t tid;
        pthread_attr_t attr;
        pthread_attr_init(&attr);
        /* Ensure generous stack for 64-byte aligned im2col tile buffers (64 KB) */
        pthread_attr_setstacksize(&attr, 256 * 1024);
        pthread_attr_setdetachstate(&attr, PTHREAD_CREATE_DETACHED);
        if (pthread_create(&tid, &attr, mxu_worker_main, NULL) == 0) {
            g_mxu_mt_started = 1;
        }
        pthread_attr_destroy(&attr);
    }
    if (!g_mxu_mt_started) {
        pthread_mutex_unlock(&g_mxu_mt_lock);
        fn(ctx, 0, out_h);
        return;
    }
    int mid = out_h >> 1;
    g_mxu_mt.fn = fn;
    g_mxu_mt.ctx = ctx;
    g_mxu_mt.oh_start = mid;
    g_mxu_mt.oh_end = out_h;
    g_mxu_mt.done = 0;
    g_mxu_mt.has_job = 1;
    pthread_cond_signal(&g_mxu_mt_wake);
    pthread_mutex_unlock(&g_mxu_mt_lock);

    /* Main thread processes top half in parallel on the other XBurst2 core */
    fn(ctx, 0, mid);

    pthread_mutex_lock(&g_mxu_mt_lock);
    while (!g_mxu_mt.done) {
        pthread_cond_wait(&g_mxu_mt_done, &g_mxu_mt_lock);
    }
    pthread_mutex_unlock(&g_mxu_mt_lock);
}

/*
 * MXU Float32 inner product (dot product)
 * Uses VPR registers to process 16 floats at a time
 * Returns the scalar sum of element-wise products
 */
static inline float inner_product_mxu_f32(const float * __restrict in,
                                          const float * __restrict w,
                                          int count,
                                          float * __restrict scratch) {
    float sum = 0.0f;
    int i = 0;

    /* Process 16 floats at a time using VPR registers */
    for (; i + 16 <= count; i += 16) {
        /* Load input and weights into VPR registers */
        LA0_VPR(2, in + i);   /* VPR2 = input[i:i+16] */
        LA0_VPR(4, w + i);    /* VPR4 = weight[i:i+16] */

        /* Multiply: VPR2 = VPR4 * VPR2 */
        VPR_MUL(2, 4);

        /* Store result to scratch, then sum scalar */
        SA0_VPR(2, scratch);
        __asm__ __volatile__("sync" ::: "memory");

        /* Accumulate 16 products */
        for (int j = 0; j < 16; j++) {
            sum += scratch[j];
        }
    }

    /* Handle remaining elements with scalar code */
    for (; i < count; i++) {
        sum += in[i] * w[i];
    }

    return sum;
}

/*
 * Scalar fallback for small inner products
 */
static inline int32_t inner_product_scalar(const int8_t * __restrict in,
                                           const int8_t * __restrict w, int count) {
    int32_t sum = 0;
    int i = 0;

    /* Process 4 elements at a time */
    for (; i + 3 < count; i += 4) {
        sum += (int32_t)in[i] * (int32_t)w[i];
        sum += (int32_t)in[i+1] * (int32_t)w[i+1];
        sum += (int32_t)in[i+2] * (int32_t)w[i+2];
        sum += (int32_t)in[i+3] * (int32_t)w[i+3];
    }

    /* Handle remaining elements */
    for (; i < count; i++) {
        sum += (int32_t)in[i] * (int32_t)w[i];
    }

    return sum;
}

/*
 * MXU INT8 inner product (dot product) using S4MACSSB
 * Uses VPR registers to process 64 int8 values at a time (512-bit)
 * Returns the 32-bit sum of element-wise products
 *
 * OPTIMIZED VERSION:
 * - Uses 4-way loop unrolling (256 bytes per iteration)
 * - Uses 4 VPR pairs (VPR0-7) to hide load latency
 * - Single VSR accumulator (hardware handles 4 segments)
 * - No sync until final read
 */
static inline int32_t inner_product_mxu_int8(const int8_t * __restrict in,
                                             const int8_t * __restrict w,
                                             int count,
                                             int32_t * __restrict scratch) {
    int32_t sum = 0;
    int i = 0;

    /* Zero the VSR accumulator before starting */
    VSR_ZERO(0);

    /* Process 64 bytes at a time - simple path first */
    for (; i + 64 <= count; i += 64) {
        LA0_VPR(0, in + i);
        LA0_VPR(1, w + i);
        S4MACSSB(0, 0, 1);
    }

    /* Move accumulated sums from VSR0 to VPR8 and zero VSR0 */
    MFSUMZ(8, 0);

    /* Store VPR8 to scratch to read the 4 accumulated sums */
    SA0_VPR(8, scratch);
    __asm__ __volatile__("sync" ::: "memory");

    /* Sum the 4 segment accumulators at positions 0, 4, 8, 12 (stride=4) */
    sum = scratch[0] + scratch[4] + scratch[8] + scratch[12];

    /* Handle remaining elements with scalar code */
    for (; i < count; i++) {
        sum += (int32_t)in[i] * (int32_t)w[i];
    }

    return sum;
}

/*
 * MXUv3 INT8 convolution kernel with S4MACSSB acceleration
 *
 * Input format: NCHW (batch, channels, height, width)
 * Weight format: OIHW (out_ch, in_ch, kh, kw)
 * Output format: NCHW (batch, channels, height, width)
 *
 * Uses im2col to gather scattered NCHW data into contiguous buffer,
 * then processes with MXU for acceleration.
 */
void conv2d_int8_mxu(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale)
{
    float combined_scale = (in_scale * w_scale) / out_scale;

    /* Aligned scratch buffer for MXU output */
    int32_t scratch[16] __attribute__((aligned(64)));

    /* Weight size per output channel: in_c * kh * kw */
    int weight_per_oc = in_c * kh * kw;

    int out_plane = out_h * out_w;
    int in_plane = in_h * in_w;

    /*
     * Special fast path for 1x1 convolutions (pointwise)
     * No im2col needed - process 4 spatial positions at once
     */
    if (kh == 1 && kw == 1 && stride_h == 1 && stride_w == 1 && pad_top == 0 && pad_left == 0) {
        int8_t gather_stack[256] __attribute__((aligned(64)));
        int8_t *gather_buf = gather_stack;
        int heap_gather = 0;
        if (in_c > 256) {
            size_t gsz = ((size_t)in_c + 63U) & ~(size_t)63U;
            gather_buf = (int8_t *)aligned_alloc(64, gsz);
            if (!gather_buf) return;
            heap_gather = 1;
        }
        int use_mxu_1x1 = (in_c >= 64) && (((uintptr_t)weight & 31U) == 0) && ((in_c & 31) == 0);

        for (int pos = 0; pos < out_plane; pos++) {
            int oh = pos / out_w;
            int ow = pos % out_w;

            /* Gather in_c values for this position from scattered channels */
            for (int ic = 0; ic < in_c; ic++) {
                gather_buf[ic] = input[ic * in_plane + oh * in_w + ow];
            }

            /* Process 4 output channels at a time */
            int oc = 0;
            if (use_mxu_1x1) {
                for (; oc + 3 < out_c; oc += 4) {
                    const int8_t *w0 = weight + oc * in_c;
                    const int8_t *w1 = w0 + in_c;
                    const int8_t *w2 = w1 + in_c;
                    const int8_t *w3 = w2 + in_c;

                    VSR_ZERO(0); VSR_ZERO(1); VSR_ZERO(2); VSR_ZERO(3);
                    int i = 0;
                    for (; i + 64 <= in_c; i += 64) {
                        LA0_VPR(0, gather_buf + i);
                        LA0_VPR(1, w0 + i);
                        LA0_VPR(2, w1 + i);
                        LA0_VPR(3, w2 + i);
                        LA0_VPR(4, w3 + i);
                        S4MACSSB(0, 0, 1);
                        S4MACSSB(1, 0, 2);
                        S4MACSSB(2, 0, 3);
                        S4MACSSB(3, 0, 4);
                    }
                    /* Extract accumulated sums from VSR to VPR and zero VSR */
                    MFSUMZ(8, 0); MFSUMZ(9, 1); MFSUMZ(10, 2); MFSUMZ(11, 3);

                    /* Read each VPR with sync before reading
                     * S4MACSSB places segment sums at positions 0, 4, 8, 12 */
                    SA0_VPR(8, scratch);
                    __asm__ __volatile__("sync" ::: "memory");
                    int32_t s0 = scratch[0] + scratch[4] + scratch[8] + scratch[12];

                    SA0_VPR(9, scratch);
                    __asm__ __volatile__("sync" ::: "memory");
                    int32_t s1 = scratch[0] + scratch[4] + scratch[8] + scratch[12];

                    SA0_VPR(10, scratch);
                    __asm__ __volatile__("sync" ::: "memory");
                    int32_t s2 = scratch[0] + scratch[4] + scratch[8] + scratch[12];

                    SA0_VPR(11, scratch);
                    __asm__ __volatile__("sync" ::: "memory");
                    int32_t s3 = scratch[0] + scratch[4] + scratch[8] + scratch[12];

                    for (; i < in_c; i++) {
                        int8_t v = gather_buf[i];
                        s0 += (int32_t)v * (int32_t)w0[i];
                        s1 += (int32_t)v * (int32_t)w1[i];
                        s2 += (int32_t)v * (int32_t)w2[i];
                        s3 += (int32_t)v * (int32_t)w3[i];
                    }
                    if (bias) { s0 += bias[oc]; s1 += bias[oc+1]; s2 += bias[oc+2]; s3 += bias[oc+3]; }

                    int32_t r0 = (int32_t)(s0 * combined_scale + (s0 >= 0 ? 0.5f : -0.5f));
                    int32_t r1 = (int32_t)(s1 * combined_scale + (s1 >= 0 ? 0.5f : -0.5f));
                    int32_t r2 = (int32_t)(s2 * combined_scale + (s2 >= 0 ? 0.5f : -0.5f));
                    int32_t r3 = (int32_t)(s3 * combined_scale + (s3 >= 0 ? 0.5f : -0.5f));
                    r0 = r0 > 127 ? 127 : (r0 < -128 ? -128 : r0);
                    r1 = r1 > 127 ? 127 : (r1 < -128 ? -128 : r1);
                    r2 = r2 > 127 ? 127 : (r2 < -128 ? -128 : r2);
                    r3 = r3 > 127 ? 127 : (r3 < -128 ? -128 : r3);

                    output[oc * out_plane + pos] = (int8_t)r0;
                    output[(oc+1) * out_plane + pos] = (int8_t)r1;
                    output[(oc+2) * out_plane + pos] = (int8_t)r2;
                    output[(oc+3) * out_plane + pos] = (int8_t)r3;
                }
            }

            /* Remaining channels - scalar */
            for (; oc < out_c; oc++) {
                const int8_t *w_oc = weight + oc * in_c;
                int32_t sum = bias ? bias[oc] : 0;
                for (int i = 0; i < in_c; i++) {
                    sum += (int32_t)gather_buf[i] * (int32_t)w_oc[i];
                }
                float scaled = sum * combined_scale;
                int32_t result = (int32_t)(scaled + (scaled >= 0 ? 0.5f : -0.5f));
                result = result > 127 ? 127 : (result < -128 ? -128 : result);
                output[oc * out_plane + pos] = (int8_t)result;
            }
        }
        if (heap_gather) free(gather_buf);
        return;
    }

    /* im2col buffer for larger kernels (dynamic fallback prevents stack overflow) */
    int8_t im2col_stack[4096] __attribute__((aligned(64)));
    int8_t *im2col_buf = im2col_stack;
    int heap_im2col = 0;
    if (weight_per_oc > 4096) {
        size_t isz = ((size_t)weight_per_oc + 63U) & ~(size_t)63U;
        im2col_buf = (int8_t *)aligned_alloc(64, isz);
        if (!im2col_buf) return;
        heap_im2col = 1;
    }

    /* Check if we can use MXU (need >=64 bytes and 32-byte aligned per-oc weights for LA0_VPR) */
    int use_mxu = (weight_per_oc >= 64) && (((uintptr_t)weight & 31U) == 0) && ((weight_per_oc & 31) == 0);

    /* For stride=1 no-padding case, use optimized gather */
    int fast_gather = (stride_h == 1 && stride_w == 1 && pad_top == 0 && pad_left == 0);

    for (int oh = 0; oh < out_h; oh++) {
        for (int ow = 0; ow < out_w; ow++) {
            /* Gather kernel window ONCE per output position */
            int8_t *dst = im2col_buf;
            if (fast_gather && kw == 3) {
                /* Optimized 3x3: copy 3 bytes at a time */
                for (int ic = 0; ic < in_c; ic++) {
                    const int8_t *in_base = input + ic * in_plane + oh * in_w + ow;
                    for (int khi = 0; khi < kh; khi++) {
                        const int8_t *row = in_base + khi * in_w;
                        dst[0] = row[0]; dst[1] = row[1]; dst[2] = row[2];
                        dst += 3;
                    }
                }
            } else if (fast_gather) {
                for (int ic = 0; ic < in_c; ic++) {
                    const int8_t *in_base = input + ic * in_plane + oh * in_w + ow;
                    for (int khi = 0; khi < kh; khi++) {
                        const int8_t *row = in_base + khi * in_w;
                        for (int kwi = 0; kwi < kw; kwi++) {
                            *dst++ = row[kwi];
                        }
                    }
                }
            } else {
                for (int ic = 0; ic < in_c; ic++) {
                    const int8_t *in_ch = input + ic * in_plane;
                    for (int khi = 0; khi < kh; khi++) {
                        int ih = oh * stride_h - pad_top + khi;
                        for (int kwi = 0; kwi < kw; kwi++) {
                            int iw = ow * stride_w - pad_left + kwi;
                            if (ih >= 0 && ih < in_h && iw >= 0 && iw < in_w) {
                                *dst++ = in_ch[ih * in_w + iw];
                            } else {
                                *dst++ = 0;
                            }
                        }
                    }
                }
            }

            int out_pos = oh * out_w + ow;

            if (use_mxu) {
                /* Process 4 output channels at once using 4 VSR accumulators */
                int oc = 0;
                for (; oc + 3 < out_c; oc += 4) {
                    const int8_t *w0 = weight + oc * weight_per_oc;
                    const int8_t *w1 = w0 + weight_per_oc;
                    const int8_t *w2 = w1 + weight_per_oc;
                    const int8_t *w3 = w2 + weight_per_oc;

                    VSR_ZERO(0); VSR_ZERO(1); VSR_ZERO(2); VSR_ZERO(3);

                    int i = 0;
                    for (; i + 64 <= weight_per_oc; i += 64) {
                        LA0_VPR(0, im2col_buf + i);
                        LA0_VPR(1, w0 + i);
                        LA0_VPR(2, w1 + i);
                        LA0_VPR(3, w2 + i);
                        LA0_VPR(4, w3 + i);
                        S4MACSSB(0, 0, 1);
                        S4MACSSB(1, 0, 2);
                        S4MACSSB(2, 0, 3);
                        S4MACSSB(3, 0, 4);
                    }

                    /* Extract accumulated sums from VSR to VPR and zero VSR */
                    MFSUMZ(8, 0); MFSUMZ(9, 1); MFSUMZ(10, 2); MFSUMZ(11, 3);

                    /* Read each VPR with sync before reading
                     * S4MACSSB places segment sums at positions 0, 4, 8, 12 */
                    SA0_VPR(8, scratch);
                    __asm__ __volatile__("sync" ::: "memory");
                    int32_t s0 = scratch[0] + scratch[4] + scratch[8] + scratch[12];

                    SA0_VPR(9, scratch);
                    __asm__ __volatile__("sync" ::: "memory");
                    int32_t s1 = scratch[0] + scratch[4] + scratch[8] + scratch[12];

                    SA0_VPR(10, scratch);
                    __asm__ __volatile__("sync" ::: "memory");
                    int32_t s2 = scratch[0] + scratch[4] + scratch[8] + scratch[12];

                    SA0_VPR(11, scratch);
                    __asm__ __volatile__("sync" ::: "memory");
                    int32_t s3 = scratch[0] + scratch[4] + scratch[8] + scratch[12];

                    /* Scalar remainder */
                    for (; i < weight_per_oc; i++) {
                        int8_t v = im2col_buf[i];
                        s0 += (int32_t)v * (int32_t)w0[i];
                        s1 += (int32_t)v * (int32_t)w1[i];
                        s2 += (int32_t)v * (int32_t)w2[i];
                        s3 += (int32_t)v * (int32_t)w3[i];
                    }

                    /* Add bias */
                    if (bias) { s0 += bias[oc]; s1 += bias[oc+1]; s2 += bias[oc+2]; s3 += bias[oc+3]; }

                    /* Quantize and store */
                    int32_t r0 = (int32_t)(s0 * combined_scale + (s0 >= 0 ? 0.5f : -0.5f));
                    int32_t r1 = (int32_t)(s1 * combined_scale + (s1 >= 0 ? 0.5f : -0.5f));
                    int32_t r2 = (int32_t)(s2 * combined_scale + (s2 >= 0 ? 0.5f : -0.5f));
                    int32_t r3 = (int32_t)(s3 * combined_scale + (s3 >= 0 ? 0.5f : -0.5f));
                    r0 = r0 > 127 ? 127 : (r0 < -128 ? -128 : r0);
                    r1 = r1 > 127 ? 127 : (r1 < -128 ? -128 : r1);
                    r2 = r2 > 127 ? 127 : (r2 < -128 ? -128 : r2);
                    r3 = r3 > 127 ? 127 : (r3 < -128 ? -128 : r3);

                    output[oc * out_plane + out_pos] = (int8_t)r0;
                    output[(oc+1) * out_plane + out_pos] = (int8_t)r1;
                    output[(oc+2) * out_plane + out_pos] = (int8_t)r2;
                    output[(oc+3) * out_plane + out_pos] = (int8_t)r3;
                }

                /* Remaining channels */
                for (; oc < out_c; oc++) {
                    const int8_t *w_oc = weight + oc * weight_per_oc;
                    VSR_ZERO(0);
                    int i = 0;
                    for (; i + 64 <= weight_per_oc; i += 64) {
                        LA0_VPR(0, im2col_buf + i);
                        LA0_VPR(1, w_oc + i);
                        S4MACSSB(0, 0, 1);
                    }
                    MFSUMZ(8, 0);
                    SA0_VPR(8, scratch);
                    __asm__ __volatile__("sync" ::: "memory");
                    /* S4MACSSB places segment sums at positions 0, 4, 8, 12 */
                    int32_t sum = scratch[0] + scratch[4] + scratch[8] + scratch[12];
                    for (; i < weight_per_oc; i++) {
                        sum += (int32_t)im2col_buf[i] * (int32_t)w_oc[i];
                    }
                    if (bias) sum += bias[oc];
                    int32_t result = (int32_t)(sum * combined_scale + (sum >= 0 ? 0.5f : -0.5f));
                    result = result > 127 ? 127 : (result < -128 ? -128 : result);
                    output[oc * out_plane + out_pos] = (int8_t)result;
                }
            } else {
                /* Scalar path for small kernels */
                for (int oc = 0; oc < out_c; oc++) {
                    const int8_t *w_oc = weight + oc * weight_per_oc;
                    int32_t sum = bias ? bias[oc] : 0;
                    for (int i = 0; i < weight_per_oc; i++) {
                        sum += (int32_t)im2col_buf[i] * (int32_t)w_oc[i];
                    }
                    float scaled = sum * combined_scale;
                    int32_t result = (int32_t)(scaled + (scaled >= 0 ? 0.5f : -0.5f));
                    result = result > 127 ? 127 : (result < -128 ? -128 : result);
                    output[oc * out_plane + out_pos] = (int8_t)result;
                }
            }
        }
    }
    if (heap_im2col) free(im2col_buf);
}

/*
 * MXUv3-accelerated FLOAT32 convolution kernel
 *
 * Input format: NCHW (batch, channels, height, width)
 * Weight format: OIHW (out_ch, in_ch, kh, kw)
 * Output format: NCHW
 */
void conv2d_float32_mxu(
    const float *input, int in_h, int in_w, int in_c,
    const float *weight, int out_c, int kh, int kw,
    const float *bias,
    float *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float *scratch)
{
    int weight_per_oc = in_c * kh * kw;

    for (int oc = 0; oc < out_c; oc++) {
        const float *w_oc = weight + oc * weight_per_oc;

        for (int oh = 0; oh < out_h; oh++) {
            for (int ow = 0; ow < out_w; ow++) {
                float sum = bias ? bias[oc] : 0.0f;

                /* OIHW weight layout: [oc][ic][kh][kw] */
                int w_idx = 0;
                for (int ic = 0; ic < in_c; ic++) {
                    const float *in_ch = input + ic * in_h * in_w;
                    for (int khi = 0; khi < kh; khi++) {
                        int ih = oh * stride_h - pad_top + khi;
                        for (int kwi = 0; kwi < kw; kwi++) {
                            int iw = ow * stride_w - pad_left + kwi;
                            if (ih >= 0 && ih < in_h && iw >= 0 && iw < in_w) {
                                sum += in_ch[ih * in_w + iw] * w_oc[w_idx];
                            }
                            w_idx++;
                        }
                    }
                }

                /* NCHW output */
                output[oc * out_h * out_w + oh * out_w + ow] = sum;
            }
        }
    }
}

/*
 * MXUv3 INT8 convolution kernel for NHWC format with fused activation
 *
 * Input format: NHWC (batch, height, width, channels) - channels contiguous
 * Weight format: OHWI (out_ch, kh, kw, in_ch) - input channels contiguous per kernel position
 * Output format: NHWC (batch, height, width, channels)
 *
 * Activation is applied BEFORE quantization to INT8, preserving magnitude info.
 * activation: 0=none, 1=relu, 3=leaky_relu (0.1 slope)
 *
 * NHWC is much faster because:
 * - Channels are contiguous at each spatial position
 * - Gather is just copying kh*kw rows of in_c bytes each
 * - No scattered memory access across channel planes
 */
typedef struct {
    const int8_t *input;
    int in_h, in_w, in_c;
    const int8_t *weight;
    int out_c, kh, kw;
    const int32_t *bias;
    int8_t *output;
    int out_h, out_w;
    int stride_h, stride_w;
    int pad_top, pad_left;
    float combined_scale;
    float neg_scale;
    int activation;
} conv2d_int8_nhwc_ctx_t;

static inline void gather_im2col_nhwc(
    const int8_t * __restrict input, int in_h, int in_w, int in_c,
    int in_row_stride, int base_ih, int base_iw, int kh, int kw,
    int8_t * __restrict dst)
{
    int row_bytes = kw * in_c;
    if (base_iw >= 0 && base_iw + kw <= in_w) {
        for (int khi = 0; khi < kh; khi++) {
            int ih = base_ih + khi;
            if ((unsigned)ih < (unsigned)in_h) {
                memcpy(dst, input + ih * in_row_stride + base_iw * in_c, row_bytes);
            } else {
                memset(dst, 0, row_bytes);
            }
            dst += row_bytes;
        }
        return;
    }
    for (int khi = 0; khi < kh; khi++) {
        int ih = base_ih + khi;
        if ((unsigned)ih >= (unsigned)in_h) {
            memset(dst, 0, row_bytes);
            dst += row_bytes;
            continue;
        }
        const int8_t *row_ptr = input + ih * in_row_stride;
        for (int kwi = 0; kwi < kw; kwi++) {
            int iw = base_iw + kwi;
            if ((unsigned)iw < (unsigned)in_w) {
                memcpy(dst, row_ptr + iw * in_c, in_c);
            } else {
                memset(dst, 0, in_c);
            }
            dst += in_c;
        }
    }
}

static inline int8_t quantize_act_i8(int32_t sum, float combined_scale,
                                     float neg_scale, int activation)
{
    float sc = (sum >= 0 || activation != 3) ? combined_scale : neg_scale;
    int32_t r = (int32_t)(sum * sc + (sum >= 0 ? 0.5f : -0.5f));
    if (activation == 1 && r < 0) r = 0;
    if (r > 127) r = 127;
    else if (r < -128) r = -128;
    return (int8_t)r;
}

static void conv2d_int8_nhwc_mxu_act_worker(const void *vctx, int oh_start, int oh_end)
{
    const conv2d_int8_nhwc_ctx_t *p = (const conv2d_int8_nhwc_ctx_t *)vctx;
    const int8_t *input = p->input;
    const int8_t *weight = p->weight;
    const int32_t *bias = p->bias;
    int8_t *output = p->output;
    int in_h = p->in_h, in_w = p->in_w, in_c = p->in_c;
    int out_c = p->out_c, kh = p->kh, kw = p->kw;
    int out_w = p->out_w, stride_h = p->stride_h, stride_w = p->stride_w;
    int pad_top = p->pad_top, pad_left = p->pad_left;
    float combined_scale = p->combined_scale, neg_scale = p->neg_scale;
    int activation = p->activation;

    int32_t scratch[64] __attribute__((aligned(64)));
    int weight_per_oc = kh * kw * in_c;
    int in_row_stride = in_w * in_c;
    int8_t im2col_stack[4096] __attribute__((aligned(64)));
    int8_t *im2col_buf = im2col_stack;
    int heap_im2col = 0;
    if (weight_per_oc > 4096) {
        size_t isz = ((size_t)weight_per_oc + 63U) & ~(size_t)63U;
        im2col_buf = (int8_t *)aligned_alloc(64, isz);
        if (!im2col_buf) return;
        heap_im2col = 1;
    }
    int use_mxu = (weight_per_oc >= 64) && (((uintptr_t)weight & 31U) == 0) && ((weight_per_oc & 31) == 0);

    for (int oh = oh_start; oh < oh_end; oh++) {
        int base_ih = oh * stride_h - pad_top;
        for (int ow = 0; ow < out_w; ow++) {
            int base_iw = ow * stride_w - pad_left;
            gather_im2col_nhwc(input, in_h, in_w, in_c, in_row_stride,
                               base_ih, base_iw, kh, kw, im2col_buf);

            int8_t *out_pos = output + (oh * out_w + ow) * out_c;

            if (use_mxu) {
                int oc = 0;
                for (; oc + 3 < out_c; oc += 4) {
                    const int8_t *w0 = weight + oc * weight_per_oc;
                    const int8_t *w1 = w0 + weight_per_oc;
                    const int8_t *w2 = w1 + weight_per_oc;
                    const int8_t *w3 = w2 + weight_per_oc;

                    VSR_ZERO(0); VSR_ZERO(1); VSR_ZERO(2); VSR_ZERO(3);

                    int i = 0;
                    for (; i + 64 <= weight_per_oc; i += 64) {
                        LA0_VPR(0, im2col_buf + i);
                        LA0_VPR(1, w0 + i);
                        LA0_VPR(2, w1 + i);
                        LA0_VPR(3, w2 + i);
                        LA0_VPR(4, w3 + i);
                        S4MACSSB(0, 0, 1);
                        S4MACSSB(1, 0, 2);
                        S4MACSSB(2, 0, 3);
                        S4MACSSB(3, 0, 4);
                    }

                    MFSUMZ(8, 0); MFSUMZ(9, 1); MFSUMZ(10, 2); MFSUMZ(11, 3);
                    SA0_VPR(8,  scratch +  0);
                    SA0_VPR(9,  scratch + 16);
                    SA0_VPR(10, scratch + 32);
                    SA0_VPR(11, scratch + 48);
                    __asm__ __volatile__("sync" ::: "memory");

                    int32_t s0 = scratch[0]  + scratch[4]  + scratch[8]  + scratch[12];
                    int32_t s1 = scratch[16] + scratch[20] + scratch[24] + scratch[28];
                    int32_t s2 = scratch[32] + scratch[36] + scratch[40] + scratch[44];
                    int32_t s3 = scratch[48] + scratch[52] + scratch[56] + scratch[60];

                    for (; i < weight_per_oc; i++) {
                        int32_t v = (int32_t)im2col_buf[i];
                        s0 += v * (int32_t)w0[i];
                        s1 += v * (int32_t)w1[i];
                        s2 += v * (int32_t)w2[i];
                        s3 += v * (int32_t)w3[i];
                    }

                    if (bias) { s0 += bias[oc]; s1 += bias[oc+1]; s2 += bias[oc+2]; s3 += bias[oc+3]; }

                    out_pos[oc]   = quantize_act_i8(s0, combined_scale, neg_scale, activation);
                    out_pos[oc+1] = quantize_act_i8(s1, combined_scale, neg_scale, activation);
                    out_pos[oc+2] = quantize_act_i8(s2, combined_scale, neg_scale, activation);
                    out_pos[oc+3] = quantize_act_i8(s3, combined_scale, neg_scale, activation);
                }

                for (; oc < out_c; oc++) {
                    const int8_t *w_oc = weight + oc * weight_per_oc;
                    VSR_ZERO(0);
                    int i = 0;
                    for (; i + 64 <= weight_per_oc; i += 64) {
                        LA0_VPR(0, im2col_buf + i);
                        LA0_VPR(1, w_oc + i);
                        S4MACSSB(0, 0, 1);
                    }
                    MFSUMZ(8, 0);
                    SA0_VPR(8, scratch);
                    __asm__ __volatile__("sync" ::: "memory");
                    int32_t sum = scratch[0] + scratch[4] + scratch[8] + scratch[12];
                    for (; i < weight_per_oc; i++) {
                        sum += (int32_t)im2col_buf[i] * (int32_t)w_oc[i];
                    }
                    if (bias) sum += bias[oc];
                    out_pos[oc] = quantize_act_i8(sum, combined_scale, neg_scale, activation);
                }
            } else {
                for (int oc = 0; oc < out_c; oc++) {
                    const int8_t *w_oc = weight + oc * weight_per_oc;
                    int32_t sum = bias ? bias[oc] : 0;
                    for (int i = 0; i < weight_per_oc; i++) {
                        sum += (int32_t)im2col_buf[i] * (int32_t)w_oc[i];
                    }
                    out_pos[oc] = quantize_act_i8(sum, combined_scale, neg_scale, activation);
                }
            }
        }
    }
    if (heap_im2col) free(im2col_buf);
}

void conv2d_int8_nhwc_mxu_act(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale,
    int activation)
{
    conv2d_int8_nhwc_ctx_t ctx;
    ctx.input = input; ctx.in_h = in_h; ctx.in_w = in_w; ctx.in_c = in_c;
    ctx.weight = weight; ctx.out_c = out_c; ctx.kh = kh; ctx.kw = kw;
    ctx.bias = bias; ctx.output = output; ctx.out_h = out_h; ctx.out_w = out_w;
    ctx.stride_h = stride_h; ctx.stride_w = stride_w;
    ctx.pad_top = pad_top; ctx.pad_left = pad_left;
    ctx.combined_scale = (in_scale * w_scale) / out_scale;
    ctx.neg_scale = ctx.combined_scale * 0.1f;
    ctx.activation = activation;
    mxu_mt_dispatch(conv2d_int8_nhwc_mxu_act_worker, &ctx, out_h, out_h * out_w * out_c);
}

/*
 * Optimized NHWC Conv2D with weight-stationary 4-pixel VSR accumulation:
 * Keeps all 4 spatial tile pixels live in VSR0..3 across the entire
 * weight_per_oc dot product for each output channel, loading each 64-byte
 * weight chunk once and issuing only ONE hardware sync per channel (36x fewer
 * pipeline stalls than extracting inside the inner chunk loop), parallelized
 * across both T41 XBurst2 cores.
 */
#define TILE_W 4

static void conv2d_int8_nhwc_mxu_tiled_worker(const void *vctx, int oh_start, int oh_end)
{
    const conv2d_int8_nhwc_ctx_t *p = (const conv2d_int8_nhwc_ctx_t *)vctx;
    const int8_t *input = p->input;
    const int8_t *weight = p->weight;
    const int32_t *bias = p->bias;
    int8_t *output = p->output;
    int in_h = p->in_h, in_w = p->in_w, in_c = p->in_c;
    int out_c = p->out_c, kh = p->kh, kw = p->kw;
    int out_w = p->out_w, stride_h = p->stride_h, stride_w = p->stride_w;
    int pad_top = p->pad_top, pad_left = p->pad_left;
    float combined_scale = p->combined_scale, neg_scale = p->neg_scale;
    int activation = p->activation;

    int32_t scratch[64] __attribute__((aligned(64)));
    int weight_per_oc = kh * kw * in_c;
    int im2col_stride = (weight_per_oc + 63) & ~63;
    int in_row_stride = in_w * in_c;
    int8_t im2col_stack[TILE_W * 4096] __attribute__((aligned(64)));
    int8_t *im2col_buf = im2col_stack;
    int heap_im2col = 0;
    if (im2col_stride > 4096) {
        size_t isz = (size_t)TILE_W * (size_t)im2col_stride;
        im2col_buf = (int8_t *)aligned_alloc(64, (isz + 63U) & ~(size_t)63U);
        if (!im2col_buf) return;
        heap_im2col = 1;
    }
    int use_mxu = (weight_per_oc >= 64) && (((uintptr_t)weight & 31U) == 0) && ((weight_per_oc & 31) == 0);

    for (int oh = oh_start; oh < oh_end; oh++) {
        int base_ih = oh * stride_h - pad_top;
        for (int ow_base = 0; ow_base < out_w; ow_base += TILE_W) {
            int tile_w = (ow_base + TILE_W <= out_w) ? TILE_W : (out_w - ow_base);

            /* Gather 64-byte-aligned im2col buffers for all tile pixels */
            for (int t = 0; t < tile_w; t++) {
                int base_iw = (ow_base + t) * stride_w - pad_left;
                gather_im2col_nhwc(input, in_h, in_w, in_c, in_row_stride,
                                   base_ih, base_iw, kh, kw,
                                   im2col_buf + t * im2col_stride);
            }

            int8_t *out0 = output + (oh * out_w + ow_base) * out_c;

            if (use_mxu && tile_w == 4) {
                const int8_t *im0 = im2col_buf;
                const int8_t *im1 = im0 + im2col_stride;
                const int8_t *im2 = im1 + im2col_stride;
                const int8_t *im3 = im2 + im2col_stride;
                int8_t *out1 = out0 + out_c;
                int8_t *out2 = out1 + out_c;
                int8_t *out3 = out2 + out_c;

                for (int oc = 0; oc < out_c; oc++) {
                    const int8_t *w_oc = weight + oc * weight_per_oc;

                    VSR_ZERO(0); VSR_ZERO(1); VSR_ZERO(2); VSR_ZERO(3);
                    int i = 0;
                    for (; i + 64 <= weight_per_oc; i += 64) {
                        LA0_VPR(4, w_oc + i);
                        LA0_VPR(0, im0 + i); S4MACSSB(0, 0, 4);
                        LA0_VPR(1, im1 + i); S4MACSSB(1, 1, 4);
                        LA0_VPR(2, im2 + i); S4MACSSB(2, 2, 4);
                        LA0_VPR(3, im3 + i); S4MACSSB(3, 3, 4);
                    }

                    MFSUMZ(8, 0); MFSUMZ(9, 1); MFSUMZ(10, 2); MFSUMZ(11, 3);
                    SA0_VPR(8,  scratch +  0);
                    SA0_VPR(9,  scratch + 16);
                    SA0_VPR(10, scratch + 32);
                    SA0_VPR(11, scratch + 48);
                    __asm__ __volatile__("sync" ::: "memory");

                    int32_t s0 = scratch[0]  + scratch[4]  + scratch[8]  + scratch[12];
                    int32_t s1 = scratch[16] + scratch[20] + scratch[24] + scratch[28];
                    int32_t s2 = scratch[32] + scratch[36] + scratch[40] + scratch[44];
                    int32_t s3 = scratch[48] + scratch[52] + scratch[56] + scratch[60];

                    for (; i < weight_per_oc; i++) {
                        int32_t wv = (int32_t)w_oc[i];
                        s0 += (int32_t)im0[i] * wv;
                        s1 += (int32_t)im1[i] * wv;
                        s2 += (int32_t)im2[i] * wv;
                        s3 += (int32_t)im3[i] * wv;
                    }

                    if (bias) {
                        int32_t b = bias[oc];
                        s0 += b; s1 += b; s2 += b; s3 += b;
                    }

                    out0[oc] = quantize_act_i8(s0, combined_scale, neg_scale, activation);
                    out1[oc] = quantize_act_i8(s1, combined_scale, neg_scale, activation);
                    out2[oc] = quantize_act_i8(s2, combined_scale, neg_scale, activation);
                    out3[oc] = quantize_act_i8(s3, combined_scale, neg_scale, activation);
                }
            } else if (use_mxu) {
                /* Partial right-edge tile (1..3 pixels) */
                for (int oc = 0; oc < out_c; oc++) {
                    const int8_t *w_oc = weight + oc * weight_per_oc;
                    int32_t b = bias ? bias[oc] : 0;
                    for (int t = 0; t < tile_w; t++) {
                        const int8_t *im = im2col_buf + t * im2col_stride;
                        VSR_ZERO(0);
                        int i = 0;
                        for (; i + 64 <= weight_per_oc; i += 64) {
                            LA0_VPR(0, im + i);
                            LA0_VPR(1, w_oc + i);
                            S4MACSSB(0, 0, 1);
                        }
                        MFSUMZ(8, 0);
                        SA0_VPR(8, scratch);
                        __asm__ __volatile__("sync" ::: "memory");
                        int32_t s = scratch[0] + scratch[4] + scratch[8] + scratch[12];
                        for (; i < weight_per_oc; i++) {
                            s += (int32_t)im[i] * (int32_t)w_oc[i];
                        }
                        s += b;
                        out0[t * out_c + oc] = quantize_act_i8(s, combined_scale, neg_scale, activation);
                    }
                }
            } else {
                /* Small kernel scalar path (weight_per_oc < 64) */
                for (int oc = 0; oc < out_c; oc++) {
                    const int8_t *w_oc = weight + oc * weight_per_oc;
                    int32_t b = bias ? bias[oc] : 0;
                    for (int t = 0; t < tile_w; t++) {
                        const int8_t *im = im2col_buf + t * im2col_stride;
                        int32_t s = b;
                        for (int i = 0; i < weight_per_oc; i++) {
                            s += (int32_t)im[i] * (int32_t)w_oc[i];
                        }
                        out0[t * out_c + oc] = quantize_act_i8(s, combined_scale, neg_scale, activation);
                    }
                }
            }
        }
    }
    if (heap_im2col) free(im2col_buf);
}

void conv2d_int8_nhwc_mxu_tiled(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale,
    int activation)
{
    conv2d_int8_nhwc_ctx_t ctx;
    ctx.input = input; ctx.in_h = in_h; ctx.in_w = in_w; ctx.in_c = in_c;
    ctx.weight = weight; ctx.out_c = out_c; ctx.kh = kh; ctx.kw = kw;
    ctx.bias = bias; ctx.output = output; ctx.out_h = out_h; ctx.out_w = out_w;
    ctx.stride_h = stride_h; ctx.stride_w = stride_w;
    ctx.pad_top = pad_top; ctx.pad_left = pad_left;
    ctx.combined_scale = (in_scale * w_scale) / out_scale;
    ctx.neg_scale = ctx.combined_scale * 0.1f;
    ctx.activation = activation;
    mxu_mt_dispatch(conv2d_int8_nhwc_mxu_tiled_worker, &ctx, out_h, out_h * out_w * out_c);
}

/* Wrapper without activation for backward compatibility */
void conv2d_int8_nhwc_mxu(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale)
{
    conv2d_int8_nhwc_mxu_act(input, in_h, in_w, in_c, weight, out_c, kh, kw,
                              bias, output, out_h, out_w, stride_h, stride_w,
                              pad_top, pad_left, in_scale, w_scale, out_scale, 0);
}

/*
 * Pipelined (no-sync) MXUv3 Float32 compute macros for wide-unrolled loops
 * where independent registers separate producer/consumer and a single
 * hardware sync is issued once after SA0_VPR before CPU loads.
 */
#define VPR_MUL_NS(dst, src) do { \
    __asm__ __volatile__( \
        ".word %0\n" \
        :: "i"(MXUV3_COP2_INST(19, src, dst, dst, 35)) \
        : "memory" \
    ); \
} while (0)

#define VPR_ADD_NS(dst, src) do { \
    __asm__ __volatile__( \
        ".word %0\n" \
        :: "i"(MXUV3_COP2_INST(20, src, dst, dst, 3)) \
        : "memory" \
    ); \
} while (0)

#define VPR_MAXSW_NS(vrd, vrs, vrp) do { \
    __asm__ __volatile__( \
        ".word %0\n" \
        :: "i"(0x48000000 | (16 << 21) | ((vrs) << 16) | ((vrp) << 11) | ((vrd) << 6) | 0x1E) \
        : "memory" \
    ); \
} while (0)

typedef struct {
    const float *input;
    int in_h, in_w, in_c;
    const float *weight;
    int out_c, kh, kw;
    const float *bias;
    float *output;
    int out_h, out_w;
    int stride_h, stride_w;
    int pad_top, pad_left;
    int dilation_h, dilation_w;
    int activation;
    int weight_per_oc;
    int padded_w;
} conv2d_f32_nhwc_ctx_t;

static inline float hsum16_f32(const float *p)
{
    float s0 = (p[0] + p[1]) + (p[2] + p[3]);
    float s1 = (p[4] + p[5]) + (p[6] + p[7]);
    float s2 = (p[8] + p[9]) + (p[10] + p[11]);
    float s3 = (p[12] + p[13]) + (p[14] + p[15]);
    return (s0 + s1) + (s2 + s3);
}

static inline float apply_act_f32(float v, int activation)
{
    if (activation == 1 && v < 0.0f) return 0.0f;
    if (activation == 3 && v < 0.0f) return v * 0.1f;
    return v;
}

static inline void gather_im2col_f32_nhwc(
    const float * __restrict input, int in_h, int in_w, int in_c,
    int in_row_stride, int base_ih, int base_iw, int kh, int kw,
    int dilation_h, int dilation_w, int weight_per_oc, int padded_w,
    float * __restrict dst)
{
    float *p = dst;
    if (dilation_w == 1 && base_iw >= 0 && base_iw + kw <= in_w) {
        size_t row_bytes = (size_t)(kw * in_c) * sizeof(float);
        for (int khi = 0; khi < kh; khi++) {
            int ih = base_ih + khi * dilation_h;
            if ((unsigned)ih < (unsigned)in_h) {
                memcpy(p, input + ih * in_row_stride + base_iw * in_c, row_bytes);
            } else {
                memset(p, 0, row_bytes);
            }
            p += kw * in_c;
        }
    } else {
        size_t pix_bytes = (size_t)in_c * sizeof(float);
        for (int khi = 0; khi < kh; khi++) {
            int ih = base_ih + khi * dilation_h;
            if ((unsigned)ih >= (unsigned)in_h) {
                memset(p, 0, (size_t)(kw * in_c) * sizeof(float));
                p += kw * in_c;
                continue;
            }
            const float *row_ptr = input + ih * in_row_stride;
            for (int kwi = 0; kwi < kw; kwi++) {
                int iw = base_iw + kwi * dilation_w;
                if ((unsigned)iw < (unsigned)in_w) {
                    memcpy(p, row_ptr + iw * in_c, pix_bytes);
                } else {
                    memset(p, 0, pix_bytes);
                }
                p += in_c;
            }
        }
    }
    for (int z = weight_per_oc; z < padded_w; z++) {
        dst[z] = 0.0f;
    }
}

/*
 * Dual-core MXUv3 Float32 NHWC Conv2D worker:
 * - Reads directly from L1/L2 WB_WA cached weights (no uncached ORAM copy)
 * - Weight-stationary 8-pixel spatial tiling (reuses each weight VPR load 8x)
 * - Keeps 8 running 16-float accumulators live in VPR16..23 across the entire
 *   dot product with ZERO inner-loop SA0_VPR stores or scalar sums
 * - Issues ONE hardware sync per output channel after storing VPR16..23
 */
#define F32_TILE_W 8

static void conv2d_f32_nhwc_worker(const void *vctx, int oh_start, int oh_end)
{
    const conv2d_f32_nhwc_ctx_t *p = (const conv2d_f32_nhwc_ctx_t *)vctx;
    const float *input = p->input;
    const float *weight = p->weight;
    const float *bias = p->bias;
    float *output = p->output;
    int in_h = p->in_h, in_w = p->in_w, in_c = p->in_c;
    int out_c = p->out_c, kh = p->kh, kw = p->kw;
    int out_w = p->out_w, stride_h = p->stride_h, stride_w = p->stride_w;
    int pad_top = p->pad_top, pad_left = p->pad_left;
    int dilation_h = p->dilation_h, dilation_w = p->dilation_w;
    int activation = p->activation;
    int weight_per_oc = p->weight_per_oc;
    int padded_w = p->padded_w;
    int in_row_stride = in_w * in_c;

    float scratch[F32_TILE_W * 16] __attribute__((aligned(64)));
    size_t im2col_bytes = (size_t)F32_TILE_W * (size_t)padded_w * sizeof(float);
    float stack_im2col[F32_TILE_W * 1024] __attribute__((aligned(64)));
    float *im2col_buf = stack_im2col;
    int heap_im2col = 0;
    if (im2col_bytes > sizeof(stack_im2col)) {
        im2col_buf = (float *)aligned_alloc(64, (im2col_bytes + 63) & ~(size_t)63);
        if (!im2col_buf) return;
        heap_im2col = 1;
    }

    for (int oh = oh_start; oh < oh_end; oh++) {
        int base_ih = oh * stride_h - pad_top;
        for (int ow_base = 0; ow_base < out_w; ow_base += F32_TILE_W) {
            int tile_w = (ow_base + F32_TILE_W <= out_w) ? F32_TILE_W : (out_w - ow_base);

            for (int t = 0; t < tile_w; t++) {
                int base_iw = (ow_base + t) * stride_w - pad_left;
                gather_im2col_f32_nhwc(input, in_h, in_w, in_c, in_row_stride,
                                       base_ih, base_iw, kh, kw,
                                       dilation_h, dilation_w,
                                       weight_per_oc, padded_w,
                                       im2col_buf + t * padded_w);
            }

            float *out0 = output + (oh * out_w + ow_base) * out_c;

            if (tile_w == 8) {
                const float *im0 = im2col_buf;
                const float *im1 = im0 + padded_w;
                const float *im2 = im1 + padded_w;
                const float *im3 = im2 + padded_w;
                const float *im4 = im3 + padded_w;
                const float *im5 = im4 + padded_w;
                const float *im6 = im5 + padded_w;
                const float *im7 = im6 + padded_w;

                for (int oc = 0; oc < out_c; oc++) {
                    const float *w_oc = weight + oc * padded_w;

                    /* Chunk 0: initialize VPR16..23 = im[0..7] * w[0..15] */
                    LA0_VPR(0, w_oc);
                    LA0_VPR(16, im0); LA0_VPR(17, im1); LA0_VPR(18, im2); LA0_VPR(19, im3);
                    LA0_VPR(20, im4); LA0_VPR(21, im5); LA0_VPR(22, im6); LA0_VPR(23, im7);
                    VPR_MUL_NS(16, 0); VPR_MUL_NS(17, 0); VPR_MUL_NS(18, 0); VPR_MUL_NS(19, 0);
                    VPR_MUL_NS(20, 0); VPR_MUL_NS(21, 0); VPR_MUL_NS(22, 0); VPR_MUL_NS(23, 0);

                    for (int i = 16; i < padded_w; i += 16) {
                        LA0_VPR(0, w_oc + i);
                        LA0_VPR(1, im0 + i); LA0_VPR(2, im1 + i); LA0_VPR(3, im2 + i); LA0_VPR(4, im3 + i);
                        LA0_VPR(5, im4 + i); LA0_VPR(6, im5 + i); LA0_VPR(7, im6 + i); LA0_VPR(8, im7 + i);
                        VPR_MUL_NS(1, 0); VPR_MUL_NS(2, 0); VPR_MUL_NS(3, 0); VPR_MUL_NS(4, 0);
                        VPR_MUL_NS(5, 0); VPR_MUL_NS(6, 0); VPR_MUL_NS(7, 0); VPR_MUL_NS(8, 0);
                        VPR_ADD_NS(16, 1); VPR_ADD_NS(17, 2); VPR_ADD_NS(18, 3); VPR_ADD_NS(19, 4);
                        VPR_ADD_NS(20, 5); VPR_ADD_NS(21, 6); VPR_ADD_NS(22, 7); VPR_ADD_NS(23, 8);
                    }

                    SA0_VPR(16, scratch +   0); SA0_VPR(17, scratch +  16);
                    SA0_VPR(18, scratch +  32); SA0_VPR(19, scratch +  48);
                    SA0_VPR(20, scratch +  64); SA0_VPR(21, scratch +  80);
                    SA0_VPR(22, scratch +  96); SA0_VPR(23, scratch + 112);
                    __asm__ __volatile__("sync" ::: "memory");

                    float b = bias ? bias[oc] : 0.0f;
                    out0[0 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch +   0), activation);
                    out0[1 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch +  16), activation);
                    out0[2 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch +  32), activation);
                    out0[3 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch +  48), activation);
                    out0[4 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch +  64), activation);
                    out0[5 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch +  80), activation);
                    out0[6 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch +  96), activation);
                    out0[7 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch + 112), activation);
                }
            } else if (tile_w == 4) {
                const float *im0 = im2col_buf;
                const float *im1 = im0 + padded_w;
                const float *im2 = im1 + padded_w;
                const float *im3 = im2 + padded_w;

                for (int oc = 0; oc < out_c; oc++) {
                    const float *w_oc = weight + oc * padded_w;

                    LA0_VPR(0, w_oc);
                    LA0_VPR(16, im0); LA0_VPR(17, im1); LA0_VPR(18, im2); LA0_VPR(19, im3);
                    VPR_MUL_NS(16, 0); VPR_MUL_NS(17, 0); VPR_MUL_NS(18, 0); VPR_MUL_NS(19, 0);

                    for (int i = 16; i < padded_w; i += 16) {
                        LA0_VPR(0, w_oc + i);
                        LA0_VPR(1, im0 + i); LA0_VPR(2, im1 + i); LA0_VPR(3, im2 + i); LA0_VPR(4, im3 + i);
                        VPR_MUL_NS(1, 0); VPR_MUL_NS(2, 0); VPR_MUL_NS(3, 0); VPR_MUL_NS(4, 0);
                        VPR_ADD_NS(16, 1); VPR_ADD_NS(17, 2); VPR_ADD_NS(18, 3); VPR_ADD_NS(19, 4);
                    }

                    SA0_VPR(16, scratch +  0); SA0_VPR(17, scratch + 16);
                    SA0_VPR(18, scratch + 32); SA0_VPR(19, scratch + 48);
                    __asm__ __volatile__("sync" ::: "memory");

                    float b = bias ? bias[oc] : 0.0f;
                    out0[0 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch +  0), activation);
                    out0[1 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch + 16), activation);
                    out0[2 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch + 32), activation);
                    out0[3 * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch + 48), activation);
                }
            } else {
                for (int oc = 0; oc < out_c; oc++) {
                    const float *w_oc = weight + oc * padded_w;
                    float b = bias ? bias[oc] : 0.0f;
                    for (int t = 0; t < tile_w; t++) {
                        const float *im = im2col_buf + t * padded_w;
                        LA0_VPR(0, w_oc);
                        LA0_VPR(16, im);
                        VPR_MUL(16, 0);
                        for (int i = 16; i < padded_w; i += 16) {
                            LA0_VPR(0, w_oc + i);
                            LA0_VPR(1, im + i);
                            VPR_MUL(1, 0);
                            VPR_ADD(16, 1);
                        }
                        SA0_VPR(16, scratch);
                        __asm__ __volatile__("sync" ::: "memory");
                        out0[t * out_c + oc] = apply_act_f32(b + hsum16_f32(scratch), activation);
                    }
                }
            }
        }
    }

    if (heap_im2col) free(im2col_buf);
}

void conv2d_float32_nhwc(
    const float *input, int in_h, int in_w, int in_c,
    const float *weight, int out_c, int kh, int kw,
    const float *bias,
    float *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    int dilation_h, int dilation_w,
    int activation)
{
    int weight_per_oc = kh * kw * in_c;
    int padded_w = (weight_per_oc + 15) & ~15;
    const float *use_weight = weight;
    float *aligned_w = NULL;

    /* Pad/align weights to 64-byte boundary only when needed (e.g. stem layer 3x3x3=27 -> 32) */
    if (padded_w != weight_per_oc || (((uintptr_t)weight & 63) != 0)) {
        size_t sz = (size_t)out_c * (size_t)padded_w * sizeof(float);
        aligned_w = (float *)aligned_alloc(64, (sz + 63) & ~(size_t)63);
        if (!aligned_w) {
            /* Safe scalar NHWC fallback on OOM — never index unpadded weight by padded_w */
            int in_row_stride = in_w * in_c;
            for (int oh = 0; oh < out_h; oh++) {
                int base_ih = oh * stride_h - pad_top;
                for (int ow = 0; ow < out_w; ow++) {
                    int base_iw = ow * stride_w - pad_left;
                    float *out_p = output + (oh * out_w + ow) * out_c;
                    for (int oc = 0; oc < out_c; oc++) {
                        const float *w_oc = weight + oc * weight_per_oc;
                        float sum = bias ? bias[oc] : 0.0f;
                        int wi = 0;
                        for (int khi = 0; khi < kh; khi++) {
                            int ih = base_ih + khi * dilation_h;
                            for (int kwi = 0; kwi < kw; kwi++) {
                                int iw = base_iw + kwi * dilation_w;
                                if (ih >= 0 && ih < in_h && iw >= 0 && iw < in_w) {
                                    const float *in_p = input + ih * in_row_stride + iw * in_c;
                                    for (int ic = 0; ic < in_c; ic++) sum += in_p[ic] * w_oc[wi + ic];
                                }
                                wi += in_c;
                            }
                        }
                        out_p[oc] = apply_act_f32(sum, activation);
                    }
                }
            }
            return;
        }
        for (int oc = 0; oc < out_c; oc++) {
            float *dst = aligned_w + oc * padded_w;
            memcpy(dst, weight + oc * weight_per_oc, (size_t)weight_per_oc * sizeof(float));
            for (int z = weight_per_oc; z < padded_w; z++) dst[z] = 0.0f;
        }
        use_weight = aligned_w;
    }

    conv2d_f32_nhwc_ctx_t ctx;
    ctx.input = input; ctx.in_h = in_h; ctx.in_w = in_w; ctx.in_c = in_c;
    ctx.weight = use_weight; ctx.out_c = out_c; ctx.kh = kh; ctx.kw = kw;
    ctx.bias = bias; ctx.output = output; ctx.out_h = out_h; ctx.out_w = out_w;
    ctx.stride_h = stride_h; ctx.stride_w = stride_w;
    ctx.pad_top = pad_top; ctx.pad_left = pad_left;
    ctx.dilation_h = dilation_h; ctx.dilation_w = dilation_w;
    ctx.activation = activation;
    ctx.weight_per_oc = weight_per_oc;
    ctx.padded_w = padded_w;

    mxu_mt_dispatch(conv2d_f32_nhwc_worker, &ctx, out_h, out_h * out_w * out_c);

    if (aligned_w) free(aligned_w);
}

/*
 * Dual-core cached Float32 NHWC Conv2D entry point (replaces uncached ORAM copy):
 * Because nmem is mapped _CACHE_CACHABLE_WB_WA (32 KB L1 + 128 KB L2 per core),
 * reading weights directly from cached nmem avoids uncached ORAM read stalls and
 * scales cleanly across both XBurst2 cores.
 */
void conv2d_float32_nhwc_oram(
    const float *input, int in_h, int in_w, int in_c,
    const float *weight, int out_c, int kh, int kw,
    const float *bias,
    float *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    int dilation_h, int dilation_w,
    int activation,
    void *oram_base, uint32_t oram_size)
{
    (void)oram_base;
    (void)oram_size;
    conv2d_float32_nhwc(
        input, in_h, in_w, in_c,
        weight, out_c, kh, kw,
        bias, output, out_h, out_w,
        stride_h, stride_w,
        pad_top, pad_left,
        dilation_h, dilation_w,
        activation);
}

/* Dual-core MXUv3 Float32 ReLU: exact IEEE-754 max(x, 0.0f) via VPR_MAXSW */
typedef struct {
    const float *in;
    float *out;
    size_t chunks16;
} relu_f32_ctx_t;

static void relu_f32_mxu_worker(const void *vctx, int start, int end)
{
    const relu_f32_ctx_t *p = (const relu_f32_ctx_t *)vctx;
    static const float zeros[16] __attribute__((aligned(64))) = {0};
    LA0_VPR(0, zeros);
    const float *src = p->in + (size_t)start * 16;
    float *dst = p->out + (size_t)start * 16;
    int n = end - start;
    int i = 0;
    for (; i + 4 <= n; i += 4) {
        LA0_VPR(1, src +  0); LA0_VPR(2, src + 16); LA0_VPR(3, src + 32); LA0_VPR(4, src + 48);
        VPR_MAXSW_NS(5, 1, 0); VPR_MAXSW_NS(6, 2, 0); VPR_MAXSW_NS(7, 3, 0); VPR_MAXSW_NS(8, 4, 0);
        SA0_VPR(5, dst +  0); SA0_VPR(6, dst + 16); SA0_VPR(7, dst + 32); SA0_VPR(8, dst + 48);
        src += 64; dst += 64;
    }
    for (; i < n; i++) {
        LA0_VPR(1, src);
        VPR_MAXSW(5, 1, 0);
        SA0_VPR(5, dst);
        src += 16; dst += 16;
    }
    __asm__ __volatile__("sync" ::: "memory");
}

void relu_float32_mxu_mt(const float *in, float *out, size_t numel)
{
    if ((((uintptr_t)in & 63) == 0) && (((uintptr_t)out & 63) == 0) && numel >= 64) {
        size_t chunks16 = numel / 16;
        relu_f32_ctx_t ctx = { in, out, chunks16 };
        mxu_mt_dispatch(relu_f32_mxu_worker, &ctx, (int)chunks16, (int)numel);
        for (size_t i = chunks16 * 16; i < numel; i++) {
            out[i] = in[i] > 0.0f ? in[i] : 0.0f;
        }
        return;
    }
    for (size_t i = 0; i < numel; i++) {
        out[i] = in[i] > 0.0f ? in[i] : 0.0f;
    }
}

#else
/* Fallback for non-MIPS platforms - NCHW format */
void conv2d_int8_mxu(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale)
{
    float combined_scale = (in_scale * w_scale) / out_scale;
    int weight_per_oc = in_c * kh * kw;

    for (int oc = 0; oc < out_c; oc++) {
        const int8_t *w_oc = weight + oc * weight_per_oc;
        for (int oh = 0; oh < out_h; oh++) {
            for (int ow = 0; ow < out_w; ow++) {
                int32_t sum = bias ? bias[oc] : 0;

                int w_idx = 0;
                for (int ic = 0; ic < in_c; ic++) {
                    const int8_t *in_ch = input + ic * in_h * in_w;
                    for (int khi = 0; khi < kh; khi++) {
                        int ih = oh * stride_h - pad_top + khi;
                        for (int kwi = 0; kwi < kw; kwi++) {
                            int iw = ow * stride_w - pad_left + kwi;
                            if (ih >= 0 && ih < in_h && iw >= 0 && iw < in_w) {
                                sum += (int32_t)in_ch[ih * in_w + iw] * (int32_t)w_oc[w_idx];
                            }
                            w_idx++;
                        }
                    }
                }

                float scaled = sum * combined_scale;
                int32_t result = (int32_t)(scaled + (scaled >= 0 ? 0.5f : -0.5f));
                result = result > 127 ? 127 : (result < -128 ? -128 : result);
                output[oc * out_h * out_w + oh * out_w + ow] = (int8_t)result;
            }
        }
    }
}

/* Float32 fallback - NCHW format */
void conv2d_float32_mxu(
    const float *input, int in_h, int in_w, int in_c,
    const float *weight, int out_c, int kh, int kw,
    const float *bias,
    float *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float *scratch)
{
    (void)scratch;
    int weight_per_oc = in_c * kh * kw;

    for (int oc = 0; oc < out_c; oc++) {
        const float *w_oc = weight + oc * weight_per_oc;
        for (int oh = 0; oh < out_h; oh++) {
            for (int ow = 0; ow < out_w; ow++) {
                float sum = bias ? bias[oc] : 0.0f;

                int w_idx = 0;
                for (int ic = 0; ic < in_c; ic++) {
                    const float *in_ch = input + ic * in_h * in_w;
                    for (int khi = 0; khi < kh; khi++) {
                        int ih = oh * stride_h - pad_top + khi;
                        for (int kwi = 0; kwi < kw; kwi++) {
                            int iw = ow * stride_w - pad_left + kwi;
                            if (ih >= 0 && ih < in_h && iw >= 0 && iw < in_w) {
                                sum += in_ch[ih * in_w + iw] * w_oc[w_idx];
                            }
                            w_idx++;
                        }
                    }
                }

                output[oc * out_h * out_w + oh * out_w + ow] = sum;
            }
        }
    }
}

/*
 * Float32 convolution for NHWC format with fused activation
 * SCALAR FALLBACK for non-MIPS platforms
 */
void conv2d_float32_nhwc(
    const float *input, int in_h, int in_w, int in_c,
    const float *weight, int out_c, int kh, int kw,
    const float *bias,
    float *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    int dilation_h, int dilation_w,
    int activation)
{
    int weight_per_oc = kh * kw * in_c;
    int in_row_stride = in_w * in_c;

    for (int oh = 0; oh < out_h; oh++) {
        for (int ow = 0; ow < out_w; ow++) {
            float *out_pos = output + (oh * out_w + ow) * out_c;

            for (int oc = 0; oc < out_c; oc++) {
                const float *w_oc = weight + oc * weight_per_oc;
                float sum = bias ? bias[oc] : 0.0f;

                int w_idx = 0;
                for (int khi = 0; khi < kh; khi++) {
                    int ih = oh * stride_h - pad_top + khi * dilation_h;
                    for (int kwi = 0; kwi < kw; kwi++) {
                        int iw = ow * stride_w - pad_left + kwi * dilation_w;
                        if (ih >= 0 && ih < in_h && iw >= 0 && iw < in_w) {
                            const float *in_pos = input + ih * in_row_stride + iw * in_c;
                            for (int ic = 0; ic < in_c; ic++) {
                                sum += in_pos[ic] * w_oc[w_idx++];
                            }
                        } else {
                            w_idx += in_c;
                        }
                    }
                }

                if (activation == 1 && sum < 0) sum = 0.0f;
                else if (activation == 3 && sum < 0) sum *= 0.1f;
                out_pos[oc] = sum;
            }
        }
    }
}

/* ORAM fallback for non-MIPS platforms - just calls regular version */
void conv2d_float32_nhwc_oram(
    const float *input, int in_h, int in_w, int in_c,
    const float *weight, int out_c, int kh, int kw,
    const float *bias,
    float *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    int dilation_h, int dilation_w,
    int activation,
    void *oram_base, uint32_t oram_size)
{
    (void)oram_base;
    (void)oram_size;
    conv2d_float32_nhwc(input, in_h, in_w, in_c, weight, out_c, kh, kw,
                        bias, output, out_h, out_w, stride_h, stride_w,
                        pad_top, pad_left, dilation_h, dilation_w, activation);
}

/* NHWC fallback for non-MIPS platforms with activation */
void conv2d_int8_nhwc_mxu_act(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale,
    int activation)
{
    float combined_scale = (in_scale * w_scale) / out_scale;
    float neg_scale = combined_scale * 0.1f;
    int weight_per_oc = kh * kw * in_c;  /* OHWI layout */
    int in_row_stride = in_w * in_c;

    for (int oh = 0; oh < out_h; oh++) {
        for (int ow = 0; ow < out_w; ow++) {
            int8_t *out_pos = output + (oh * out_w + ow) * out_c;

            for (int oc = 0; oc < out_c; oc++) {
                const int8_t *w_oc = weight + oc * weight_per_oc;
                int32_t sum = bias ? bias[oc] : 0;

                int w_idx = 0;
                for (int khi = 0; khi < kh; khi++) {
                    int ih = oh * stride_h - pad_top + khi;
                    for (int kwi = 0; kwi < kw; kwi++) {
                        int iw = ow * stride_w - pad_left + kwi;
                        if (ih >= 0 && ih < in_h && iw >= 0 && iw < in_w) {
                            const int8_t *in_pos = input + ih * in_row_stride + iw * in_c;
                            for (int ic = 0; ic < in_c; ic++) {
                                sum += (int32_t)in_pos[ic] * (int32_t)w_oc[w_idx++];
                            }
                        } else {
                            w_idx += in_c;  /* Skip zero-padded region */
                        }
                    }
                }

                float sc = (sum >= 0 || activation != 3) ? combined_scale : neg_scale;
                int32_t result = (int32_t)(sum * sc + (sum >= 0 ? 0.5f : -0.5f));
                if (activation == 1 && result < 0) result = 0;
                result = result > 127 ? 127 : (result < -128 ? -128 : result);
                out_pos[oc] = (int8_t)result;
            }
        }
    }
}

/* Wrapper without activation for backward compatibility */
void conv2d_int8_nhwc_mxu(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale)
{
    conv2d_int8_nhwc_mxu_act(input, in_h, in_w, in_c, weight, out_c, kh, kw,
                              bias, output, out_h, out_w, stride_h, stride_w,
                              pad_top, pad_left, in_scale, w_scale, out_scale, 0);
}

/* Tiled version fallback for non-MIPS - just call the regular version */
void conv2d_int8_nhwc_mxu_tiled(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale,
    int activation)
{
    conv2d_int8_nhwc_mxu_act(input, in_h, in_w, in_c, weight, out_c, kh, kw,
                              bias, output, out_h, out_w, stride_h, stride_w,
                              pad_top, pad_left, in_scale, w_scale, out_scale, activation);
}

void relu_float32_mxu_mt(const float *in, float *out, size_t numel)
{
    for (size_t i = 0; i < numel; i++) {
        out[i] = in[i] > 0.0f ? in[i] : 0.0f;
    }
}
#endif /* __mips__ */

