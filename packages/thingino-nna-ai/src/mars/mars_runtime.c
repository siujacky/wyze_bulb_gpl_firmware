/**
 * @file mars_runtime.c
 * @brief Mars Runtime - Execute .mars models on Ingenic T41 NNA/MXUv3
 *
 * The Mars Runtime is an open-source neural network inference engine designed
 * specifically for the Ingenic T41 SoC found in many IP cameras. It provides:
 *
 * - **Model Loading**: Parse and load `.mars` format models compiled from ONNX
 * - **Memory Management**: Intelligent buffer allocation using NNA-managed DDR
 *   and high-speed ORAM (On-chip RAM) for optimal performance
 * - **Layer Execution**: Optimized implementations of common NN operations:
 *   - Conv2D with MXUv3 SIMD acceleration (16 floats/cycle)
 *   - ORAM-accelerated conv when weights fit (5-20x faster memory access)
 *   - MaxPool, Upsample, Concat, elementwise ops, activations
 * - **Hardware Acceleration**: Leverages MXUv3 vector processing unit with
 *   32 VPR registers (512-bit each = 16 float32 or 64 int8 values)
 *
 * ## Architecture Overview
 *
 * ```
 * .mars file  -->  mars_load_model()  -->  mars_run()  -->  detections
 *     |                  |                     |
 *     v                  v                     v
 *  [Weights]      [DDR/ORAM alloc]     [MXU-accelerated layers]
 * ```
 *
 * ## Performance (TinyDet 4-class on T41 @ 1.5GHz)
 *
 * | Stage         | Time    | Notes                              |
 * |---------------|---------|-----------------------------------|
 * | Model load    | ~100ms  | One-time setup                     |
 * | Inference     | ~1.75s  | With ORAM+MXU acceleration         |
 * | Pre-ORAM      | ~35s    | Scalar fallback                    |
 *
 * ## Key Optimizations
 *
 * 1. **MXU Vectorization**: Process 16 floats per cycle using VPR registers
 * 2. **ORAM Staging**: Stage weights to 640KB on-chip SRAM (7-20x faster)
 * 3. **Buffer Reuse**: Dynamic buffer assignment with liveness analysis
 * 4. **Fused Operations**: Conv+ReLU, Conv+LeakyReLU in single pass
 *
 * @see mars.h for public API
 * @see mxu_conv.c for MXU-accelerated convolution
 * @see mars_nn_hw.c for ORAM/NNDMA infrastructure
 *
 * @copyright 2025 OpenSensor Project
 * @license GPLv3
 */

#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <math.h>
#include <sys/time.h>

#include "mars.h"
#include "mars_runtime.h"
#include "nna.h"
#include "nna_memory.h"
#include "device_internal.h"
#include "mxu_ops.h"

/* Debug flag - set via mars_set_debug() or MARS_DEBUG env var */
static int mars_debug_enabled = 0;

void mars_set_debug(int enable) {
    mars_debug_enabled = enable;
}

int mars_get_debug(void) {
    return mars_debug_enabled;
}

/* Layer timing profiler */
#define MARS_PROFILE_LAYERS 1
static int mars_is_quiet(void) { return nna_get_quiet() && !mars_debug_enabled; }

#if MARS_PROFILE_LAYERS
typedef struct {
    double conv_time_ms;
    double maxpool_time_ms;
    double upsample_time_ms;
    double concat_time_ms;
    double sigmoid_time_ms;
    double mul_time_ms;
    double add_time_ms;
    double reshape_time_ms;
    double transpose_time_ms;
    double silu_time_ms;
    double relu_time_ms;
    double other_time_ms;
    int conv_count;
    int maxpool_count;
    int upsample_count;
    int concat_count;
    int sigmoid_count;
    int mul_count;
    int add_count;
    int reshape_count;
    int transpose_count;
    int silu_count;
    int relu_count;
    int other_count;
} mars_profile_t;

static mars_profile_t g_profile = {0};

static inline double get_time_ms(void) {
    struct timeval tv;
    gettimeofday(&tv, NULL);
    return tv.tv_sec * 1000.0 + tv.tv_usec / 1000.0;
}

static void profile_reset(void) {
    memset(&g_profile, 0, sizeof(g_profile));
}

static void profile_print(void) {
    if (mars_is_quiet()) return;
    double total = g_profile.conv_time_ms + g_profile.maxpool_time_ms +
                   g_profile.upsample_time_ms + g_profile.concat_time_ms +
                   g_profile.sigmoid_time_ms + g_profile.mul_time_ms +
                   g_profile.add_time_ms + g_profile.reshape_time_ms +
                   g_profile.transpose_time_ms + g_profile.silu_time_ms +
                   g_profile.relu_time_ms + g_profile.other_time_ms;

    fprintf(stderr, "\n╔══════════════════════════════════════════════════════════╗\n");
    fprintf(stderr, "║  Layer Profile (%.2f sec total)                          ║\n", total / 1000.0);
    fprintf(stderr, "╠══════════════════════════════════════════════════════════╣\n");
    fprintf(stderr, "║  Conv2D:    %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.conv_time_ms, 100.0 * g_profile.conv_time_ms / total, g_profile.conv_count);
    fprintf(stderr, "║  MaxPool:   %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.maxpool_time_ms, 100.0 * g_profile.maxpool_time_ms / total, g_profile.maxpool_count);
    fprintf(stderr, "║  Upsample:  %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.upsample_time_ms, 100.0 * g_profile.upsample_time_ms / total, g_profile.upsample_count);
    fprintf(stderr, "║  Concat:    %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.concat_time_ms, 100.0 * g_profile.concat_time_ms / total, g_profile.concat_count);
    fprintf(stderr, "║  Sigmoid:   %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.sigmoid_time_ms, 100.0 * g_profile.sigmoid_time_ms / total, g_profile.sigmoid_count);
    fprintf(stderr, "║  SiLU:      %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.silu_time_ms, 100.0 * g_profile.silu_time_ms / total, g_profile.silu_count);
    fprintf(stderr, "║  Mul:       %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.mul_time_ms, 100.0 * g_profile.mul_time_ms / total, g_profile.mul_count);
    fprintf(stderr, "║  Add:       %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.add_time_ms, 100.0 * g_profile.add_time_ms / total, g_profile.add_count);
    fprintf(stderr, "║  Reshape:   %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.reshape_time_ms, 100.0 * g_profile.reshape_time_ms / total, g_profile.reshape_count);
    fprintf(stderr, "║  Transpose: %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.transpose_time_ms, 100.0 * g_profile.transpose_time_ms / total, g_profile.transpose_count);
    fprintf(stderr, "║  ReLU:      %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.relu_time_ms, 100.0 * g_profile.relu_time_ms / total, g_profile.relu_count);
    fprintf(stderr, "║  Other:     %7.2f ms (%5.1f%%) [%3d layers]             ║\n",
            g_profile.other_time_ms, 100.0 * g_profile.other_time_ms / total, g_profile.other_count);
    fprintf(stderr, "╚══════════════════════════════════════════════════════════╝\n\n");
}
#endif

/* External MXU-accelerated convolutions */
extern void conv2d_int8_mxu(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale);

extern void conv2d_int8_nhwc_mxu(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale);

extern void conv2d_int8_nhwc_mxu_act(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale,
    int activation);

extern void conv2d_int8_nhwc_mxu_tiled(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale,
    int activation);

extern void conv2d_float32_mxu(
    const float *input, int in_h, int in_w, int in_c,
    const float *weight, int out_c, int kh, int kw,
    const float *bias,
    float *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float *scratch);

extern void conv2d_float32_nhwc(
    const float *input, int in_h, int in_w, int in_c,
    const float *weight, int out_c, int kh, int kw,
    const float *bias,
    float *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    int dilation_h, int dilation_w,
    int activation);

/* ORAM-accelerated version - stages weights in ORAM for 5-20x faster access */
extern void conv2d_float32_nhwc_oram(
    const float *input, int in_h, int in_w, int in_c,
    const float *weight, int out_c, int kh, int kw,
    const float *bias,
    float *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    int dilation_h, int dilation_w,
    int activation,
    void *oram_base, uint32_t oram_size);

extern void relu_float32_mxu_mt(const float *in, float *out, size_t numel);

/* Always use MXU acceleration - no fallback for Ingenic devices */
#define USE_MXU 1

/* Align value up to alignment */
#define ALIGN_UP(x, align) (((x) + (align) - 1) & ~((align) - 1))

/* Error strings */
static const char* error_strings[] = {
    "OK",
    "Invalid magic number",
    "Version mismatch",
    "Memory allocation failed",
    "Invalid file format",
    "NNA initialization failed",
    "Layer execution failed",
    "Invalid tensor",
    "Invalid layer",
};

const char* mars_get_error_string(mars_error_t err) {
    int idx = -err;
    if (idx >= 0 && idx < (int)(sizeof(error_strings)/sizeof(error_strings[0]))) {
        return error_strings[idx];
    }
    return "Unknown error";
}

/* Calculate tensor size in bytes */
/* Calculate tensor size based on format (returns 0 on invalid ndims/dims or overflow) */
static size_t tensor_byte_size(const mars_tensor_t *t) {
    if (!t || t->ndims == 0 || t->ndims > MARS_MAX_DIMS) return 0;
    size_t elem_size;
    switch (t->dtype) {
        case MARS_DTYPE_FLOAT32: elem_size = 4; break;
        case MARS_DTYPE_INT32:   elem_size = 4; break;
        case MARS_DTYPE_INT16:   elem_size = 2; break;
        case MARS_DTYPE_INT8:    elem_size = 1; break;
        case MARS_DTYPE_UINT8:   elem_size = 1; break;
        case MARS_DTYPE_UINT4:   elem_size = 1; break;  /* 2 elements per byte */
        default: return 0;
    }

    for (uint32_t i = 0; i < t->ndims; i++) {
        if (t->shape[i] <= 0) return 0;
    }

    /* Handle NNA native formats */
    if (t->format == MARS_FORMAT_NDHWC32 && t->ndims >= 4) {
        size_t n = (size_t)t->shape[0];
        size_t c = (size_t)t->shape[1];
        size_t h = (size_t)t->shape[2];
        size_t w = (size_t)t->shape[3];
        size_t d_c32 = (c + 31U) / 32U;
        if (d_c32 == 0 || n > SIZE_MAX / d_c32) return 0;
        size_t acc = n * d_c32;
        if (acc > SIZE_MAX / h) return 0;
        acc *= h;
        if (acc > SIZE_MAX / w) return 0;
        acc *= w;
        if (acc > SIZE_MAX / (32U * elem_size)) return 0;
        return acc * 32U * elem_size;
    }

    if (t->format == MARS_FORMAT_NMHWSOIB2 && t->ndims >= 4) {
        size_t out_ch = (size_t)t->shape[0];
        size_t in_ch  = (size_t)t->shape[1];
        size_t kh = (size_t)t->shape[2];
        size_t kw = (size_t)t->shape[3];
        size_t n_ofp = (out_ch + 31U) / 32U;
        size_t m_ifp = (in_ch + 31U) / 32U;
        if (n_ofp > SIZE_MAX / m_ifp) return 0;
        size_t acc = n_ofp * m_ifp;
        if (acc > SIZE_MAX / kh) return 0;
        acc *= kh;
        if (acc > SIZE_MAX / kw) return 0;
        acc *= kw;
        if (acc > SIZE_MAX / 1024U) return 0;
        return acc * 1024U;
    }

    /* Standard formats */
    size_t numel = 1;
    for (uint32_t i = 0; i < t->ndims; i++) {
        size_t d = (size_t)t->shape[i];
        if (numel > SIZE_MAX / d) return 0;
        numel *= d;
    }

    if (t->dtype == MARS_DTYPE_UINT4) {
        return (numel + 1U) / 2U;  /* 4-bit packed */
    }
    if (numel > SIZE_MAX / elem_size) return 0;
    return numel * elem_size;
}

mars_error_t mars_load_memory(const void *data, size_t size, mars_model_t **out_model) {
    if (!mars_is_quiet()) fprintf(stderr, "Mars: mars_load_memory called, data=%p size=%zu\n", data, size);
    fflush(stderr);

    if (!data || !out_model || size < sizeof(mars_header_t)) {
        return MARS_ERR_INVALID_FILE;
    }

    const uint8_t *ptr = (const uint8_t *)data;

    /* Parse header */
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Parsing header...\n"); fflush(stderr);
    mars_header_t header;
    memcpy(&header, ptr, sizeof(header));
    ptr += sizeof(header);

    /* Validate magic */
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Magic=0x%08x layers=%u tensors=%u\n",
            header.magic, header.num_layers, header.num_tensors);
    fflush(stderr);

    if (header.magic != MARS_MAGIC) {
        fprintf(stderr, "Mars: Invalid magic 0x%08x (expected 0x%08x)\n",
                header.magic, MARS_MAGIC);
        return MARS_ERR_INVALID_MAGIC;
    }

    /* Check version */
    if (header.version_major != MARS_VERSION_MAJOR) {
        fprintf(stderr, "Mars: Version mismatch %d.%d (expected %d.x)\n",
                header.version_major, header.version_minor,
                MARS_VERSION_MAJOR);
        return MARS_ERR_VERSION_MISMATCH;
    }

    /* Validate header counts and buffer bounds before allocating or reading descriptors */
    if (header.num_tensors == 0 || header.num_tensors > MARS_MAX_TENSORS ||
        header.num_layers == 0 || header.num_layers > MARS_MAX_LAYERS ||
        header.num_inputs > 4 || header.num_outputs > 4) {
        fprintf(stderr, "Mars: Invalid header counts (tensors=%u layers=%u in=%u out=%u)\n",
                header.num_tensors, header.num_layers, header.num_inputs, header.num_outputs);
        return MARS_ERR_INVALID_FILE;
    }
    uint64_t meta_bytes = (uint64_t)sizeof(mars_header_t) +
                          (uint64_t)header.num_tensors * (uint64_t)sizeof(mars_tensor_t) +
                          (uint64_t)header.num_layers * (uint64_t)sizeof(mars_layer_t);
    if (meta_bytes > (uint64_t)size) {
        fprintf(stderr, "Mars: Truncated model file (need %llu metadata bytes, have %zu)\n",
                (unsigned long long)meta_bytes, size);
        return MARS_ERR_INVALID_FILE;
    }
    if (header.weights_size > 0) {
        if (header.weights_offset < meta_bytes ||
            header.weights_offset > (uint64_t)size ||
            header.weights_size > (uint64_t)size - header.weights_offset ||
            header.weights_size > (uint64_t)SIZE_MAX) {
            fprintf(stderr, "Mars: Invalid weights bounds (off=%llu sz=%llu file=%zu)\n",
                    (unsigned long long)header.weights_offset,
                    (unsigned long long)header.weights_size, size);
            return MARS_ERR_INVALID_FILE;
        }
    }

    /* Allocate model context */
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Allocating model context...\n"); fflush(stderr);
    mars_model_t *model = (mars_model_t *)calloc(1, sizeof(mars_model_t));
    if (!model) {
        return MARS_ERR_ALLOC_FAILED;
    }

    memcpy(&model->header, &header, sizeof(header));

    /* Allocate tensors array */
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Allocating %u tensors...\n", header.num_tensors); fflush(stderr);
    model->tensors = (mars_runtime_tensor_t *)calloc(header.num_tensors,
                                                       sizeof(mars_runtime_tensor_t));
    if (!model->tensors) {
        free(model);
        return MARS_ERR_ALLOC_FAILED;
    }

    /* Read tensor descriptors and initialize liveness tracking */
    if (!mars_is_quiet()) fprintf(stderr, "Mars: sizeof(mars_header_t)=%zu sizeof(mars_tensor_t)=%zu sizeof(mars_layer_t)=%zu\n",
            sizeof(mars_header_t), sizeof(mars_tensor_t), sizeof(mars_layer_t));
    fflush(stderr);
    for (uint32_t i = 0; i < header.num_tensors; i++) {
        memcpy(&model->tensors[i].desc, ptr, sizeof(mars_tensor_t));
        ptr += sizeof(mars_tensor_t);
        model->tensors[i].desc.name[sizeof(model->tensors[i].desc.name) - 1] = '\0';
        if (model->tensors[i].desc.ndims == 0 || model->tensors[i].desc.ndims > MARS_MAX_DIMS ||
            tensor_byte_size(&model->tensors[i].desc) == 0) {
            fprintf(stderr, "Mars: Invalid tensor %u metadata (ndims=%u dtype=%d)\n",
                    i, model->tensors[i].desc.ndims, model->tensors[i].desc.dtype);
            mars_free(model);
            return MARS_ERR_INVALID_TENSOR;
        }
        /* Initialize liveness: -1 means not yet determined */
        model->tensors[i].produced_at = -1;
        model->tensors[i].last_used_at = -1;
        model->tensors[i].buffer_idx = -1;
        /* Debug: print first few tensor formats */
        if (i < 3) {
            if (!mars_is_quiet()) fprintf(stderr, "Mars: Tensor %d: name='%s' dtype=%d format=%d ndims=%d shape=[%d,%d,%d,%d]\n",
                    i, model->tensors[i].desc.name, model->tensors[i].desc.dtype, model->tensors[i].desc.format,
                    model->tensors[i].desc.ndims, model->tensors[i].desc.shape[0], model->tensors[i].desc.shape[1],
                    model->tensors[i].desc.shape[2], model->tensors[i].desc.shape[3]);
            fflush(stderr);
        }
    }
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Tensors loaded\n"); fflush(stderr);

    /* Allocate layers array */
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Allocating %u layers...\n", header.num_layers); fflush(stderr);
    model->layers = (mars_runtime_layer_t *)calloc(header.num_layers,
                                                     sizeof(mars_runtime_layer_t));
    if (!model->layers) {
        mars_free(model);
        return MARS_ERR_ALLOC_FAILED;
    }

    /* Read and validate layer descriptors */
    for (uint32_t i = 0; i < header.num_layers; i++) {
        memcpy(&model->layers[i].desc, ptr, sizeof(mars_layer_t));
        ptr += sizeof(mars_layer_t);
        if (model->layers[i].desc.num_inputs > 4 || model->layers[i].desc.num_outputs > 4) {
            fprintf(stderr, "Mars: Invalid layer %u I/O counts (in=%u out=%u)\n",
                    i, model->layers[i].desc.num_inputs, model->layers[i].desc.num_outputs);
            mars_free(model);
            return MARS_ERR_INVALID_LAYER;
        }
    }
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Layers loaded\n"); fflush(stderr);

    /*
     * Build tensor liveness table:
     * - produced_at: layer index where tensor is produced (output of layer)
     * - last_used_at: layer index where tensor is last consumed (input to layer)
     * This allows dynamic buffer assignment during execution.
     */
    for (uint32_t layer_idx = 0; layer_idx < header.num_layers; layer_idx++) {
        mars_layer_t *layer = &model->layers[layer_idx].desc;

        /* Mark outputs as produced at this layer */
        for (uint32_t o = 0; o < layer->num_outputs; o++) {
            uint32_t tid = layer->output_tensor_ids[o];
            if (tid < header.num_tensors) {
                model->tensors[tid].produced_at = (int32_t)layer_idx;
            }
        }

        /* Update last_used_at for all inputs */
        for (uint32_t i = 0; i < layer->num_inputs; i++) {
            uint32_t tid = layer->input_tensor_ids[i];
            if (tid < header.num_tensors) {
                model->tensors[tid].last_used_at = (int32_t)layer_idx;
            }
        }
    }
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Tensor liveness computed\n"); fflush(stderr);

    /* Get NNA resources */
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Getting NNA resources...\n"); fflush(stderr);
    /* Get DDR for weights (single chunk) */
    model->ddr_base = nna_device_get_ddr();
    if (!mars_is_quiet()) fprintf(stderr, "Mars: ddr_base=%p (for weights)\n", model->ddr_base); fflush(stderr);
    model->ddr_paddr = (void *)(uintptr_t)nna_device_get_ddr_pbase();
    model->ddr_size = nna_device_get_ddr_size();
    if (!mars_is_quiet()) fprintf(stderr, "Mars: ddr_size=%zu bytes (%zu MB)\n", model->ddr_size, model->ddr_size / (1024*1024)); fflush(stderr);
    model->oram_base = nna_device_get_oram();
    model->oram_paddr = (void *)(uintptr_t)nna_device_get_oram_pbase();
    model->oram_size = nna_device_get_oram_size();
    if (model->oram_size == 0) model->oram_size = 384 * 1024;

    /* Load weights into DDR */
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Loading weights (offset=%llu, size=%llu)\n",
            (unsigned long long)header.weights_offset, (unsigned long long)header.weights_size);
    fflush(stderr);

    if (header.weights_size > 0) {
        const uint8_t *weights_src = (const uint8_t *)data + (size_t)header.weights_offset;
        model->weights_size = (size_t)header.weights_size;

        if (!model->ddr_base || model->weights_size > model->ddr_size) {
            fprintf(stderr, "Mars: Weights invalid or too large (ddr=%p %zu > %zu)\n",
                    model->ddr_base, model->weights_size, model->ddr_size);
            mars_free(model);
            return MARS_ERR_ALLOC_FAILED;
        }

        if (!mars_is_quiet()) fprintf(stderr, "Mars: Copying %zu bytes to DDR at %p\n",
                model->weights_size, model->ddr_base);
        memcpy(model->ddr_base, weights_src, model->weights_size);
        model->weights = model->ddr_base;
        if (!mars_is_quiet()) fprintf(stderr, "Mars: Weights loaded successfully\n");
    }

    /*
     * DYNAMIC TENSOR ALLOCATION STRATEGY
     *
     * Each tensor is allocated via nna_malloc_phys() from the nmem pool.
     * This allows us to use all available nmem (~29MB) instead of being
     * limited to pre-allocated chunks.
     *
     * We allocate:
     * 1. I/O tensors (input/output) - always need dedicated buffers
     * 2. Long-lived tensors (skip connections) - need to persist across layers
     * 3. Working buffers for short-lived tensors - can be reused
     */

    /* Find max tensor size for working buffers */
    size_t max_intermediate_size = 0;
    const int32_t LONG_LIVED_THRESHOLD = 5;

    for (uint32_t i = 0; i < header.num_tensors; i++) {
        mars_runtime_tensor_t *rt = &model->tensors[i];
        if (rt->desc.data_size > 0) continue;  /* Weight tensor */
        if (rt->produced_at < 0) continue;  /* Input tensor */
        if (rt->last_used_at < 0) continue;  /* Output tensor */
        size_t sz = ALIGN_UP(tensor_byte_size(&rt->desc), 64);
        if (sz > 2 * 1024 * 1024) {
            fprintf(stderr, "Mars: WARN large tensor T%u fmt=%d nd=%u shape=[%d,%d,%d,%d] sz=%zu\n",
                    i, rt->desc.format, rt->desc.ndims,
                    rt->desc.shape[0], rt->desc.shape[1], rt->desc.shape[2], rt->desc.shape[3], sz);
        }
        if (sz > max_intermediate_size) max_intermediate_size = sz;
    }

    if (!mars_is_quiet()) fprintf(stderr, "Mars: Max intermediate tensor: %zu bytes\n", max_intermediate_size);

    /*
     * DYNAMIC ALLOCATION via nna_malloc_phys()
     * Each tensor gets its own allocation from the nmem pool.
     * This gives us access to the full ~29MB nmem instead of limited chunks.
     */

    /* Allocate input tensors */
    for (uint32_t n = 0; n < header.num_inputs; n++) {
        uint32_t tid = header.input_tensor_ids[n];
        if (tid >= header.num_tensors) continue;
        mars_runtime_tensor_t *rt = &model->tensors[tid];
        if (rt->desc.data_size > 0) continue;

        size_t sz = ALIGN_UP(tensor_byte_size(&rt->desc), 64);
        void *paddr = NULL;
        rt->vaddr = nna_malloc_phys(sz, &paddr);
        if (rt->vaddr == NULL) {
            fprintf(stderr, "Mars: Failed to allocate input tensor %u (%zu bytes)\n", tid, sz);
            mars_free(model);
            return MARS_ERR_ALLOC_FAILED;
        }
        rt->paddr = paddr;
        rt->alloc_size = sz;
        rt->buffer_idx = -1;  /* Dedicated buffer */
        if (!mars_is_quiet()) fprintf(stderr, "Mars: Input tensor %u: %zu bytes at vaddr=%p paddr=%p\n",
                tid, sz, rt->vaddr, rt->paddr);
    }

    /* Allocate output tensors - use regular malloc since they only need CPU access */
    for (uint32_t n = 0; n < header.num_outputs; n++) {
        uint32_t tid = header.output_tensor_ids[n];
        if (tid >= header.num_tensors) continue;
        mars_runtime_tensor_t *rt = &model->tensors[tid];
        if (rt->desc.data_size > 0) continue;
        if (rt->vaddr != NULL) continue;

        size_t sz = ALIGN_UP(tensor_byte_size(&rt->desc), 64);
        /* Output tensors don't need NNA DMA access, just CPU read */
        rt->vaddr = aligned_alloc(64, sz);
        if (rt->vaddr == NULL) {
            fprintf(stderr, "Mars: Failed to allocate output tensor %u (%zu bytes)\n", tid, sz);
            mars_free(model);
            return MARS_ERR_ALLOC_FAILED;
        }
        rt->paddr = NULL;  /* No physical address needed for CPU-only access */
        rt->alloc_size = sz;
        rt->buffer_idx = -2;  /* Mark as CPU-only buffer (different from -1 dedicated NNA buffer) */
        if (!mars_is_quiet()) fprintf(stderr, "Mars: Output tensor %u: %zu bytes at vaddr=%p (CPU-only)\n",
                tid, sz, rt->vaddr);
    }

    /* Allocate working buffers FIRST (before skip tensors) to claim large contiguous blocks */
    size_t buffer_size = ALIGN_UP(max_intermediate_size, 64);
    if (buffer_size < 256 * 1024) buffer_size = 256 * 1024;  /* 256KB minimum */

    model->num_work_buffers = MARS_MAX_WORK_BUFFERS;
    model->work_buffer_size = buffer_size;

    for (uint32_t b = 0; b < model->num_work_buffers; b++) {
        void *paddr = NULL;
        model->work_buffers[b] = nna_malloc_phys(buffer_size, &paddr);
        if (model->work_buffers[b] == NULL) {
            fprintf(stderr, "Mars: Failed to allocate working buffer %u (%zu bytes)\n", b, buffer_size);
            mars_free(model);
            return MARS_ERR_ALLOC_FAILED;
        }
        model->work_buffers_paddr[b] = paddr;
        model->buffer_tensor[b] = -1;  /* Initially free */
    }
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Allocated %u working buffers of %zu bytes each\n",
            model->num_work_buffers, buffer_size);

    /* Allocate long-lived intermediate tensors (skip connections) */
    uint32_t skip_alloc_count = 0;
    for (uint32_t i = 0; i < header.num_tensors; i++) {
        mars_runtime_tensor_t *rt = &model->tensors[i];
        if (rt->vaddr != NULL) continue;  /* Already allocated */
        if (rt->desc.data_size > 0) continue;  /* Weight tensor */
        if (rt->produced_at < 0) continue;  /* Input tensor */
        if (rt->last_used_at < 0) continue;  /* Output tensor */

        int32_t span = rt->last_used_at - rt->produced_at;
        if (span > LONG_LIVED_THRESHOLD) {
            size_t sz = ALIGN_UP(tensor_byte_size(&rt->desc), 64);
            void *paddr = NULL;
            rt->vaddr = nna_malloc_phys(sz, &paddr);
            if (rt->vaddr == NULL) {
                fprintf(stderr, "Mars: Failed to allocate skip tensor %u (%zu bytes)\n", i, sz);
                mars_free(model);
                return MARS_ERR_ALLOC_FAILED;
            }
            rt->paddr = paddr;
            rt->alloc_size = sz;
            rt->buffer_idx = -1;
            skip_alloc_count++;
        }
    }
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Allocated %u skip-connection tensors\n", skip_alloc_count);

    /* Assign weight tensors - these have fixed memory from the weights section */
    for (uint32_t i = 0; i < header.num_tensors; i++) {
        mars_runtime_tensor_t *rt = &model->tensors[i];
        if (rt->vaddr != NULL) continue;  /* Already allocated */
        if (rt->desc.data_size > 0) {
            if (!model->ddr_base ||
                rt->desc.data_offset > (uint64_t)model->weights_size ||
                rt->desc.data_size > (uint64_t)model->weights_size - rt->desc.data_offset ||
                rt->desc.data_offset > (uint64_t)model->ddr_size ||
                rt->desc.data_size > (uint64_t)model->ddr_size - rt->desc.data_offset) {
                fprintf(stderr, "Mars: Weight tensor %u out of bounds (off=%llu sz=%llu weights=%zu)\n",
                        i, (unsigned long long)rt->desc.data_offset,
                        (unsigned long long)rt->desc.data_size, model->weights_size);
                mars_free(model);
                return MARS_ERR_INVALID_TENSOR;
            }
            /* Weight tensor - assign from weights section */
            rt->vaddr = (uint8_t *)model->ddr_base + (size_t)rt->desc.data_offset;
            rt->paddr = (uint8_t *)model->ddr_paddr + (size_t)rt->desc.data_offset;
            rt->alloc_size = (size_t)rt->desc.data_size;
            rt->buffer_idx = -1;  /* Dedicated (weight) buffer */
        }
        /* Short-lived intermediate tensors will be assigned dynamically during execution */
    }

    if (!mars_is_quiet()) fprintf(stderr, "Mars: Using dynamic nna_malloc() for tensor allocation\n");
    if (!mars_is_quiet()) fprintf(stderr, "Mars: %u working buffers available for short-lived tensors\n",
            model->num_work_buffers);

#if USE_MXU
    /* Initialize MXU for compute operations using dedicated nmem scratch page */
    if (!mxu_is_initialized()) {
        void *mxu_buf = nna_device_get_mxu_scratch();
        mxu_init(mxu_buf ? mxu_buf : model->ddr_base);
        if (!nna_get_quiet()) {
            if (!mars_is_quiet()) fprintf(stderr, "Mars: MXU initialized for SIMD acceleration\n");
        }
    }
#endif

    *out_model = model;
    return MARS_OK;
}

mars_error_t mars_load_file(const char *path, mars_model_t **model) {
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Opening file %s\n", path); fflush(stderr);

    FILE *fp = fopen(path, "rb");
    if (!fp) {
        fprintf(stderr, "Mars: Cannot open %s\n", path);
        return MARS_ERR_INVALID_FILE;
    }
    if (!mars_is_quiet()) fprintf(stderr, "Mars: File opened, getting size...\n"); fflush(stderr);

    if (fseek(fp, 0, SEEK_END) != 0) {
        fclose(fp);
        return MARS_ERR_INVALID_FILE;
    }
    long size = ftell(fp);
    if (size <= 0 || fseek(fp, 0, SEEK_SET) != 0) {
        fclose(fp);
        return MARS_ERR_INVALID_FILE;
    }
    if (!mars_is_quiet()) fprintf(stderr, "Mars: File size = %ld bytes\n", size); fflush(stderr);

    void *data = malloc((size_t)size);
    if (!data) {
        fclose(fp);
        return MARS_ERR_ALLOC_FAILED;
    }
    if (!mars_is_quiet()) fprintf(stderr, "Mars: Allocated buffer at %p\n", data); fflush(stderr);

    if (!mars_is_quiet()) fprintf(stderr, "Mars: Reading file...\n"); fflush(stderr);
    if (fread(data, 1, size, fp) != (size_t)size) {
        free(data);
        fclose(fp);
        return MARS_ERR_INVALID_FILE;
    }
    fclose(fp);
    if (!mars_is_quiet()) fprintf(stderr, "Mars: File read complete\n"); fflush(stderr);

    mars_error_t err = mars_load_memory(data, size, model);
    if (!mars_is_quiet()) fprintf(stderr, "Mars: mars_load_memory returned %d\n", err); fflush(stderr);
    free(data);  /* Model copies what it needs */
    return err;
}

void mars_free(mars_model_t *model) {
    if (!model) return;

    /* Free dynamically allocated tensors (I/O, skip connections, runtime) */
    if (model->tensors) {
        for (uint32_t i = 0; i < model->header.num_tensors; i++) {
            mars_runtime_tensor_t *rt = &model->tensors[i];
            /* buffer_idx == -1 means dedicated buffer via nna_malloc
             * buffer_idx == -2 means CPU-only buffer via malloc (output tensors)
             * buffer_idx == -3 means runtime dynamic allocation
             * Skip weight tensors (they point into DDR weight section) */
            if (rt->vaddr != NULL && rt->desc.data_size == 0 &&
                (rt->buffer_idx == -1 || rt->buffer_idx == -2 || rt->buffer_idx == -3)) {
                /* Don't free if it's part of the weights DDR block */
                if (model->ddr_base == NULL ||
                    rt->vaddr < model->ddr_base ||
                    (uintptr_t)rt->vaddr >= (uintptr_t)model->ddr_base + model->ddr_size) {
                    if (rt->buffer_idx == -2) {
                        /* CPU-only buffer allocated with aligned_alloc */
                        free(rt->vaddr);
                    } else {
                        /* NNA buffer allocated with nna_malloc */
                        nna_free(rt->vaddr);
                    }
                    rt->vaddr = NULL;
                }
            }
        }
    }

    /* Free working buffers */
    for (uint32_t b = 0; b < model->num_work_buffers; b++) {
        if (model->work_buffers[b] != NULL) {
            nna_free(model->work_buffers[b]);
            model->work_buffers[b] = NULL;
        }
    }

    if (model->layers) free(model->layers);
    if (model->tensors) free(model->tensors);
    free(model);
}

mars_runtime_tensor_t* mars_get_input(mars_model_t *model, int index) {
    if (!model || index < 0 || (uint32_t)index >= model->header.num_inputs) {
        return NULL;
    }
    uint32_t tid = model->header.input_tensor_ids[index];
    if (tid >= model->header.num_tensors) return NULL;
    return &model->tensors[tid];
}

mars_runtime_tensor_t* mars_get_output(mars_model_t *model, int index) {
    if (!model || index < 0 || (uint32_t)index >= model->header.num_outputs) {
        return NULL;
    }
    uint32_t tid = model->header.output_tensor_ids[index];
    if (tid >= model->header.num_tensors) return NULL;
    return &model->tensors[tid];
}

int mars_get_num_inputs(mars_model_t *model) {
    return model ? model->header.num_inputs : 0;
}

int mars_get_num_outputs(mars_model_t *model) {
    return model ? model->header.num_outputs : 0;
}

void mars_print_summary(mars_model_t *model) {
    if (!model) return;

    printf("\n╔══════════════════════════════════════════════════════════╗\n");
    printf("║  Mars Model Summary                                      ║\n");
    printf("╚══════════════════════════════════════════════════════════╝\n\n");

    printf("Layers: %u\n", model->header.num_layers);
    printf("Tensors: %u\n", model->header.num_tensors);
    printf("Inputs: %u\n", model->header.num_inputs);
    printf("Outputs: %u\n", model->header.num_outputs);
    printf("Weights: %zu bytes\n", model->weights_size);
    printf("\n");
}

/* Forward declaration for layer execution */
static mars_error_t execute_layer(mars_model_t *model, mars_runtime_layer_t *layer);

/*
 * Dynamic buffer assignment: Find a free buffer for a tensor at the given layer
 *
 * A buffer is "free" if:
 * - It has never been used (buffer_tensor[b] == -1), OR
 * - The tensor it holds is "dead" (last_used_at < current_layer_idx)
 *
 * We also must avoid buffers that hold any input to the current layer.
 */
static int find_free_buffer(mars_model_t *model, uint32_t layer_idx, mars_layer_t *layer) {
    /* First, build a set of buffer indices that are "forbidden" (holding layer inputs) */
    int forbidden[MARS_MAX_WORK_BUFFERS] = {0};

    for (uint32_t i = 0; i < layer->num_inputs; i++) {
        uint32_t tid = layer->input_tensor_ids[i];
        if (tid >= model->header.num_tensors) continue;
        mars_runtime_tensor_t *rt = &model->tensors[tid];
        if (rt->buffer_idx >= 0 && rt->buffer_idx < (int8_t)model->num_work_buffers) {
            forbidden[rt->buffer_idx] = 1;
        }
    }

    /* Find a buffer that is not forbidden and is either free or holds a dead tensor */
    for (uint32_t b = 0; b < model->num_work_buffers; b++) {
        if (forbidden[b]) continue;

        int32_t held_tensor = model->buffer_tensor[b];
        if (held_tensor < 0) {
            /* Buffer never used - it's free */
            return (int)b;
        }

        /* Check if the held tensor is dead (last_used_at < current layer) */
        mars_runtime_tensor_t *held_rt = &model->tensors[held_tensor];
        if (held_rt->last_used_at < (int32_t)layer_idx) {
            /* Tensor is dead - buffer is available */
            return (int)b;
        }
    }

    /* No free buffer found - this shouldn't happen with proper liveness analysis */
    return -1;
}

/*
 * Assign buffers to output tensors before layer execution
 * Uses dynamic allocation via nna_malloc_phys() when working buffers are full
 */
static void assign_output_buffers(mars_model_t *model, uint32_t layer_idx) {
    mars_layer_t *layer = &model->layers[layer_idx].desc;

    for (uint32_t o = 0; o < layer->num_outputs; o++) {
        uint32_t tid = layer->output_tensor_ids[o];
        if (tid >= model->header.num_tensors) continue;

        mars_runtime_tensor_t *rt = &model->tensors[tid];

        /* Skip if already has dedicated memory (I/O or weight tensor) */
        if (rt->vaddr != NULL) continue;

        /* Try to find a free working buffer first */
        int buf_idx = find_free_buffer(model, layer_idx, layer);
        if (buf_idx >= 0) {
            /* Assign the working buffer */
            rt->vaddr = model->work_buffers[buf_idx];
            rt->paddr = model->work_buffers_paddr[buf_idx];
            rt->alloc_size = model->work_buffer_size;
            rt->buffer_idx = (int8_t)buf_idx;
            model->buffer_tensor[buf_idx] = (int32_t)tid;
        } else {
            /* No free working buffer - allocate dynamically */
            size_t sz = ALIGN_UP(tensor_byte_size(&rt->desc), 64);
            void *paddr = NULL;
            rt->vaddr = nna_malloc_phys(sz, &paddr);
            if (rt->vaddr == NULL) {
                fprintf(stderr, "Mars: ERROR - Failed to allocate tensor %u (%zu bytes) at layer %u!\n",
                        tid, sz, layer_idx);
                return;
            }
            rt->paddr = paddr;
            rt->alloc_size = sz;
            rt->buffer_idx = -3;  /* Mark as dynamically allocated at runtime */
        }
    }
}

/*
 * Free dynamically allocated tensors that are no longer needed after a layer
 */
static void free_dead_tensors(mars_model_t *model, uint32_t layer_idx) {
    for (uint32_t i = 0; i < model->header.num_tensors; i++) {
        mars_runtime_tensor_t *rt = &model->tensors[i];

        /* Only free tensors that were dynamically allocated at runtime */
        if (rt->buffer_idx != -3) continue;

        /* Check if this tensor is now dead (last_used_at <= current layer) */
        if (rt->last_used_at >= 0 && rt->last_used_at <= (int32_t)layer_idx) {
            /* This tensor is no longer needed - free it */
            nna_free(rt->vaddr);
            rt->vaddr = NULL;
            rt->paddr = NULL;
            rt->alloc_size = 0;
            rt->buffer_idx = -1;
        }
    }
}

mars_error_t mars_run(mars_model_t *model) {
    if (!model) return MARS_ERR_INVALID_FILE;

#if MARS_PROFILE_LAYERS
    profile_reset();
#endif

    /* Reset execution flags and buffer assignments */
    for (uint32_t i = 0; i < model->header.num_layers; i++) {
        model->layers[i].is_executed = false;
    }

    /* Reset working buffer tracking */
    for (uint32_t b = 0; b < model->num_work_buffers; b++) {
        model->buffer_tensor[b] = -1;  /* All buffers free */
    }

    /* Reset intermediate tensor assignments (keep I/O and weight assignments) */
    for (uint32_t i = 0; i < model->header.num_tensors; i++) {
        mars_runtime_tensor_t *rt = &model->tensors[i];
        if (rt->buffer_idx >= 0) {
            /* This was a dynamically assigned tensor - clear it */
            rt->vaddr = NULL;
            rt->paddr = NULL;
            rt->buffer_idx = -1;
        }
    }

    /* Execute layers in order with dynamic buffer assignment */
    for (uint32_t i = 0; i < model->header.num_layers; i++) {
        /* Dynamically assign output buffers for this layer */
        assign_output_buffers(model, i);

        /* Progress indicator every 20 layers */
        if (!mars_is_quiet() && ((i % 20 == 0) || i == model->header.num_layers - 1)) {
            fprintf(stderr, "  Layer %u/%u...\r", i, model->header.num_layers);
            fflush(stderr);
        }

        mars_error_t err = execute_layer(model, &model->layers[i]);
        if (err != MARS_OK) {
            fprintf(stderr, "\nMars: Layer %u execution failed (type=%u)\n", i, model->layers[i].desc.type);
            /* Free any dynamically allocated (-3) tensors so daemon mode never leaks nmem on error */
            for (uint32_t t = 0; t < model->header.num_tensors; t++) {
                mars_runtime_tensor_t *rt = &model->tensors[t];
                if (rt->buffer_idx == -3 && rt->vaddr) {
                    nna_free(rt->vaddr);
                    rt->vaddr = NULL;
                    rt->paddr = NULL;
                    rt->alloc_size = 0;
                    rt->buffer_idx = -1;
                }
            }
            return err;
        }
        model->layers[i].is_executed = true;

        /* Free dynamically allocated tensors that are no longer needed */
        free_dead_tensors(model, i);
    }

#if MARS_PROFILE_LAYERS
    profile_print();
#endif

    model->inference_count++;
    return MARS_OK;
}

/* Software INT8 convolution - NHWC format */
static void conv2d_int8_sw(
    const int8_t *input, int in_h, int in_w, int in_c,
    const int8_t *weight, int out_c, int kh, int kw,
    const int32_t *bias,
    int8_t *output, int out_h, int out_w,
    int stride_h, int stride_w,
    int pad_top, int pad_left,
    float in_scale, float w_scale, float out_scale)
{
    /* Quantization: out = clamp((sum * in_scale * w_scale) / out_scale) */
    if (out_scale <= 0.0f) return;
    float combined_scale = (in_scale * w_scale) / out_scale;

    for (int oc = 0; oc < out_c; oc++) {
        for (int oh = 0; oh < out_h; oh++) {
            for (int ow = 0; ow < out_w; ow++) {
                int32_t sum = bias ? bias[oc] : 0;

                for (int khi = 0; khi < kh; khi++) {
                    for (int kwi = 0; kwi < kw; kwi++) {
                        int ih = oh * stride_h - pad_top + khi;
                        int iw = ow * stride_w - pad_left + kwi;

                        if (ih >= 0 && ih < in_h && iw >= 0 && iw < in_w) {
                            for (int ic = 0; ic < in_c; ic++) {
                                /* NHWC input: [batch, h, w, c] */
                                int in_idx = ih * in_w * in_c + iw * in_c + ic;
                                /* OHWI weight: [out_c, kh, kw, in_c] */
                                int w_idx = oc * kh * kw * in_c + khi * kw * in_c + kwi * in_c + ic;
                                sum += (int32_t)input[in_idx] * (int32_t)weight[w_idx];
                            }
                        }
                    }
                }

                /* Apply scale and clamp to int8 range */
                float scaled = sum * combined_scale;
                int32_t result = (int32_t)(scaled + (scaled >= 0 ? 0.5f : -0.5f));
                if (result > 127) result = 127;
                if (result < -128) result = -128;

                /* NHWC output */
                int out_idx = oh * out_w * out_c + ow * out_c + oc;
                output[out_idx] = (int8_t)result;
            }
        }
    }
}

/* Execute Conv2D layer */
static mars_error_t execute_conv2d(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;
    const mars_conv_params_t *params = &desc->params.conv;

    /* Get input tensor */
    uint32_t in_id = desc->input_tensor_ids[0];
    mars_runtime_tensor_t *input = NULL;
    for (uint32_t i = 0; i < model->header.num_tensors; i++) {
        if (model->tensors[i].desc.id == in_id) {
            input = &model->tensors[i];
            break;
        }
    }
    if (!input || !input->vaddr) return MARS_ERR_INVALID_TENSOR;

    /* Get output tensor */
    uint32_t out_id = desc->output_tensor_ids[0];
    mars_runtime_tensor_t *output = NULL;
    for (uint32_t i = 0; i < model->header.num_tensors; i++) {
        if (model->tensors[i].desc.id == out_id) {
            output = &model->tensors[i];
            break;
        }
    }
    if (!output || !output->vaddr) return MARS_ERR_INVALID_TENSOR;

    /* Get weight tensor */
    uint32_t w_id = params->weight_tensor_id;
    mars_runtime_tensor_t *weight = NULL;
    for (uint32_t i = 0; i < model->header.num_tensors; i++) {
        if (model->tensors[i].desc.id == w_id) {
            weight = &model->tensors[i];
            break;
        }
    }
    if (!weight || !weight->vaddr) return MARS_ERR_INVALID_TENSOR;

    /* Get bias tensor (optional) */
    uint32_t b_id = params->bias_tensor_id;
    mars_runtime_tensor_t *bias = NULL;
    if (b_id != 0xFFFFFFFF) {
        for (uint32_t i = 0; i < model->header.num_tensors; i++) {
            if (model->tensors[i].desc.id == b_id) {
                bias = &model->tensors[i];
                break;
            }
        }
    }

    /* Check data format - NHWC (7) or NCHW (0) */
    int is_nhwc = (input->desc.format == MARS_FORMAT_NHWC);
    int out_is_nhwc = (output->desc.format == MARS_FORMAT_NHWC);

    /* Extract dimensions based on format */
    int in_c, in_h, in_w, out_c, out_h, out_w;
    if (is_nhwc) {
        /* NHWC: [N, H, W, C] */
        in_h = input->desc.shape[1];
        in_w = input->desc.shape[2];
        in_c = input->desc.shape[3];
    } else {
        /* NCHW: [N, C, H, W] */
        in_c = input->desc.shape[1];
        in_h = input->desc.shape[2];
        in_w = input->desc.shape[3];
    }

    /* Output format should match input format */
    if (out_is_nhwc) {
        /* NHWC: [N, H, W, C] */
        out_h = output->desc.shape[1];
        out_w = output->desc.shape[2];
        out_c = output->desc.shape[3];
    } else {
        /* NCHW: [N, C, H, W] */
        out_c = output->desc.shape[1];
        out_h = output->desc.shape[2];
        out_w = output->desc.shape[3];
    }

    /* Calculate padding based on mode */
    int pad_top = 0, pad_left = 0;
    if (params->padding == MARS_PAD_SAME) {
        int pad_h = (out_h - 1) * params->stride_h + params->kernel_h - in_h;
        int pad_w = (out_w - 1) * params->stride_w + params->kernel_w - in_w;
        pad_top = pad_h / 2;
        pad_left = pad_w / 2;
    } else if (params->padding == MARS_PAD_EXPLICIT) {
        /* Use explicit padding values from the model */
        pad_top = params->pad_top;
        pad_left = params->pad_left;
    }

    /* Check if float32 model */
    int is_float = (input->desc.dtype == MARS_DTYPE_FLOAT32);

    /* Debug: print scales for first few convs */
    static int conv_count = 0;
    if (!mars_is_quiet() && conv_count < 3) {
        printf("  Conv2D[%d]: %dx%dx%d -> %dx%dx%d (k=%dx%d, s=%d) [%s%s%s]\n",
               conv_count, in_h, in_w, in_c, out_h, out_w, out_c,
               params->kernel_h, params->kernel_w, params->stride_h,
               is_float ? "F32-" : "INT8-",
               USE_MXU ? "MXU" : "SW",
               is_nhwc ? "-NHWC" : "");
        printf("    Scales: in=%.6f w=%.6f out=%.6f\n",
               input->desc.scale, weight->desc.scale, output->desc.scale);
        printf("    Combined scale: %.10f\n",
               (input->desc.scale * weight->desc.scale) / output->desc.scale);
        conv_count++;
    } else if (!mars_is_quiet()) {
        printf("  Conv2D: %dx%dx%d -> %dx%dx%d (k=%dx%d, s=%d) [%s%s%s]\n",
               in_h, in_w, in_c, out_h, out_w, out_c,
               params->kernel_h, params->kernel_w, params->stride_h,
               is_float ? "F32-" : "INT8-",
               USE_MXU ? "MXU" : "SW",
               is_nhwc ? "-NHWC" : "");
        /* Debug: print detection head outputs */
        if (out_c == 255) {
            float dbg_combined = (input->desc.scale * weight->desc.scale) / output->desc.scale;
            printf("    [DET HEAD] out_id=%u buf_idx=%d vaddr=%p\n",
                   out_id, output->buffer_idx, output->vaddr);
            printf("    [DET HEAD] Scales: in=%.6f w=%.6f out=%.6f combined=%.10f\n",
                   input->desc.scale, weight->desc.scale, output->desc.scale, dbg_combined);
            /* Debug: check input and weight values */
            int8_t *dbg_in = (int8_t*)input->vaddr;
            int8_t *dbg_w = (int8_t*)weight->vaddr;
            printf("    [DET HEAD] Input first 16: ");
            for (int i = 0; i < 16; i++) printf("%d ", dbg_in[i]);
            printf("\n");
            printf("    [DET HEAD] Weight first 16 (oc=0): ");
            for (int i = 0; i < 16; i++) printf("%d ", dbg_w[i]);
            printf("\n");
            printf("    [DET HEAD] Weight at oc=4 (obj): ");
            for (int i = 0; i < 16; i++) printf("%d ", dbg_w[4*in_c + i]);
            printf("\n");
            if (bias) {
                int32_t *dbg_b = (int32_t*)bias->vaddr;
                printf("    [DET HEAD] Bias first 8: %d %d %d %d %d %d %d %d\n",
                       dbg_b[0], dbg_b[1], dbg_b[2], dbg_b[3],
                       dbg_b[4], dbg_b[5], dbg_b[6], dbg_b[7]);
            }
            /* Manual dot product verification for channel 0 */
            int32_t dbg_sum = 0;
            for (int i = 0; i < in_c; i++) {
                dbg_sum += (int32_t)dbg_in[i] * (int32_t)dbg_w[i];  /* oc=0 */
            }
            if (bias) dbg_sum += ((int32_t*)bias->vaddr)[0];
            int32_t dbg_result = (int32_t)(dbg_sum * dbg_combined + (dbg_sum >= 0 ? 0.5f : -0.5f));
            if (dbg_result > 127) dbg_result = 127;
            if (dbg_result < -128) dbg_result = -128;
            printf("    [DET HEAD VERIFY] oc=0: dot=%d, +bias=%d, scaled=%d (expected=%d)\n",
                   dbg_sum - (bias ? ((int32_t*)bias->vaddr)[0] : 0), dbg_sum, dbg_result,
                   ((int8_t*)output->vaddr)[0]);
        }
    }

    /* MXU-accelerated convolution paths (Ingenic only - no fallback) */
    if (mars_debug_enabled) {
        fprintf(stderr, "  [DBG] is_float=%d is_nhwc=%d\n", is_float, is_nhwc);
    }
    if (is_float && is_nhwc) {
        static int nhwc_conv_count = 0;
        if (mars_debug_enabled) {
            fprintf(stderr, "  >>> ENTERING FLOAT32 NHWC CONV PATH (count=%d) <<<\n", nhwc_conv_count);
            if (nhwc_conv_count < 2) {
                float *dbg_w = (float *)weight->vaddr;
                float *dbg_in = (float *)input->vaddr;
                fprintf(stderr, "  [DEBUG CONV%d] Weight first 20: ", nhwc_conv_count);
                for (int i = 0; i < 20; i++) fprintf(stderr, "%.4f ", dbg_w[i]);
                fprintf(stderr, "\n");
                fprintf(stderr, "  [DEBUG CONV%d] Input first 20: ", nhwc_conv_count);
                for (int i = 0; i < 20; i++) fprintf(stderr, "%.4f ", dbg_in[i]);
                fprintf(stderr, "\n");
            }
            fprintf(stderr, "  [DBG] params->activation=%d dilation=%dx%d\n",
                    params->activation, params->dilation_h, params->dilation_w);
        }
        nhwc_conv_count++;

        /* Float32 NHWC convolution with fused activation
         * Use ORAM-accelerated version if weights fit in ORAM */
        uint32_t weight_size = out_c * params->kernel_h * params->kernel_w * in_c * sizeof(float);

        if (model->oram_base && weight_size <= model->oram_size) {
            /* ORAM path - 5-20x faster weight access */
            conv2d_float32_nhwc_oram(
                (float *)input->vaddr, in_h, in_w, in_c,
                (float *)weight->vaddr, out_c, params->kernel_h, params->kernel_w,
                bias ? (float *)bias->vaddr : NULL,
                (float *)output->vaddr, out_h, out_w,
                params->stride_h, params->stride_w,
                pad_top, pad_left,
                params->dilation_h, params->dilation_w,
                params->activation,
                model->oram_base, model->oram_size
            );
        } else {
            /* DDR path - weights too large for ORAM */
            conv2d_float32_nhwc(
                (float *)input->vaddr, in_h, in_w, in_c,
                (float *)weight->vaddr, out_c, params->kernel_h, params->kernel_w,
                bias ? (float *)bias->vaddr : NULL,
                (float *)output->vaddr, out_h, out_w,
                params->stride_h, params->stride_w,
                pad_top, pad_left,
                params->dilation_h, params->dilation_w,
                params->activation
            );
        }

        if (mars_debug_enabled) {
            float *out = (float *)output->vaddr;
            fprintf(stderr, "  [CONV%d OUT] first 20: ", nhwc_conv_count - 1);
            for (int i = 0; i < 20; i++) fprintf(stderr, "%.4f ", out[i]);
            fprintf(stderr, "\n");
        }
    } else if (is_float) {
        /* Float32 NCHW convolution - use dedicated stack scratch instead of aliasing ddr_base tail */
        float scratch[64];
        memset(scratch, 0, sizeof(scratch));
        conv2d_float32_mxu(
            (float *)input->vaddr, in_h, in_w, in_c,
            (float *)weight->vaddr, out_c, params->kernel_h, params->kernel_w,
            bias ? (float *)bias->vaddr : NULL,
            (float *)output->vaddr, out_h, out_w,
            params->stride_h, params->stride_w,
            pad_top, pad_left,
            scratch
        );
    } else if (is_nhwc) {
        /* INT8 NHWC MXU-accelerated convolution with spatial tiling
         * Use tiled version for larger outputs to improve weight reuse */
        static int int8_nhwc_conv_count = 0;

        /* Debug first 2 INT8 NHWC conv layers */
        if (int8_nhwc_conv_count < 2 && !mars_is_quiet()) {
            int8_t *dbg_in = (int8_t *)input->vaddr;
            int8_t *dbg_w = (int8_t *)weight->vaddr;
            int32_t *dbg_b = bias ? (int32_t *)bias->vaddr : NULL;

            fprintf(stderr, "  [INT8 CONV%d] Input first 16: ", int8_nhwc_conv_count);
            for (int i = 0; i < 16; i++) fprintf(stderr, "%d ", dbg_in[i]);
            fprintf(stderr, "\n");

            fprintf(stderr, "  [INT8 CONV%d] Weight first 16: ", int8_nhwc_conv_count);
            for (int i = 0; i < 16; i++) fprintf(stderr, "%d ", dbg_w[i]);
            fprintf(stderr, "\n");

            if (dbg_b) {
                fprintf(stderr, "  [INT8 CONV%d] Bias first 8: ", int8_nhwc_conv_count);
                for (int i = 0; i < (out_c < 8 ? out_c : 8); i++) fprintf(stderr, "%d ", dbg_b[i]);
                fprintf(stderr, "\n");
            }

            /* Manual dot product for output[0,0,0] = sum(input[0:kh,0:kw,:] * weight[0,:,:,:]) */
            int32_t manual_sum = 0;
            int weight_per_oc = params->kernel_h * params->kernel_w * in_c;
            for (int khi = 0; khi < params->kernel_h; khi++) {
                for (int kwi = 0; kwi < params->kernel_w; kwi++) {
                    int ih = khi - pad_top;
                    int iw = kwi - pad_left;
                    for (int c = 0; c < in_c; c++) {
                        int8_t in_val = 0;
                        if (ih >= 0 && ih < in_h && iw >= 0 && iw < in_w) {
                            in_val = dbg_in[(ih * in_w + iw) * in_c + c];
                        }
                        /* OHWI: weight[o, h, w, i] = w[0 * kh*kw*in_c + khi*kw*in_c + kwi*in_c + c] */
                        int w_idx = khi * params->kernel_w * in_c + kwi * in_c + c;
                        int8_t w_val = dbg_w[w_idx];
                        manual_sum += (int32_t)in_val * (int32_t)w_val;
                    }
                }
            }
            if (dbg_b) manual_sum += dbg_b[0];

            float combined_scale = (input->desc.scale * weight->desc.scale) / output->desc.scale;
            int32_t manual_result = (int32_t)(manual_sum * combined_scale + 0.5f);
            if (manual_result > 127) manual_result = 127;
            if (manual_result < -128) manual_result = -128;

            if (!mars_is_quiet()) {
                fprintf(stderr, "  [INT8 CONV%d] Manual dot@[0,0,0]: sum=%d scaled=%.2f result=%d\n",
                        int8_nhwc_conv_count, manual_sum, manual_sum * combined_scale, manual_result);
                fflush(stderr);
            }
        }
        int8_nhwc_conv_count++;

        if (out_w >= 8) {
            conv2d_int8_nhwc_mxu_tiled(
                (int8_t *)input->vaddr, in_h, in_w, in_c,
                (int8_t *)weight->vaddr, out_c, params->kernel_h, params->kernel_w,
                bias ? (int32_t *)bias->vaddr : NULL,
                (int8_t *)output->vaddr, out_h, out_w,
                params->stride_h, params->stride_w,
                pad_top, pad_left,
                input->desc.scale, weight->desc.scale, output->desc.scale,
                params->activation  /* Pass activation type: 0=none, 1=relu, 3=leaky */
            );
        } else {
            conv2d_int8_nhwc_mxu_act(
                (int8_t *)input->vaddr, in_h, in_w, in_c,
                (int8_t *)weight->vaddr, out_c, params->kernel_h, params->kernel_w,
                bias ? (int32_t *)bias->vaddr : NULL,
                (int8_t *)output->vaddr, out_h, out_w,
                params->stride_h, params->stride_w,
                pad_top, pad_left,
                input->desc.scale, weight->desc.scale, output->desc.scale,
                params->activation  /* Pass activation type: 0=none, 1=relu, 3=leaky */
            );
        }

        /* Debug output after first 2 INT8 NHWC conv layers */
        if (int8_nhwc_conv_count <= 2 && !mars_is_quiet()) {
            int8_t *dbg_out = (int8_t *)output->vaddr;
            fprintf(stderr, "  [INT8 CONV%d] Output first 32: ", int8_nhwc_conv_count - 1);
            for (int i = 0; i < 32; i++) fprintf(stderr, "%d ", dbg_out[i]);
            fprintf(stderr, "\n");
            fflush(stderr);
        }
    } else {
        /* INT8 NCHW MXU-accelerated convolution */
        conv2d_int8_mxu(
            (int8_t *)input->vaddr, in_h, in_w, in_c,
            (int8_t *)weight->vaddr, out_c, params->kernel_h, params->kernel_w,
            bias ? (int32_t *)bias->vaddr : NULL,
            (int8_t *)output->vaddr, out_h, out_w,
            params->stride_h, params->stride_w,
            pad_top, pad_left,
            input->desc.scale, weight->desc.scale, output->desc.scale
        );
    }

    /* Apply activation if specified */
    /* NOTE: Activation (ReLU, LeakyReLU) is now applied INSIDE the conv kernel
     * before quantization to INT8. This preserves magnitude information for
     * LeakyReLU (negative values are scaled by 0.1 before clipping to [-128,127]).
     * For NCHW path that doesn't support fused activation, apply it here: */
    if (!is_nhwc) {
        int total = out_h * out_w * out_c;
        if (is_float) {
            float *out = (float *)output->vaddr;
            if (params->activation == MARS_ACT_RELU) {
                for (int i = 0; i < total; i++) {
                    if (out[i] < 0.0f) out[i] = 0.0f;
                }
            } else if (params->activation == MARS_ACT_RELU6) {
                for (int i = 0; i < total; i++) {
                    if (out[i] < 0.0f) out[i] = 0.0f;
                    else if (out[i] > 6.0f) out[i] = 6.0f;
                }
            } else if (params->activation == MARS_ACT_LEAKY_RELU) {
                for (int i = 0; i < total; i++) {
                    if (out[i] < 0.0f) out[i] *= 0.1f;
                }
            }
        } else if (params->activation == MARS_ACT_RELU) {
            int8_t *out = (int8_t *)output->vaddr;
            for (int i = 0; i < total; i++) {
                if (out[i] < 0) out[i] = 0;
            }
        } else if (params->activation == MARS_ACT_LEAKY_RELU) {
            int8_t *out = (int8_t *)output->vaddr;
            for (int i = 0; i < total; i++) {
                if (out[i] < 0) {
                    /* Apply 0.1x scaling to negative values */
                    int32_t v = ((int32_t)out[i] * 26) >> 8;  /* 26/256 ≈ 0.1 */
                    out[i] = (int8_t)(v < -128 ? -128 : v);
                }
            }
        }
    }

    /* Debug: print detection head output AFTER conv completes */
    if (out_c == 255) {
        int8_t *dbg = (int8_t*)output->vaddr;
        printf("    [DET HEAD AFTER CONV] first 16: ");
        for (int i = 0; i < 16; i++) printf("%d ", dbg[i]);
        printf("\n");
    }

    return MARS_OK;
}

/* Helper to get tensor by ID */
static mars_runtime_tensor_t* get_tensor_by_id(mars_model_t *model, uint32_t id) {
    if (id == 0xFFFFFFFF) return NULL;
    for (uint32_t i = 0; i < model->header.num_tensors; i++) {
        if (model->tensors[i].desc.id == id) {
            return &model->tensors[i];
        }
    }
    return NULL;
}

/* Execute Sigmoid: out = 1 / (1 + exp(-x)) */
static mars_error_t execute_sigmoid(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;
    static int sigmoid_count = 0;
    sigmoid_count++;

    mars_runtime_tensor_t *input = get_tensor_by_id(model, desc->input_tensor_ids[0]);
    mars_runtime_tensor_t *output = get_tensor_by_id(model, desc->output_tensor_ids[0]);
    if (!input || !output || !input->vaddr || !output->vaddr) {
        return MARS_ERR_INVALID_TENSOR;
    }

    /* Calculate number of elements */
    size_t numel = 1;
    for (uint32_t i = 0; i < input->desc.ndims; i++) {
        numel *= input->desc.shape[i];
    }

    /* Check if float32 model */
    int is_float = (input->desc.dtype == MARS_DTYPE_FLOAT32);

    if (is_float) {
        /* Direct float32 path - no quantization overhead */
        float *in = (float *)input->vaddr;
        float *out = (float *)output->vaddr;
        for (size_t i = 0; i < numel; i++) {
            out[i] = 1.0f / (1.0f + expf(-in[i]));
        }
        return MARS_OK;
    }

    /* INT8 path with quantization */
    int8_t *in = (int8_t *)input->vaddr;
    int8_t *out = (int8_t *)output->vaddr;
    float in_scale = input->desc.scale;
    float out_scale = output->desc.scale > 0 ? output->desc.scale : 1.0f;

    for (size_t i = 0; i < numel; i++) {
        /* Dequantize */
        float x = in[i] * in_scale;
        /* Sigmoid */
        float y = 1.0f / (1.0f + expf(-x));
        /* Requantize */
        int32_t q = (int32_t)(y / out_scale + 0.5f);
        if (q > 127) q = 127;
        if (q < -128) q = -128;
        out[i] = (int8_t)q;
    }

    /* Debug output disabled for performance */
    (void)sigmoid_count;

    return MARS_OK;
}

/* Execute element-wise Mul: out = a * b */
static mars_error_t execute_mul(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;
    static int mul_count = 0;
    mul_count++;

    uint32_t in_a_id = desc->input_tensor_ids[0];
    uint32_t in_b_id = desc->input_tensor_ids[1];
    uint32_t out_id = desc->output_tensor_ids[0];

    mars_runtime_tensor_t *input_a = get_tensor_by_id(model, in_a_id);
    mars_runtime_tensor_t *input_b = get_tensor_by_id(model, in_b_id);
    mars_runtime_tensor_t *output = get_tensor_by_id(model, out_id);

    if (!input_a || !input_b || !output) {
        if (!mars_is_quiet()) fprintf(stderr, "Mars: Mul layer %u: tensor lookup failed (a=%p b=%p out=%p) ids=[%u,%u]->[%u]\n",
                desc->id, (void*)input_a, (void*)input_b, (void*)output, in_a_id, in_b_id, out_id);
        return MARS_ERR_INVALID_TENSOR;
    }
    if (!input_a->vaddr || !input_b->vaddr || !output->vaddr) {
        if (!mars_is_quiet()) fprintf(stderr, "Mars: Mul layer %u: vaddr NULL (a=%p b=%p out=%p) ids=[%u,%u]->[%u]\n",
                desc->id, input_a->vaddr, input_b->vaddr, output->vaddr, in_a_id, in_b_id, out_id);
        fprintf(stderr, "  Tensor %u: produced_at=%d last_used_at=%d buffer_idx=%d\n",
                in_a_id, input_a->produced_at, input_a->last_used_at, input_a->buffer_idx);
        fprintf(stderr, "  Tensor %u: produced_at=%d last_used_at=%d buffer_idx=%d\n",
                in_b_id, input_b->produced_at, input_b->last_used_at, input_b->buffer_idx);
        fprintf(stderr, "  Tensor %u: produced_at=%d last_used_at=%d buffer_idx=%d\n",
                out_id, output->produced_at, output->last_used_at, output->buffer_idx);
        return MARS_ERR_INVALID_TENSOR;
    }

    size_t numel = 1;
    for (uint32_t i = 0; i < input_a->desc.ndims; i++) {
        numel *= input_a->desc.shape[i];
    }

    /* Check if float32 model */
    int is_float = (input_a->desc.dtype == MARS_DTYPE_FLOAT32);

#if USE_MXU && defined(__mips__)
    if (is_float && mxu_is_initialized()) {
        /* Direct float32 MXU path - no quantization overhead */
        float *a = (float *)input_a->vaddr;
        float *b = (float *)input_b->vaddr;
        float *out = (float *)output->vaddr;
        mxu_mul_f32(out, a, b, numel);
        return MARS_OK;
    }
#endif

    if (is_float) {
        /* Float32 scalar fallback */
        float *a = (float *)input_a->vaddr;
        float *b = (float *)input_b->vaddr;
        float *out = (float *)output->vaddr;
        for (size_t i = 0; i < numel; i++) {
            out[i] = a[i] * b[i];
        }
        return MARS_OK;
    }

    /* INT8 path with quantization */
    int8_t *a = (int8_t *)input_a->vaddr;
    int8_t *b = (int8_t *)input_b->vaddr;
    int8_t *out = (int8_t *)output->vaddr;
    float scale_a = input_a->desc.scale;
    float scale_b = input_b->desc.scale;
    float scale_out = output->desc.scale > 0 ? output->desc.scale : 1.0f;
    float inv_scale_out = 1.0f / scale_out;

    for (size_t i = 0; i < numel; i++) {
        float va = a[i] * scale_a;
        float vb = b[i] * scale_b;
        float y = va * vb;
        int32_t q = (int32_t)roundf(y * inv_scale_out);
        if (q > 127) q = 127;
        if (q < -128) q = -128;
        out[i] = (int8_t)q;
    }

    /* Debug output disabled for performance */
    (void)mul_count;

    return MARS_OK;
}

/* Execute element-wise Add: out = a + b */
static mars_error_t execute_add(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;

    mars_runtime_tensor_t *input_a = get_tensor_by_id(model, desc->input_tensor_ids[0]);
    mars_runtime_tensor_t *input_b = get_tensor_by_id(model, desc->input_tensor_ids[1]);
    mars_runtime_tensor_t *output = get_tensor_by_id(model, desc->output_tensor_ids[0]);

    if (!input_a || !input_b || !output) {
        return MARS_ERR_INVALID_TENSOR;
    }
    if (!input_a->vaddr || !input_b->vaddr || !output->vaddr) {
        return MARS_ERR_INVALID_TENSOR;
    }

    size_t numel = 1;
    for (uint32_t i = 0; i < input_a->desc.ndims; i++) {
        numel *= input_a->desc.shape[i];
    }

    /* Check if float32 model */
    int is_float = (input_a->desc.dtype == MARS_DTYPE_FLOAT32);

#if USE_MXU && defined(__mips__)
    if (is_float && mxu_is_initialized()) {
        /* Direct float32 MXU path - no quantization overhead */
        float *a = (float *)input_a->vaddr;
        float *b = (float *)input_b->vaddr;
        float *out = (float *)output->vaddr;
        mxu_add_f32(out, a, b, numel);
        return MARS_OK;
    }
#endif

    if (is_float) {
        /* Float32 scalar fallback */
        float *a = (float *)input_a->vaddr;
        float *b = (float *)input_b->vaddr;
        float *out = (float *)output->vaddr;
        for (size_t i = 0; i < numel; i++) {
            out[i] = a[i] + b[i];
        }
        return MARS_OK;
    }

    /* INT8 path with quantization */
    int8_t *a = (int8_t *)input_a->vaddr;
    int8_t *b = (int8_t *)input_b->vaddr;
    int8_t *out = (int8_t *)output->vaddr;
    float scale_a = input_a->desc.scale;
    float scale_b = input_b->desc.scale;
    float scale_out = output->desc.scale > 0 ? output->desc.scale : 1.0f;
    float inv_scale_out = 1.0f / scale_out;

    for (size_t i = 0; i < numel; i++) {
        float va = a[i] * scale_a;
        float vb = b[i] * scale_b;
        float y = va + vb;
        int32_t q = (int32_t)roundf(y * inv_scale_out);
        if (q > 127) q = 127;
        if (q < -128) q = -128;
        out[i] = (int8_t)q;
    }

    return MARS_OK;
}

/* Execute MaxPool */
static mars_error_t execute_maxpool(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;
    const mars_pool_params_t *params = &desc->params.pool;

    mars_runtime_tensor_t *input = get_tensor_by_id(model, desc->input_tensor_ids[0]);
    mars_runtime_tensor_t *output = get_tensor_by_id(model, desc->output_tensor_ids[0]);

    if (!input || !output || !input->vaddr || !output->vaddr) {
        return MARS_ERR_INVALID_TENSOR;
    }

    /* NHWC format */
    int in_h = input->desc.shape[1];
    int in_w = input->desc.shape[2];
    int channels = input->desc.shape[3];
    int out_h = output->desc.shape[1];
    int out_w = output->desc.shape[2];

    int kh = params->kernel_h;
    int kw = params->kernel_w;
    int sh = params->stride_h;
    int sw = params->stride_w;

    if (input->desc.dtype == MARS_DTYPE_FLOAT32) {
        const float *in = (const float *)input->vaddr;
        float *out = (float *)output->vaddr;
        for (int c = 0; c < channels; c++) {
            for (int oh = 0; oh < out_h; oh++) {
                for (int ow = 0; ow < out_w; ow++) {
                    float max_val = -3.402823466e+38f;
                    for (int khi = 0; khi < kh; khi++) {
                        for (int kwi = 0; kwi < kw; kwi++) {
                            int ih = oh * sh + khi;
                            int iw = ow * sw + kwi;
                            if (ih < in_h && iw < in_w) {
                                int in_idx = ih * in_w * channels + iw * channels + c;
                                if (in[in_idx] > max_val) max_val = in[in_idx];
                            }
                        }
                    }
                    out[oh * out_w * channels + ow * channels + c] = max_val;
                }
            }
        }
        return MARS_OK;
    }

    int8_t *in = (int8_t *)input->vaddr;
    int8_t *out = (int8_t *)output->vaddr;

    for (int c = 0; c < channels; c++) {
        for (int oh = 0; oh < out_h; oh++) {
            for (int ow = 0; ow < out_w; ow++) {
                int8_t max_val = -128;

                for (int khi = 0; khi < kh; khi++) {
                    for (int kwi = 0; kwi < kw; kwi++) {
                        int ih = oh * sh + khi;
                        int iw = ow * sw + kwi;

                        if (ih < in_h && iw < in_w) {
                            int in_idx = ih * in_w * channels + iw * channels + c;
                            if (in[in_idx] > max_val) {
                                max_val = in[in_idx];
                            }
                        }
                    }
                }

                int out_idx = oh * out_w * channels + ow * channels + c;
                out[out_idx] = max_val;
            }
        }
    }

    return MARS_OK;
}

/* Execute Concat - generic implementation for any axis */
static mars_error_t execute_concat(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;
    const mars_concat_params_t *params = &desc->params.concat;

    mars_runtime_tensor_t *output = get_tensor_by_id(model, desc->output_tensor_ids[0]);
    if (!output || !output->vaddr) {
        return MARS_ERR_INVALID_TENSOR;
    }

    int is_float = (output->desc.dtype == MARS_DTYPE_FLOAT32);
    size_t elem_sz = is_float ? sizeof(float) : sizeof(int8_t);
    int8_t *out = (int8_t *)output->vaddr;
    uint32_t axis = params->axis;
    if (axis >= 4) {
        return MARS_ERR_INVALID_LAYER;
    }

    /* Debug: count concats to identify FPN layers */
    static int concat_count = 0;
    concat_count++;

    /* Debug: print key FPN Concat layers */
    /* In NHWC YOLOv5n:
     * Concat around layer 44-45: 80x80 first FPN (model.17)
     * Concat around layer 52-53: 40x40 second FPN (model.20)
     * Concat around layer 59-60: 20x20 third FPN (model.23)
     */
    int32_t out_h = output->desc.shape[1];
    int32_t out_w = output->desc.shape[2];
    int32_t out_c = output->desc.shape[3];

    /* Debug output disabled for performance */
    (void)out_h; (void)out_w; (void)out_c; (void)concat_count;

    /*
     * Generic concat: for each input, copy data at the right offset along the axis.
     * For axis=N, we need to interleave data from different inputs along that axis.
     *
     * Optimization: if axis is the last non-trivial dimension, we can do sequential copies.
     */

    /* Get output dimensions */
    int32_t out_shape[4];
    for (int i = 0; i < 4; i++) {
        out_shape[i] = output->desc.shape[i] > 0 ? output->desc.shape[i] : 1;
    }

    /* Calculate stride for the axis dimension */
    int64_t axis_stride = 1;
    for (uint32_t i = axis + 1; i < 4; i++) {
        axis_stride *= out_shape[i];
    }

    /* Calculate stride for dimensions before axis */
    int64_t outer_count = 1;
    for (uint32_t i = 0; i < axis; i++) {
        outer_count *= out_shape[i];
    }

    /* For each input, calculate where it goes in the output */
    int32_t axis_offset = 0;
    float out_scale = output->desc.scale > 0.0f ? output->desc.scale : 1.0f;

    for (uint32_t n = 0; n < desc->num_inputs; n++) {
        mars_runtime_tensor_t *input = get_tensor_by_id(model, desc->input_tensor_ids[n]);
        if (!input || !input->vaddr) continue;

        int8_t *in = (int8_t *)input->vaddr;
        float in_scale = input->desc.scale > 0.0f ? input->desc.scale : 1.0f;

        /* Check if we need to rescale (input and output scales differ significantly) */
        float scale_ratio = in_scale / out_scale;
        int needs_rescale = (fabsf(scale_ratio - 1.0f) > 0.01f);

        /* Get input shape */
        int32_t in_shape[4];
        for (int i = 0; i < 4; i++) {
            in_shape[i] = input->desc.shape[i] > 0 ? input->desc.shape[i] : 1;
        }

        int32_t in_axis_size = in_shape[axis];

        /* Calculate input element count */
        int64_t in_axis_stride = 1;
        for (uint32_t i = axis + 1; i < 4; i++) {
            in_axis_stride *= in_shape[i];
        }

        /* Copy data (with optional rescaling) */
        /* For each position in the outer dimensions */
        for (int64_t outer = 0; outer < outer_count; outer++) {
            /* For each position along the axis in this input */
            for (int32_t a = 0; a < in_axis_size; a++) {
                /* Calculate offsets for this slice */
                int64_t in_offset = outer * (in_axis_size * in_axis_stride) + a * in_axis_stride;
                int64_t out_offset = outer * (out_shape[axis] * axis_stride) + (axis_offset + a) * axis_stride;

                if (is_float) {
                    memcpy(out + (size_t)out_offset * elem_sz,
                           in + (size_t)in_offset * elem_sz,
                           (size_t)axis_stride * elem_sz);
                } else if (needs_rescale) {
                    /* Rescale each element from input scale to output scale */
                    for (int64_t j = 0; j < axis_stride; j++) {
                        float val = in[in_offset + j] * scale_ratio;
                        int32_t q = (int32_t)roundf(val);
                        if (q > 127) q = 127;
                        if (q < -128) q = -128;
                        out[out_offset + j] = (int8_t)q;
                    }
                } else {
                    /* Direct copy - scales match */
                    memcpy(out + out_offset, in + in_offset, (size_t)axis_stride);
                }
            }
        }

        axis_offset += in_axis_size;
    }

    /* Debug: print concat output for FPN layers */
    if (out_c >= 64 && out_c <= 256) {
        fprintf(stderr, "    Output first 16 NHWC: ");
        for (int i = 0; i < 16; i++) fprintf(stderr, "%d ", out[i]);
        fprintf(stderr, "\n");
    }

    return MARS_OK;
}

/* Execute Reshape: copy data to output with new shape interpretation */
static mars_error_t execute_reshape(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;

    mars_runtime_tensor_t *input = get_tensor_by_id(model, desc->input_tensor_ids[0]);
    mars_runtime_tensor_t *output = get_tensor_by_id(model, desc->output_tensor_ids[0]);

    if (!input || !output || !input->vaddr || !output->vaddr) {
        return MARS_ERR_INVALID_TENSOR;
    }

    /* Calculate output size - use this as the copy size since input may have
     * truncated shape (5D stored as 4D loses a dimension) */
    size_t copy_size = tensor_byte_size(&output->desc);
    if (copy_size == 0) return MARS_ERR_INVALID_TENSOR;
    memcpy(output->vaddr, input->vaddr, copy_size);

    return MARS_OK;
}

/* Execute Transpose: permute dimensions */
static mars_error_t execute_transpose(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;
    const mars_transpose_params_t *params = &desc->params.transpose;

    mars_runtime_tensor_t *input = get_tensor_by_id(model, desc->input_tensor_ids[0]);
    mars_runtime_tensor_t *output = get_tensor_by_id(model, desc->output_tensor_ids[0]);

    if (!input || !output || !input->vaddr || !output->vaddr) {
        return MARS_ERR_INVALID_TENSOR;
    }

    uint32_t ndims = params->ndims;
    if (ndims > 6) ndims = 6;

    /* Get input shape and compute strides */
    int32_t in_shape[6] = {1, 1, 1, 1, 1, 1};
    int32_t in_stride[6] = {1, 1, 1, 1, 1, 1};
    int32_t total = 1;

    /* Copy input shape - use raw shape data for high-dim tensors */
    for (uint32_t i = 0; i < ndims; i++) {
        /* For tensors with ndims > 4, the shape may be packed differently */
        /* Check if there's shape info in the raw params or use output shape */
        if (i < 4) {
            in_shape[i] = input->desc.shape[i];
        } else {
            /* For dims 4+, we need to get from reshape context */
            /* YOLOv5: [1, 3, 85, H, W] - dims 3,4 come from spatial dims */
            in_shape[i] = 1;  /* Will be overwritten from context */
        }
    }

    /* YOLOv5 specific: perm=[0,1,3,4,2] on [1, 3, 85, H, W]
     * Since we store tensors as 4D max in mars_tensor_t, we need special handling
     * For YOLOv5 head outputs: the Conv produces [H, W, 255] in NHWC
     * After reshape [1, 3, 85, H, W] -> transpose [0,1,3,4,2] -> [1, 3, H, W, 85]
     *
     * But due to reshape aliasing, the actual data layout is still [H, W, 255]
     * and we need to reorganize to [H, W, 3, 85] for proper anchor/class interleaving
     */

    /* Get tensor sizes */
    size_t in_size = 1;
    for (uint32_t i = 0; i < input->desc.ndims && i < 4; i++) {
        if (input->desc.shape[i] > 0)
            in_size *= input->desc.shape[i];
    }

    size_t elem_sz = (input->desc.dtype == MARS_DTYPE_FLOAT32) ? sizeof(float) : sizeof(int8_t);
    uint8_t *src = (uint8_t *)input->vaddr;
    uint8_t *dst = (uint8_t *)output->vaddr;

    if (ndims == 0) return MARS_ERR_INVALID_LAYER;
    for (uint32_t i = 0; i < ndims; i++) {
        if (params->perm[i] >= ndims) return MARS_ERR_INVALID_LAYER;
    }

    /* Check if this is just a no-op reshape situation */
    /* For YOLOv5 heads, the transpose just reinterprets the anchor/class ordering */
    size_t copy_bytes = in_size * elem_sz;
    if (copy_bytes > input->alloc_size || copy_bytes > output->alloc_size) {
        return MARS_ERR_INVALID_TENSOR;
    }
    if (ndims == 5 && params->perm[0] == 0 && params->perm[1] == 1 &&
        params->perm[2] == 3 && params->perm[3] == 4 && params->perm[4] == 2) {
        memcpy(dst, src, copy_bytes);
        return MARS_OK;
    }

    /* General transpose - compute strides and permute */
    for (int i = (int)ndims - 1; i >= 0; i--) {
        if (in_shape[i] <= 0) return MARS_ERR_INVALID_LAYER;
        in_stride[i] = total;
        total *= in_shape[i];
    }

    /* Compute output strides based on permutation */
    int32_t out_shape[6], out_stride[6];
    for (uint32_t i = 0; i < ndims; i++) {
        out_shape[i] = in_shape[params->perm[i]];
    }
    total = 1;
    for (int i = (int)ndims - 1; i >= 0; i--) {
        out_stride[i] = total;
        total *= out_shape[i];
    }
    if (total <= 0 || (size_t)total * elem_sz > input->alloc_size || (size_t)total * elem_sz > output->alloc_size) {
        return MARS_ERR_INVALID_TENSOR;
    }

    /* Simple element-wise transpose (slow but correct) */
    int32_t coords[6] = {0};
    for (int32_t idx = 0; idx < total; idx++) {
        int32_t tmp = idx;
        for (int d = 0; d < (int)ndims; d++) {
            coords[d] = tmp / out_stride[d];
            tmp = tmp % out_stride[d];
        }
        int32_t in_idx = 0;
        for (uint32_t d = 0; d < ndims; d++) {
            in_idx += coords[d] * in_stride[params->perm[d]];
        }
        memcpy(dst + (size_t)idx * elem_sz, src + (size_t)in_idx * elem_sz, elem_sz);
    }

    return MARS_OK;
}

/* Execute Upsample (nearest neighbor) */
static mars_error_t execute_upsample(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;
    const mars_upsample_params_t *params = &desc->params.upsample;

    mars_runtime_tensor_t *input = get_tensor_by_id(model, desc->input_tensor_ids[0]);
    mars_runtime_tensor_t *output = get_tensor_by_id(model, desc->output_tensor_ids[0]);

    if (!input || !output || !input->vaddr || !output->vaddr) {
        return MARS_ERR_INVALID_TENSOR;
    }

    int in_h = input->desc.shape[1];
    int in_w = input->desc.shape[2];
    int channels = input->desc.shape[3];
    int out_h = output->desc.shape[1];
    int out_w = output->desc.shape[2];

    if (in_h <= 0 || in_w <= 0 || channels <= 0 || out_h <= 0 || out_w <= 0) {
        return MARS_ERR_INVALID_TENSOR;
    }

    int scale_h = params->scale_h > 0 ? (int)params->scale_h : (out_h / in_h);
    int scale_w = params->scale_w > 0 ? (int)params->scale_w : (out_w / in_w);
    if (scale_h <= 0 || scale_w <= 0) {
        return MARS_ERR_INVALID_LAYER;
    }

    size_t elem_sz = (input->desc.dtype == MARS_DTYPE_FLOAT32) ? sizeof(float) : sizeof(int8_t);
    uint8_t *in = (uint8_t *)input->vaddr;
    uint8_t *out = (uint8_t *)output->vaddr;
    size_t px_bytes = (size_t)channels * elem_sz;

    /* Nearest neighbor upsampling */
    for (int oh = 0; oh < out_h; oh++) {
        int ih = oh / scale_h;
        if (ih >= in_h) ih = in_h - 1;

        for (int ow = 0; ow < out_w; ow++) {
            int iw = ow / scale_w;
            if (iw >= in_w) iw = in_w - 1;

            size_t in_off = (size_t)(ih * in_w + iw) * px_bytes;
            size_t out_off = (size_t)(oh * out_w + ow) * px_bytes;
            memcpy(out + out_off, in + in_off, px_bytes);
        }
    }

    return MARS_OK;
}

/* Execute ReLU/LeakyReLU: out = max(0, x) or out = x if x > 0, else alpha * x */
static mars_error_t execute_relu(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;

    mars_runtime_tensor_t *input = get_tensor_by_id(model, desc->input_tensor_ids[0]);
    mars_runtime_tensor_t *output = get_tensor_by_id(model, desc->output_tensor_ids[0]);

    if (!input || !output || !input->vaddr || !output->vaddr) {
        return MARS_ERR_INVALID_TENSOR;
    }

    size_t numel = 1;
    for (uint32_t i = 0; i < input->desc.ndims; i++) {
        numel *= input->desc.shape[i];
    }

    /* LeakyReLU honors desc->params.act.alpha (fallback 0.01f); ReLU6 clamps to [0, 6] */
    int is_leaky = (desc->type == MARS_LAYER_LEAKY_RELU);
    int is_relu6 = (desc->type == MARS_LAYER_RELU6);
    float alpha = 0.0f;
    if (is_leaky) {
        alpha = (desc->params.act.alpha > 0.0f) ? desc->params.act.alpha : 0.01f;
    }

    if (input->desc.dtype == MARS_DTYPE_FLOAT32) {
        const float *in = (const float *)input->vaddr;
        float *out = (float *)output->vaddr;
        if (!is_leaky && !is_relu6) {
            relu_float32_mxu_mt(in, out, numel);
        } else if (is_relu6) {
            for (size_t i = 0; i < numel; i++) {
                float v = in[i];
                out[i] = v < 0.0f ? 0.0f : (v > 6.0f ? 6.0f : v);
            }
        } else {
            for (size_t i = 0; i < numel; i++) {
                out[i] = in[i] > 0.0f ? in[i] : in[i] * alpha;
            }
        }
    } else {
        const int8_t *in = (const int8_t *)input->vaddr;
        int8_t *out = (int8_t *)output->vaddr;
        float sc = input->desc.scale > 0.0f ? input->desc.scale : 1.0f;
        int32_t q6 = is_relu6 ? (int32_t)roundf(6.0f / sc) : 127;
        if (q6 > 127) q6 = 127;
        for (size_t i = 0; i < numel; i++) {
            if (in[i] > 0) {
                out[i] = (is_relu6 && in[i] > q6) ? (int8_t)q6 : in[i];
            } else if (is_leaky) {
                int32_t v = (int32_t)(in[i] * alpha);
                out[i] = (int8_t)(v < -128 ? -128 : v);
            } else {
                out[i] = 0;
            }
        }
    }

    return MARS_OK;
}

/* Execute BatchNorm: y = x * scale + bias (fused BN parameters) */
static mars_error_t execute_batchnorm(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;

    mars_runtime_tensor_t *input = get_tensor_by_id(model, desc->input_tensor_ids[0]);
    mars_runtime_tensor_t *scale = get_tensor_by_id(model, desc->input_tensor_ids[1]);
    mars_runtime_tensor_t *bias = get_tensor_by_id(model, desc->input_tensor_ids[2]);
    mars_runtime_tensor_t *output = get_tensor_by_id(model, desc->output_tensor_ids[0]);

    if (!input || !output || !input->vaddr || !output->vaddr) {
        return MARS_ERR_INVALID_TENSOR;
    }

    /* Get dimensions - assuming NCHW format */
    int n = input->desc.shape[0] > 0 ? input->desc.shape[0] : 1;
    int c = input->desc.shape[1] > 0 ? input->desc.shape[1] : 1;
    int h = input->desc.shape[2] > 0 ? input->desc.shape[2] : 1;
    int w = input->desc.shape[3] > 0 ? input->desc.shape[3] : 1;

    /* Get fused scale and bias from weight tensors */
    const float *s = scale && scale->vaddr ? (const float *)scale->vaddr : NULL;
    const float *b = bias && bias->vaddr ? (const float *)bias->vaddr : NULL;

    /* Float32 path */
    if (input->desc.dtype == MARS_DTYPE_FLOAT32) {
        const float *in = (const float *)input->vaddr;
        float *out = (float *)output->vaddr;

        for (int ni = 0; ni < n; ni++) {
            for (int ci = 0; ci < c; ci++) {
                float sc = s ? s[ci] : 1.0f;
                float bi = b ? b[ci] : 0.0f;
                for (int hi = 0; hi < h; hi++) {
                    for (int wi = 0; wi < w; wi++) {
                        int idx = ((ni * c + ci) * h + hi) * w + wi;
                        out[idx] = in[idx] * sc + bi;
                    }
                }
            }
        }
    } else {
        /* INT8 path with quantization */
        const int8_t *in = (const int8_t *)input->vaddr;
        int8_t *out = (int8_t *)output->vaddr;
        float in_scale = input->desc.scale > 0 ? input->desc.scale : 1.0f;
        float out_scale = output->desc.scale > 0 ? output->desc.scale : 1.0f;

        for (int ni = 0; ni < n; ni++) {
            for (int ci = 0; ci < c; ci++) {
                float sc = s ? s[ci] : 1.0f;
                float bi = b ? b[ci] : 0.0f;
                for (int hi = 0; hi < h; hi++) {
                    for (int wi = 0; wi < w; wi++) {
                        int idx = ((ni * c + ci) * h + hi) * w + wi;
                        float x = in[idx] * in_scale;
                        float y = x * sc + bi;
                        int32_t q = (int32_t)(y / out_scale + 0.5f);
                        if (q > 127) q = 127;
                        if (q < -128) q = -128;
                        out[idx] = (int8_t)q;
                    }
                }
            }
        }
    }

    return MARS_OK;
}

/* Execute SiLU (Swish): out = x * sigmoid(x) */
/* SiLU LUT cache - regenerate when scales change */
static int8_t silu_lut[256];  /* Output for input values -128 to 127 */
static float silu_lut_in_scale = -1.0f;  /* Cached input scale */
static float silu_lut_out_scale = -1.0f;  /* Cached output scale */

/* Generate SiLU LUT for specific scales - only 256 expf() calls vs millions */
static void generate_silu_lut(float in_scale, float out_scale) {
    if (in_scale == silu_lut_in_scale && out_scale == silu_lut_out_scale) {
        return;  /* Already cached */
    }
    for (int i = 0; i < 256; i++) {
        int8_t in_val = (int8_t)(i - 128);
        float x = in_val * in_scale;
        float sigmoid_x = 1.0f / (1.0f + expf(-x));
        float y = x * sigmoid_x;
        float scaled = y / out_scale;
        int32_t q = (int32_t)(scaled + (scaled >= 0 ? 0.5f : -0.5f));
        if (q > 127) q = 127;
        if (q < -128) q = -128;
        silu_lut[(uint8_t)in_val] = (int8_t)q;
    }
    silu_lut_in_scale = in_scale;
    silu_lut_out_scale = out_scale;
}

/* Fast SiLU for INT8 using per-scale LUT */
static mars_error_t execute_silu(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;

    mars_runtime_tensor_t *input = get_tensor_by_id(model, desc->input_tensor_ids[0]);
    mars_runtime_tensor_t *output = get_tensor_by_id(model, desc->output_tensor_ids[0]);
    if (!input || !output || !input->vaddr || !output->vaddr) {
        return MARS_ERR_INVALID_TENSOR;
    }

    /* Calculate number of elements */
    size_t numel = 1;
    for (uint32_t i = 0; i < input->desc.ndims; i++) {
        numel *= input->desc.shape[i];
    }

    /* Check if float32 model */
    int is_float = (input->desc.dtype == MARS_DTYPE_FLOAT32);

    if (is_float) {
        float *in = (float *)input->vaddr;
        float *out = (float *)output->vaddr;
        for (size_t i = 0; i < numel; i++) {
            float x = in[i];
            float sigmoid_x = 1.0f / (1.0f + expf(-x));
            out[i] = x * sigmoid_x;
        }
        return MARS_OK;
    }

    /* INT8 path with LUT acceleration */
    int8_t *in = (int8_t *)input->vaddr;
    int8_t *out = (int8_t *)output->vaddr;
    float in_scale = input->desc.scale;
    float out_scale = output->desc.scale > 0 ? output->desc.scale : in_scale;

    /* Generate LUT for these scales (cached if same as last call) */
    generate_silu_lut(in_scale, out_scale);

    /* Apply LUT - simple array lookup, no expf() */
    for (size_t i = 0; i < numel; i++) {
        out[i] = silu_lut[(uint8_t)in[i]];
    }

    return MARS_OK;
}

/* Layer execution dispatcher with profiling */
static mars_error_t execute_layer(mars_model_t *model, mars_runtime_layer_t *layer) {
    const mars_layer_t *desc = &layer->desc;
    mars_error_t result;

#if MARS_PROFILE_LAYERS
    double t0 = get_time_ms();
#endif

    switch (desc->type) {
        case MARS_LAYER_CONV2D:
            result = execute_conv2d(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.conv_time_ms += get_time_ms() - t0;
            g_profile.conv_count++;
#endif
            return result;

        case MARS_LAYER_DEPTHWISE_CONV2D:
            if (!mars_is_quiet()) fprintf(stderr, "Mars: Unsupported layer type DEPTHWISE_CONV2D\n");
            return MARS_ERR_INVALID_LAYER;

        case MARS_LAYER_MAXPOOL:
            result = execute_maxpool(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.maxpool_time_ms += get_time_ms() - t0;
            g_profile.maxpool_count++;
#endif
            return result;

        case MARS_LAYER_AVGPOOL:
            if (!mars_is_quiet()) fprintf(stderr, "Mars: Unsupported layer type AVGPOOL\n");
            return MARS_ERR_INVALID_LAYER;

        case MARS_LAYER_RELU:
        case MARS_LAYER_RELU6:
        case MARS_LAYER_LEAKY_RELU:
            result = execute_relu(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.relu_time_ms += get_time_ms() - t0;
            g_profile.relu_count++;
#endif
            return result;

        case MARS_LAYER_SILU:
            result = execute_silu(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.silu_time_ms += get_time_ms() - t0;
            g_profile.silu_count++;
#endif
            return result;

        case MARS_LAYER_SIGMOID:
            result = execute_sigmoid(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.sigmoid_time_ms += get_time_ms() - t0;
            g_profile.sigmoid_count++;
#endif
            return result;

        case MARS_LAYER_CONCAT:
            result = execute_concat(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.concat_time_ms += get_time_ms() - t0;
            g_profile.concat_count++;
#endif
            return result;

        case MARS_LAYER_ADD:
            result = execute_add(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.add_time_ms += get_time_ms() - t0;
            g_profile.add_count++;
#endif
            return result;

        case MARS_LAYER_MUL:
            result = execute_mul(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.mul_time_ms += get_time_ms() - t0;
            g_profile.mul_count++;
#endif
            return result;

        case MARS_LAYER_UPSAMPLE:
            result = execute_upsample(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.upsample_time_ms += get_time_ms() - t0;
            g_profile.upsample_count++;
#endif
            return result;

        case MARS_LAYER_RESHAPE:
            result = execute_reshape(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.reshape_time_ms += get_time_ms() - t0;
            g_profile.reshape_count++;
#endif
            return result;

        case MARS_LAYER_TRANSPOSE:
            result = execute_transpose(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.transpose_time_ms += get_time_ms() - t0;
            g_profile.transpose_count++;
#endif
            return result;

        case MARS_LAYER_SOFTMAX:
            if (!mars_is_quiet()) fprintf(stderr, "Mars: Unsupported layer type SOFTMAX\n");
            return MARS_ERR_INVALID_LAYER;

        case MARS_LAYER_BATCHNORM:
            result = execute_batchnorm(model, layer);
#if MARS_PROFILE_LAYERS
            g_profile.other_time_ms += get_time_ms() - t0;
            g_profile.other_count++;
#endif
            return result;

        default:
            if (!mars_is_quiet()) fprintf(stderr, "Mars: Unknown layer type %d\n", desc->type);
            return MARS_ERR_INVALID_LAYER;
    }

    return MARS_OK;
}

