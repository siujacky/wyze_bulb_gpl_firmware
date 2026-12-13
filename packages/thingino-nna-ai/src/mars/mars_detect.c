/**
 * Mars YOLOv5 Detection Test
 *
 * Loads a JPEG/PNG/PPM image, runs YOLOv5 inference, and outputs detections
 */

#define _POSIX_C_SOURCE 200809L
#define _BSD_SOURCE
#define _DEFAULT_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <stdint.h>
#include <math.h>
#include <unistd.h>
#include <signal.h>
#include <time.h>
#include <sys/stat.h>
#include "mars.h"
#include "mars_runtime.h"
#include "nna.h"
#include "nna_memory.h"
#include "device_internal.h"

/* Daemon mode globals */
static volatile int g_running = 1;
static int g_quiet = 0;
#define QPRINTF(...) do { if (!g_quiet) printf(__VA_ARGS__); } while (0)
static void signal_handler(int sig) { (void)sig; g_running = 0; }

/* stb_image for JPEG-only loading (compact flash footprint) */
#define STB_IMAGE_IMPLEMENTATION
#define STBI_ONLY_JPEG
#define STBI_NO_LINEAR
#define STBI_NO_HDR
#include "stb_image.h"

/* External cache flush for MIPS */
extern void nna_cache_flush(void *ptr, size_t size);

// YOLO parameters (defaults, can be overridden by CLI args)
static float g_conf_threshold = 0.25f;  // Detection confidence threshold (default 25%)
static float g_nms_threshold = 0.45f;   // NMS IoU threshold
#define CONF_THRESHOLD g_conf_threshold
#define NMS_THRESHOLD g_nms_threshold
#define DEFAULT_NUM_CLASSES 80
#define DEFAULT_INPUT_SIZE 640
#define NUM_ANCHORS 3

// Class names for TinyDet (3 classes) - must match training order!
// Training uses: CLASS_NAMES = ['person', 'cat', 'dog']
static const char* tinydet_classes[] = {"person", "cat", "dog"};

// Class names for Security model (4 classes)
// Training uses: CLASS_NAMES = ['person', 'vehicle', 'cat', 'dog']
static const char* security_classes[] = {"person", "vehicle", "cat", "dog"};

// Class names for COCO (80 classes)
static const char* coco_classes[] = {
    "person", "bicycle", "car", "motorcycle", "airplane", "bus", "train", "truck", "boat",
    "traffic light", "fire hydrant", "stop sign", "parking meter", "bench", "bird", "cat",
    "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe", "backpack",
    "umbrella", "handbag", "tie", "suitcase", "frisbee", "skis", "snowboard", "sports ball",
    "kite", "baseball bat", "baseball glove", "skateboard", "surfboard", "tennis racket",
    "bottle", "wine glass", "cup", "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog", "pizza", "donut", "cake", "chair",
    "couch", "potted plant", "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven", "toaster", "sink", "refrigerator",
    "book", "clock", "vase", "scissors", "teddy bear", "hair drier", "toothbrush"
};

// YOLOv5n anchors (per scale)
static const float anchors[3][3][2] = {
    // 80x80 (stride 8)
    {{10, 13}, {16, 30}, {33, 23}},
    // 40x40 (stride 16)
    {{30, 61}, {62, 45}, {59, 119}},
    // 20x20 (stride 32)
    {{116, 90}, {156, 198}, {373, 326}}
};

static const int strides[3] = {8, 16, 32};
static const int grid_sizes[3] = {80, 40, 20};

typedef struct {
    float x1, y1, x2, y2;  // Bounding box
    float confidence;
    int class_id;
} Detection;

// Sigmoid function
static inline float sigmoid(float x) {
    return 1.0f / (1.0f + expf(-x));
}

// Compute IoU (Intersection over Union) between two boxes
static float compute_iou(const Detection* a, const Detection* b) {
    float x1 = fmaxf(a->x1, b->x1);
    float y1 = fmaxf(a->y1, b->y1);
    float x2 = fminf(a->x2, b->x2);
    float y2 = fminf(a->y2, b->y2);

    float inter_w = fmaxf(0.0f, x2 - x1);
    float inter_h = fmaxf(0.0f, y2 - y1);
    float inter_area = inter_w * inter_h;

    float area_a = (a->x2 - a->x1) * (a->y2 - a->y1);
    float area_b = (b->x2 - b->x1) * (b->y2 - b->y1);
    float union_area = area_a + area_b - inter_area;

    if (union_area <= 0) return 0.0f;
    return inter_area / union_area;
}

// Max detections we support (matches main() detections[200])
#define MAX_DETECTIONS 200

// Non-Maximum Suppression - returns new count after suppression
static int apply_nms(Detection* detections, int count, float nms_threshold) {
    if (count <= 1) return count;
    if (count > MAX_DETECTIONS) count = MAX_DETECTIONS;

    // Sort by confidence (simple bubble sort for small arrays)
    for (int i = 0; i < count - 1; i++) {
        for (int j = i + 1; j < count; j++) {
            if (detections[j].confidence > detections[i].confidence) {
                Detection tmp = detections[i];
                detections[i] = detections[j];
                detections[j] = tmp;
            }
        }
    }

    // Mark suppressed detections
    static uint8_t suppressed[MAX_DETECTIONS];
    memset(suppressed, 0, count);

    // Use separate result array to avoid corruption during compaction
    static Detection result[MAX_DETECTIONS];
    int kept = 0;

    for (int i = 0; i < count; i++) {
        if (suppressed[i]) continue;

        // Keep this detection in result array
        result[kept] = detections[i];
        kept++;

        // Suppress overlapping detections of same class
        for (int j = i + 1; j < count; j++) {
            if (suppressed[j]) continue;
            if (detections[j].class_id != detections[i].class_id) continue;

            float iou = compute_iou(&detections[i], &detections[j]);
            if (iou > nms_threshold) {
                suppressed[j] = 1;
            }
        }
    }

    // Copy kept detections back to original array
    memcpy(detections, result, kept * sizeof(Detection));

    return kept;
}

// Load original image at full resolution (caller must free returned pointer)
static uint8_t* load_original_image(const char* path, int* out_w, int* out_h) {
    int channels;
    unsigned char* img = stbi_load(path, out_w, out_h, &channels, 3);
    return img;  // Returns NULL on failure, caller must free with stbi_image_free or free()
}

// Fast Q16 fixed-point bilinear resize matching PIL half-pixel center convention
static void resize_image(const uint8_t* src, int src_w, int src_h,
                         uint8_t* dst, int dst_w, int dst_h) {
    if (dst_w <= 0 || dst_h <= 0 || src_w <= 0 || src_h <= 0) return;
    int32_t *x0_lut = (int32_t *)malloc((size_t)dst_w * sizeof(int32_t));
    int32_t *x1_lut = (int32_t *)malloc((size_t)dst_w * sizeof(int32_t));
    int32_t *xf_lut = (int32_t *)malloc((size_t)dst_w * sizeof(int32_t));
    if (!x0_lut || !x1_lut || !xf_lut) {
        free(x0_lut); free(x1_lut); free(xf_lut);
        return;
    }

    float x_scale = (float)src_w / (float)dst_w;
    float y_scale = (float)src_h / (float)dst_h;
    int max_x = src_w - 1;
    int max_y = src_h - 1;

    for (int x = 0; x < dst_w; x++) {
        float sxf = (x + 0.5f) * x_scale - 0.5f;
        if (sxf < 0.0f) sxf = 0.0f;
        if (sxf > (float)max_x) sxf = (float)max_x;
        int x0 = (int)sxf;
        int x1 = (x0 < max_x) ? (x0 + 1) : max_x;
        x0_lut[x] = x0 * 3;
        x1_lut[x] = x1 * 3;
        xf_lut[x] = (int32_t)((sxf - (float)x0) * 256.0f + 0.5f);
    }

    int row_stride = src_w * 3;
    for (int y = 0; y < dst_h; y++) {
        float syf = (y + 0.5f) * y_scale - 0.5f;
        if (syf < 0.0f) syf = 0.0f;
        if (syf > (float)max_y) syf = (float)max_y;
        int y0 = (int)syf;
        int y1 = (y0 < max_y) ? (y0 + 1) : max_y;
        int32_t yf = (int32_t)((syf - (float)y0) * 256.0f + 0.5f);
        int32_t i_yf = 256 - yf;

        const uint8_t *row0 = src + y0 * row_stride;
        const uint8_t *row1 = src + y1 * row_stride;
        uint8_t *out_row = dst + y * dst_w * 3;

        for (int x = 0; x < dst_w; x++) {
            int o0 = x0_lut[x];
            int o1 = x1_lut[x];
            int32_t xf = xf_lut[x];
            int32_t i_xf = 256 - xf;
            const uint8_t *p00 = row0 + o0;
            const uint8_t *p01 = row0 + o1;
            const uint8_t *p10 = row1 + o0;
            const uint8_t *p11 = row1 + o1;
            uint8_t *dp = out_row + x * 3;

            for (int c = 0; c < 3; c++) {
                int32_t top = p00[c] * i_xf + p01[c] * xf;
                int32_t bot = p10[c] * i_xf + p11[c] * xf;
                dp[c] = (uint8_t)((top * i_yf + bot * yf + 32768) >> 16);
            }
        }
    }

    free(x0_lut);
    free(x1_lut);
    free(xf_lut);
}

// Load image using stb_image (supports JPEG, PNG, BMP) or PPM fallback
static int load_test_image(const char* path, uint8_t* rgb_data, int target_w, int target_h) {
    int w, h, channels;

    // Try stb_image first (handles JPEG, PNG, BMP)
    QPRINTF("  Attempting to load: %s\n", path);
    unsigned char* img = stbi_load(path, &w, &h, &channels, 3);  // Force RGB

    if (img) {
        QPRINTF("Loaded image: %dx%d (%d channels -> RGB)\n", w, h, channels);

        if (w == target_w && h == target_h) {
            // Direct copy
            memcpy(rgb_data, img, w * h * 3);
        } else {
            // Resize using nearest-neighbor
            QPRINTF("Resizing from %dx%d to %dx%d\n", w, h, target_w, target_h);
            resize_image(img, w, h, rgb_data, target_w, target_h);
        }

        stbi_image_free(img);
        return 0;
    }

    // stb_image failed - try PPM fallback
    FILE* f = fopen(path, "rb");
    if (!f) {
        QPRINTF("Cannot open image: %s\n", path);
        QPRINTF("stb_image error: %s\n", stbi_failure_reason());
        return -1;
    }

    // Check if it's a PPM file
    char header[3];
    if (fread(header, 1, 2, f) != 2) {
        fclose(f);
        return -1;
    }
    header[2] = '\0';

    if (strcmp(header, "P6") == 0) {
        // PPM format
        int ppm_w = 0, ppm_h = 0, maxval = 0;
        int c;

        // Skip whitespace after P6
        while ((c = fgetc(f)) != EOF && (c == ' ' || c == '\t' || c == '\n' || c == '\r'));

        // Skip comments
        while (c == '#') {
            while ((c = fgetc(f)) != EOF && c != '\n');
            c = fgetc(f);
        }

        // Read width
        ungetc(c, f);
        if (fscanf(f, "%d", &ppm_w) != 1) { fclose(f); return -1; }

        // Skip whitespace
        while ((c = fgetc(f)) != EOF && (c == ' ' || c == '\t' || c == '\n' || c == '\r'));

        // Skip comments
        while (c == '#') {
            while ((c = fgetc(f)) != EOF && c != '\n');
            c = fgetc(f);
        }

        // Read height
        ungetc(c, f);
        if (fscanf(f, "%d", &ppm_h) != 1) { fclose(f); return -1; }

        // Skip whitespace
        while ((c = fgetc(f)) != EOF && (c == ' ' || c == '\t' || c == '\n' || c == '\r'));

        // Skip comments
        while (c == '#') {
            while ((c = fgetc(f)) != EOF && c != '\n');
            c = fgetc(f);
        }

        // Read maxval
        ungetc(c, f);
        if (fscanf(f, "%d", &maxval) != 1) { fclose(f); return -1; }

        // Skip single whitespace character before binary data
        fgetc(f);

        if (ppm_w <= 0 || ppm_w > 1920 || ppm_h <= 0 || ppm_h > 4096 || maxval <= 0 || maxval > 255) {
            QPRINTF("Invalid PPM dimensions/maxval: %dx%d maxval=%d\n", ppm_w, ppm_h, maxval);
            fclose(f);
            return -1;
        }

        QPRINTF("Loading PPM image: %dx%d (maxval=%d)\n", ppm_w, ppm_h, maxval);

        if (ppm_w == target_w && ppm_h == target_h) {
            size_t need_bytes = (size_t)ppm_w * (size_t)ppm_h * 3U;
            size_t bytes_read = fread(rgb_data, 1, need_bytes, f);
            fclose(f);
            return (bytes_read == need_bytes) ? 0 : -1;
        }

        // Resize line-by-line
        QPRINTF("Resizing from %dx%d to %dx%d\n", ppm_w, ppm_h, target_w, target_h);
        long data_start = ftell(f);
        if (data_start < 0) {
            fclose(f);
            return -1;
        }
        uint8_t src_line[1920 * 3];

        int last_src_y = -1;
        for (int y = 0; y < target_h; y++) {
            int src_y = y * ppm_h / target_h;
            if (src_y != last_src_y) {
                fseek(f, data_start + (long)src_y * ppm_w * 3, SEEK_SET);
                if (fread(src_line, 1, ppm_w * 3, f) != (size_t)(ppm_w * 3)) {
                    fclose(f);
                    return -1;
                }
                last_src_y = src_y;
            }
            for (int x = 0; x < target_w; x++) {
                int src_x = x * ppm_w / target_w;
                int src_idx = src_x * 3;
                int dst_idx = (y * target_w + x) * 3;
                rgb_data[dst_idx + 0] = src_line[src_idx + 0];
                rgb_data[dst_idx + 1] = src_line[src_idx + 1];
                rgb_data[dst_idx + 2] = src_line[src_idx + 2];
            }
        }
        fclose(f);
        return 0;
    }

    fclose(f);
    QPRINTF("Unsupported image format: %s\n", path);
    return -1;
}

// Preprocess RGB image to INT8 NHWC format
// Uses symmetric quantization: int8 = float / scale (zero_point = 0)
static void preprocess_image_int8(const uint8_t* rgb, int8_t* output, int w, int h, float scale) {
    if (scale <= 0.0f) scale = 1.0f / 127.0f;
    size_t n = (size_t)w * (size_t)h * 3u;
    for (size_t i = 0; i < n; i++) {
        float val = rgb[i] / 255.0f;  // Normalize to [0, 1]
        int32_t quantized = (int32_t)(val / scale);
        // Clamp to int8 range
        if (quantized > 127) quantized = 127;
        if (quantized < -128) quantized = -128;
        output[i] = (int8_t)quantized;
    }
}

// ImageNet normalization constants (must match training)
static const float IMAGENET_MEAN[3] = {0.485f, 0.456f, 0.406f};  // RGB
static const float IMAGENET_STD[3] = {0.229f, 0.224f, 0.225f};   // RGB

// Preprocess RGB image to Float32 NHWC format
// Normalizes with ImageNet mean/std (same as training)
static void preprocess_image_float32_nhwc(const uint8_t* rgb, float* output, int w, int h) {
    for (int y = 0; y < h; y++) {
        for (int x = 0; x < w; x++) {
            int idx = (y * w + x) * 3;
            for (int c = 0; c < 3; c++) {
                float val = rgb[idx + c] / 255.0f;  // Normalize to [0, 1]
                output[idx + c] = (val - IMAGENET_MEAN[c]) / IMAGENET_STD[c];  // ImageNet normalize
            }
        }
    }
}

// Preprocess RGB image to Float32 NCHW format
// Normalizes with ImageNet mean/std, rearranges from HWC to CHW
static void preprocess_image_float32_nchw(const uint8_t* rgb, float* output, int w, int h) {
    int plane_size = w * h;
    for (int y = 0; y < h; y++) {
        for (int x = 0; x < w; x++) {
            int src_idx = (y * w + x) * 3;  // HWC index
            int dst_idx = y * w + x;        // Spatial index within plane
            for (int c = 0; c < 3; c++) {
                float val = rgb[src_idx + c] / 255.0f;  // Normalize to [0, 1]
                output[c * plane_size + dst_idx] = (val - IMAGENET_MEAN[c]) / IMAGENET_STD[c];  // ImageNet normalize
            }
        }
    }
}

// Preprocess RGB image to INT8 NCHW format
static void preprocess_image_int8_nchw(const uint8_t* rgb, int8_t* output, int w, int h, float scale) {
    if (scale <= 0.0f) scale = 1.0f / 127.0f;
    int plane_size = w * h;
    for (int y = 0; y < h; y++) {
        for (int x = 0; x < w; x++) {
            int src_idx = (y * w + x) * 3;  // HWC index
            int dst_idx = y * w + x;        // Spatial index within plane
            for (int c = 0; c < 3; c++) {
                float val = rgb[src_idx + c] / 255.0f;  // Normalize to [0, 1]
                int32_t quantized = (int32_t)(val / scale);
                if (quantized > 127) quantized = 127;
                if (quantized < -128) quantized = -128;
                output[c * plane_size + dst_idx] = (int8_t)quantized;
            }
        }
    }
}

// Decode a single YOLOv5 detection head
// Input: NHWC format [1, H, W, 255] where 255 = 3 anchors * 85 values
// 85 = 5 (x, y, w, h, obj_conf) + 80 (class scores)
static int decode_head(const int8_t* data, float scale, int scale_idx,
                       Detection* detections, int max_detections, int current_count) {
    int num_dets = current_count;
    int grid_h = grid_sizes[scale_idx];
    int grid_w = grid_sizes[scale_idx];
    int stride = strides[scale_idx];

    // Debug first position
    QPRINTF("\n[Scale %d] Grid=%dx%d, stride=%d, scale=%.6f\n",
           scale_idx, grid_h, grid_w, stride, scale);

    // Sample key positions - ONNX reference found high objectness at these positions:
    // Scale 2 (20x20): [10,13], [10,14], [10,15], [15,8] - class 0 (person)
    int check_positions[4][2];
    if (scale_idx == 0) {  // 80x80, stride 8
        check_positions[0][0] = 39; check_positions[0][1] = 64;  // ONNX max obj
        check_positions[1][0] = 40; check_positions[1][1] = 40;  // Center
        check_positions[2][0] = 40; check_positions[2][1] = 52;  // ~[10,13]*4
        check_positions[3][0] = 0; check_positions[3][1] = 0;    // Corner
    } else if (scale_idx == 1) {  // 40x40, stride 16
        check_positions[0][0] = 29; check_positions[0][1] = 16;  // ONNX max obj
        check_positions[1][0] = 20; check_positions[1][1] = 26;  // ~[10,13]*2
        check_positions[2][0] = 20; check_positions[2][1] = 28;  // ~[10,14]*2
        check_positions[3][0] = 0; check_positions[3][1] = 0;    // Corner
    } else {  // 20x20, stride 32
        check_positions[0][0] = 15; check_positions[0][1] = 8;   // ONNX max obj (0.420) raw=-3
        check_positions[1][0] = 14; check_positions[1][1] = 8;   // ONNX raw=-18
        check_positions[2][0] = 10; check_positions[2][1] = 14;  // ONNX high obj (0.368)
        check_positions[3][0] = 0; check_positions[3][1] = 0;    // Corner
    }

    QPRINTF("  Checking key positions (y,x) - compare with ONNX reference:\n");
    for (int p = 0; p < 4; p++) {
        int y = check_positions[p][0];
        int x = check_positions[p][1];
        int offset = (y * grid_w + x) * 255;  // NHWC offset
        // Print raw int8 values for all 3 anchors' objectness
        QPRINTF("    pos[%d,%d]: obj_raw=[%d,%d,%d] -> conf=[%.3f,%.3f,%.3f]\n",
               y, x, data[offset+4], data[offset+89], data[offset+174],
               sigmoid(data[offset+4] * scale),
               sigmoid(data[offset+89] * scale),
               sigmoid(data[offset+174] * scale));
        // For scale 2, also print first 16 bytes and class scores
        if (scale_idx == 2 && p < 3) {
            QPRINTF("      -> first 16: [%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d]\n",
                    data[offset+0], data[offset+1], data[offset+2], data[offset+3],
                    data[offset+4], data[offset+5], data[offset+6], data[offset+7],
                    data[offset+8], data[offset+9], data[offset+10], data[offset+11],
                    data[offset+12], data[offset+13], data[offset+14], data[offset+15]);
            int class0_raw = data[offset + 5];  // First class score for anchor 0
            float class0_conf = sigmoid(class0_raw * scale);
            float combined = sigmoid(data[offset+4] * scale) * class0_conf;
            QPRINTF("      -> class0_raw=%d, class0_conf=%.3f, combined=%.3f\n",
                    class0_raw, class0_conf, combined);
        }
    }

    // Find max objectness in this head for debugging
    float max_obj_conf = 0.0f;
    int max_obj_y = 0, max_obj_x = 0, max_obj_a = 0;
    int8_t max_obj_raw = 0;

    for (int y = 0; y < grid_h; y++) {
        for (int x = 0; x < grid_w; x++) {
            for (int a = 0; a < NUM_ANCHORS; a++) {
                // Offset in NHWC: (y * W + x) * 255 + a * 85
                int offset = (y * grid_w + x) * 255 + a * 85;
                const int8_t* box = data + offset;

                // Get raw values
                int8_t raw_bx = box[0];
                int8_t raw_by = box[1];
                int8_t raw_bw = box[2];
                int8_t raw_bh = box[3];
                int8_t raw_obj = box[4];

                // Dequantize box values
                float bx = raw_bx * scale;
                float by = raw_by * scale;
                float bw = raw_bw * scale;
                float bh = raw_bh * scale;
                float obj = raw_obj * scale;

                // Apply sigmoid to objectness
                float obj_conf = sigmoid(obj);

                // Track max objectness for debug
                if (obj_conf > max_obj_conf) {
                    max_obj_conf = obj_conf;
                    max_obj_y = y;
                    max_obj_x = x;
                    max_obj_a = a;
                    max_obj_raw = raw_obj;
                }

                if (obj_conf < CONF_THRESHOLD) continue;
                if (num_dets >= max_detections) continue;

                // Find best class from NHWC layout (80 classes for COCO/YOLOv5)
                int best_class = 0;
                float best_score = -1e9f;
                for (int c = 0; c < DEFAULT_NUM_CLASSES; c++) {
                    int8_t raw_score = box[5 + c];  // NHWC: classes at offset 5-84
                    float score = raw_score * scale;
                    if (score > best_score) {
                        best_score = score;
                        best_class = c;
                    }
                }

                // Filter: only person (0), cat (15), dog (16)
                if (best_class != 0 && best_class != 15 && best_class != 16) continue;

                float class_conf = sigmoid(best_score);
                float final_conf = obj_conf * class_conf;
                if (final_conf < CONF_THRESHOLD) continue;

                // Decode box coordinates
                // YOLOv5: xy = (sigmoid(xy) * 2 - 0.5 + grid) * stride
                //         wh = (sigmoid(wh) * 2)^2 * anchor
                float cx = (sigmoid(bx) * 2.0f - 0.5f + x) * stride;
                float cy = (sigmoid(by) * 2.0f - 0.5f + y) * stride;
                float w = powf(sigmoid(bw) * 2.0f, 2) * anchors[scale_idx][a][0];
                float h = powf(sigmoid(bh) * 2.0f, 2) * anchors[scale_idx][a][1];

                float img_w_f = (float)(grid_w * stride);
                float img_h_f = (float)(grid_h * stride);
                Detection* det = &detections[num_dets++];
                det->x1 = (cx - w / 2.0f) / (img_w_f > 0.0f ? img_w_f : 640.0f);
                det->y1 = (cy - h / 2.0f) / (img_h_f > 0.0f ? img_h_f : 640.0f);
                det->x2 = (cx + w / 2.0f) / (img_w_f > 0.0f ? img_w_f : 640.0f);
                det->y2 = (cy + h / 2.0f) / (img_h_f > 0.0f ? img_h_f : 640.0f);
                det->confidence = final_conf;
                det->class_id = best_class;
            }
        }
    }

    QPRINTF("  Max objectness: %.3f at pos[%d,%d,a%d] (raw=%d)\n",
           max_obj_conf, max_obj_y, max_obj_x, max_obj_a, max_obj_raw);

    return num_dets;
}

// Draw a horizontal line on RGB image
static void draw_hline(uint8_t* rgb, int w, int h, int x1, int x2, int y, uint8_t r, uint8_t g, uint8_t b) {
    if (y < 0 || y >= h) return;
    if (x1 < 0) x1 = 0;
    if (x2 >= w) x2 = w - 1;
    for (int x = x1; x <= x2; x++) {
        int idx = (y * w + x) * 3;
        rgb[idx] = r;
        rgb[idx + 1] = g;
        rgb[idx + 2] = b;
    }
}

// Draw a vertical line on RGB image
static void draw_vline(uint8_t* rgb, int w, int h, int x, int y1, int y2, uint8_t r, uint8_t g, uint8_t b) {
    if (x < 0 || x >= w) return;
    if (y1 < 0) y1 = 0;
    if (y2 >= h) y2 = h - 1;
    for (int y = y1; y <= y2; y++) {
        int idx = (y * w + x) * 3;
        rgb[idx] = r;
        rgb[idx + 1] = g;
        rgb[idx + 2] = b;
    }
}

// Draw a rectangle (bounding box) with thickness
static void draw_rect(uint8_t* rgb, int w, int h, int x1, int y1, int x2, int y2,
                      uint8_t r, uint8_t g, uint8_t b, int thickness) {
    for (int t = 0; t < thickness; t++) {
        draw_hline(rgb, w, h, x1, x2, y1 + t, r, g, b);  // Top
        draw_hline(rgb, w, h, x1, x2, y2 - t, r, g, b);  // Bottom
        draw_vline(rgb, w, h, x1 + t, y1, y2, r, g, b);  // Left
        draw_vline(rgb, w, h, x2 - t, y1, y2, r, g, b);  // Right
    }
}

// Color palette for different classes (RGB)
static const uint8_t class_colors[][3] = {
    {255, 0, 0},     // 0: person - red
    {0, 255, 0},     // 1: bicycle - green
    {0, 0, 255},     // 2: car - blue
    {255, 255, 0},   // 3: motorcycle - yellow
    {255, 0, 255},   // 4: airplane - magenta
    {0, 255, 255},   // 5: bus - cyan
    {255, 128, 0},   // 6: train - orange
    {128, 0, 255},   // 7: truck - purple
    {0, 255, 128},   // 8: boat - spring green
    {255, 128, 128}, // 9+: default - light red
};

// Draw detections on image
// Note: Detection coords are normalized [0,1], need to scale to image size
static void draw_detections(uint8_t* rgb, int w, int h, Detection* dets, int num_dets) {
    for (int i = 0; i < num_dets; i++) {
        Detection* d = &dets[i];
        // Scale normalized coords to pixel coords
        int x1 = (int)(d->x1 * w), y1 = (int)(d->y1 * h);
        int x2 = (int)(d->x2 * w), y2 = (int)(d->y2 * h);

        // Clamp to image bounds
        if (x1 < 0) x1 = 0; if (x1 >= w) x1 = w - 1;
        if (x2 < 0) x2 = 0; if (x2 >= w) x2 = w - 1;
        if (y1 < 0) y1 = 0; if (y1 >= h) y1 = h - 1;
        if (y2 < 0) y2 = 0; if (y2 >= h) y2 = h - 1;

        // Get color for this class
        int color_idx = d->class_id < 10 ? d->class_id : 9;
        uint8_t r = class_colors[color_idx][0];
        uint8_t g = class_colors[color_idx][1];
        uint8_t b = class_colors[color_idx][2];

        // Draw bounding box with thickness 3
        draw_rect(rgb, w, h, x1, y1, x2, y2, r, g, b, 3);
    }
}

// Get file extension (lowercase)
static const char* get_extension(const char* path) {
    const char* dot = strrchr(path, '.');
    if (!dot || dot == path) return "";
    return dot + 1;
}

// Save PPM image (lightweight, zero external encoder libs)
static int save_image(const char* path, const uint8_t* rgb, int w, int h) {
    FILE* f = fopen(path, "wb");
    if (!f) {
        if (!g_quiet) fprintf(stderr, "Error: Cannot open %s for writing\n", path);
        return -1;
    }
    fprintf(f, "P6\n%d %d\n255\n", w, h);
    fwrite(rgb, 1, (size_t)w * (size_t)h * 3, f);
    fclose(f);
    if (!g_quiet) QPRINTF("Saved PPM: %s\n", path);
    return 0;
}

// Decode TinyDet output (single head, anchor-free)
// Output format: [1, H, W, 5+num_classes] = [1, 12, 20, 8] for 320x192 input with 3 classes
// Channels: x_off, y_off, w, h, objectness, class0, class1, class2
// Box format: x_off/y_off are sigmoid offsets within cell, w/h are sigmoid-normalized to image
static int decode_tinydet_output(mars_model_t* model, Detection* detections, int max_detections, int input_w, int input_h) {
    int num_dets = 0;

    mars_runtime_tensor_t* output = mars_get_output(model, 0);
    if (!output || !output->vaddr) {
        QPRINTF("Error: Failed to get output tensor\n");
        return 0;
    }

    // Debug: print raw shape array
    QPRINTF("  Output shape raw: [%d, %d, %d, %d] ndims=%u format=%d\n",
           output->desc.shape[0], output->desc.shape[1],
           output->desc.shape[2], output->desc.shape[3],
           output->desc.ndims, output->desc.format);

    // Determine format from shape:
    // TinyDet output has channels = 5 + num_classes (8 for 3 classes, up to ~20 for more)
    // Grid size is typically 10, 20, 40, 80
    // NCHW: [1, C, H, W] - small C in position 1, larger H/W in positions 2,3
    // NHWC: [1, H, W, C] - small C in position 3, larger H/W in positions 1,2
    // Heuristic: channels dimension is the smallest non-batch dimension
    int s1 = output->desc.shape[1];
    int s2 = output->desc.shape[2];
    int s3 = output->desc.shape[3];
    int is_nchw = (s1 < s2 && s1 < s3);  // position 1 has smallest value = NCHW

    int grid_h, grid_w, channels;
    if (is_nchw) {
        // NCHW: [N, C, H, W]
        channels = s1;
        grid_h = s2;
        grid_w = s3;
        QPRINTF("  Detected NCHW format\n");
    } else {
        // NHWC: [N, H, W, C]
        grid_h = s1;
        grid_w = s2;
        channels = s3;
        QPRINTF("  Detected NHWC format\n");
    }

    int num_classes = channels - 5;  // channels = 5 + num_classes (box4 + obj1 + classes)
    if (grid_h <= 0 || grid_w <= 0 || channels < 6 || num_classes <= 0) {
        QPRINTF("Error: Invalid TinyDet output dimensions (%dx%d ch=%d)\n", grid_w, grid_h, channels);
        return 0;
    }
    float scale = output->desc.scale;
    int stride_h = input_h / grid_h;  // e.g., 192/12 = 16
    int stride_w = input_w / grid_w;  // e.g., 320/20 = 16
    int is_float32 = (output->desc.dtype == MARS_DTYPE_FLOAT32);

    QPRINTF("  TinyDet output: grid=%dx%d, channels=%d (%d classes), stride=%dx%d, scale=%.6f, dtype=%s\n",
           grid_w, grid_h, channels, num_classes, stride_w, stride_h, scale, is_float32 ? "float32" : "int8");

    const int8_t* data_i8 = (const int8_t*)output->vaddr;
    const float* data_f32 = (const float*)output->vaddr;
    int spatial_size = grid_h * grid_w;

    // Select class names based on number of classes
    const char** class_names;
    int max_class_names = 80;
    if (num_classes == 3) {
        class_names = tinydet_classes;
        max_class_names = 3;
    } else if (num_classes == 4) {
        class_names = security_classes;
        max_class_names = 4;
    } else {
        class_names = coco_classes;
        max_class_names = 80;
    }
    if (num_classes > max_class_names) num_classes = max_class_names;

    // Debug: print a few raw values at [0,0] for each channel
    QPRINTF("  Sample values at [0,0]: ");
    for (int c = 0; c < channels && c < 8; c++) {
        int idx = is_nchw ? (c * spatial_size) : c;  // NCHW vs NHWC indexing
        if (is_float32) {
            QPRINTF("%.3f ", data_f32[idx]);
        } else {
            QPRINTF("%d ", data_i8[idx]);
        }
    }
    QPRINTF("\n");

    // Helper macros for NCHW and NHWC access
    #define GET_VAL_NHWC(y, x, c) (is_float32 ? data_f32[((y) * grid_w + (x)) * channels + (c)] : \
                                                (data_i8[((y) * grid_w + (x)) * channels + (c)] * scale))
    #define GET_VAL_NCHW(c, y, x) (is_float32 ? data_f32[(c) * spatial_size + (y) * grid_w + (x)] : \
                                                (data_i8[(c) * spatial_size + (y) * grid_w + (x)] * scale))
    #define GET_VAL(ch, y, x) (is_nchw ? GET_VAL_NCHW(ch, y, x) : GET_VAL_NHWC(y, x, ch))

    // Debug: print channels at [3,3] only when in-bounds and non-quiet
    if (!g_quiet && grid_h > 3 && grid_w > 3) {
        QPRINTF("  Channels at [3,3]:\n");
        for (int c = 0; c < channels && c < 8; c++) {
            float val = GET_VAL(c, 3, 3);
            QPRINTF("    ch[%d]=%.2f ", c, val);
        }
        QPRINTF("\n");
    }

    for (int y = 0; y < grid_h; y++) {
        for (int x = 0; x < grid_w; x++) {
            // TinyDet format: [obj, x_off, y_off, w, h, cls0, cls1, cls2]
            // Channel 0 = objectness, Channels 1-4 = box, Channels 5-7 = classes
            float obj_val = GET_VAL(0, y, x);
            float obj_conf = sigmoid(obj_val);

            if (obj_conf < CONF_THRESHOLD) continue;

            // Find best class (channels 5+)
            int best_class = 0;
            float best_class_conf = 0.0f;
            for (int c = 0; c < num_classes; c++) {
                float cls_val = GET_VAL(5 + c, y, x);
                float cls_conf = sigmoid(cls_val);
                // Debug: print class loop for [3,3]
                if (y == 3 && x == 3) {
                    QPRINTF("  [3,3] c=%d ch=%d val=%.2f sig=%.3f best=%d\n", c, 5+c, cls_val, cls_conf, best_class);
                }
                if (cls_conf > best_class_conf) {
                    best_class_conf = cls_conf;
                    best_class = c;
                }
            }
            if (y == 3 && x == 3) {
                QPRINTF("  [3,3] FINAL: best_class=%d best_conf=%.3f\n", best_class, best_class_conf);
            }

            float final_conf = obj_conf * best_class_conf;
            if (final_conf < CONF_THRESHOLD) continue;

            // Decode bounding box (channels 1-4: x_off, y_off, w, h)
            // TinyDet training uses sigmoid on ALL box outputs:
            //   x_off = sigmoid(pred[1]) -> offset within cell (0-1)
            //   y_off = sigmoid(pred[2]) -> offset within cell (0-1)
            //   w = sigmoid(pred[3]) -> normalized width (0-1)
            //   h = sigmoid(pred[4]) -> normalized height (0-1)
            float x_off = sigmoid(GET_VAL(1, y, x));
            float y_off = sigmoid(GET_VAL(2, y, x));
            float w_norm = sigmoid(GET_VAL(3, y, x));
            float h_norm = sigmoid(GET_VAL(4, y, x));

            // Debug: print raw and sigmoid box values for first 5 detections
            if (num_dets < 5) {
                QPRINTF("  [%d,%d] RAW box: x=%.4f y=%.4f w=%.4f h=%.4f -> sigmoid: x=%.4f y=%.4f w=%.4f h=%.4f\n",
                       y, x, GET_VAL(1, y, x), GET_VAL(2, y, x), GET_VAL(3, y, x), GET_VAL(4, y, x),
                       x_off, y_off, w_norm, h_norm);
            }

            // Center position: (cell + offset) / grid_size = normalized position
            float cx = (x + x_off) / grid_w;  // normalized cx (0-1)
            float cy = (y + y_off) / grid_h;  // normalized cy (0-1)

            // Convert to x1, y1, x2, y2 (all normalized 0-1)
            float x1 = cx - w_norm / 2;
            float y1 = cy - h_norm / 2;
            float x2 = cx + w_norm / 2;
            float y2 = cy + h_norm / 2;

            // Clamp to [0, 1]
            if (x1 < 0) x1 = 0; if (x1 > 1) x1 = 1;
            if (y1 < 0) y1 = 0; if (y1 > 1) y1 = 1;
            if (x2 < 0) x2 = 0; if (x2 > 1) x2 = 1;
            if (y2 < 0) y2 = 0; if (y2 > 1) y2 = 1;

            if (num_dets < max_detections) {
                detections[num_dets].x1 = x1;
                detections[num_dets].y1 = y1;
                detections[num_dets].x2 = x2;
                detections[num_dets].y2 = y2;
                detections[num_dets].confidence = final_conf;
                detections[num_dets].class_id = best_class;
                num_dets++;

                QPRINTF("  Detection at [%d,%d]: %s %.1f%% box=[%.2f,%.2f,%.2f,%.2f]\n",
                       y, x, class_names[best_class], final_conf * 100, x1, y1, x2, y2);
            }
        }
    }

    #undef GET_VAL
    #undef GET_VAL_NHWC
    #undef GET_VAL_NCHW

    // Apply NMS
    if (num_dets > 0) {
        int before_nms = num_dets;
        num_dets = apply_nms(detections, num_dets, NMS_THRESHOLD);
        QPRINTF("  NMS: %d -> %d detections\n", before_nms, num_dets);
    }

    return num_dets;
}

// Decode all 3 YOLOv5 detection heads (for full YOLOv5 models)
static int decode_yolov5_heads(mars_model_t* model, Detection* detections, int max_detections) {
    int num_dets = 0;
    int num_outputs = mars_get_num_outputs(model);

    QPRINTF("\nDecoding %d detection heads...\n", num_outputs);

    for (int i = 0; i < num_outputs && i < 3; i++) {
        mars_runtime_tensor_t* output = mars_get_output(model, i);
        if (!output || !output->vaddr) {
            QPRINTF("Warning: Failed to get output %d\n", i);
            continue;
        }

        QPRINTF("  Head %d: shape=[%d,%d,%d,%d] scale=%.6f\n",
               i, output->desc.shape[0], output->desc.shape[1],
               output->desc.shape[2], output->desc.shape[3], output->desc.scale);

        size_t need_bytes = (size_t)grid_sizes[i] * (size_t)grid_sizes[i] * 255u;
        if (output->alloc_size < need_bytes) {
            QPRINTF("Warning: Head %d buffer too small (%zu < %zu)\n", i, output->alloc_size, need_bytes);
            continue;
        }
        num_dets = decode_head((const int8_t*)output->vaddr, output->desc.scale,
                               i, detections, max_detections, num_dets);
    }

    // Apply NMS to remove overlapping detections
    if (num_dets > 0) {
        int before_nms = num_dets;
        num_dets = apply_nms(detections, num_dets, NMS_THRESHOLD);
        QPRINTF("  NMS: %d -> %d detections (threshold=%.2f)\n", before_nms, num_dets, NMS_THRESHOLD);
    }

    return num_dets;
}

// Save detections to JSON file or stdout ("-")
static unsigned long g_det_seq = 0;
static void save_detections_json(const char* json_path, Detection* dets, int num_dets,
                                  float inference_ms, float preprocess_ms,
                                  const char** class_names, int max_classes) {
    int to_stdout = (json_path && strcmp(json_path, "-") == 0);
    char tmp_path[256];
    FILE* f = NULL;
    if (to_stdout) {
        f = stdout;
    } else {
        snprintf(tmp_path, sizeof(tmp_path), "%s.tmp", json_path);
        f = fopen(tmp_path, "w");
        if (!f) return;
    }

    struct timespec wall_ts;
    clock_gettime(CLOCK_REALTIME, &wall_ts);
    long ts = (long)wall_ts.tv_sec;
    long long ts_ms = (long long)wall_ts.tv_sec * 1000LL + (long long)(wall_ts.tv_nsec / 1000000L);
    g_det_seq++;
    fprintf(f, "{\"seq\":%lu,\"ts\":%ld,\"ts_ms\":%lld,\"inference_ms\":%.1f,\"preprocess_ms\":%.1f,\"count\":%d,\"detections\":[",
            g_det_seq, ts, ts_ms, inference_ms, preprocess_ms, num_dets);
    for (int i = 0; i < num_dets; i++) {
        int cid = dets[i].class_id;
        const char* cname = (cid >= 0 && cid < max_classes) ? class_names[cid] : "object";
        if (i > 0) fprintf(f, ",");
        fprintf(f, "{\"class\":\"%s\",\"conf\":%.3f,\"box\":[%.4f,%.4f,%.4f,%.4f]}",
                cname, dets[i].confidence,
                dets[i].x1, dets[i].y1, dets[i].x2, dets[i].y2);
    }
    fprintf(f, "]}\n");
    if (to_stdout) {
        fflush(f);
    } else {
        fclose(f);
        rename(tmp_path, json_path);
    }
}

// Get file modification time
static time_t get_mtime(const char* path) {
    struct stat st;
    return (stat(path, &st) == 0) ? st.st_mtime : 0;
}

int main(int argc, char* argv[]) {
    const char* model_path = "/etc/models/tinydet.mars";
    const char* image_path = "/tmp/ai_frame.jpg";
    const char* output_path = NULL;
    const char* json_path = NULL;
    int daemon_mode = 0;
    int info_mode = 0;
    int poll_ms = 500;

    // Parse arguments - collect positional args and flags
    int positional_count = 0;
    const char* positional[3] = {NULL, NULL, NULL};

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--info") == 0) {
            info_mode = 1;
            g_quiet = 1;
        } else if (strcmp(argv[i], "-q") == 0 || strcmp(argv[i], "--quiet") == 0) {
            g_quiet = 1;
        } else if (strcmp(argv[i], "-d") == 0 || strcmp(argv[i], "--daemon") == 0) {
            daemon_mode = 1;
            if (!json_path) json_path = "/run/wyze-ai/last.json";
        } else if ((strcmp(argv[i], "-j") == 0 || strcmp(argv[i], "--json") == 0) && i + 1 < argc) {
            json_path = argv[++i];
        } else if (strcmp(argv[i], "-p") == 0 && i + 1 < argc) {
            poll_ms = atoi(argv[++i]);
            if (poll_ms < 10) poll_ms = 10;
            if (poll_ms > 5000) poll_ms = 5000;
        } else if (strcmp(argv[i], "-t") == 0 && i + 1 < argc) {
            g_conf_threshold = atof(argv[++i]);
            if (g_conf_threshold > 1.0f) g_conf_threshold /= 100.0f;  // Allow percentage input
        } else if (strcmp(argv[i], "-n") == 0 && i + 1 < argc) {
            g_nms_threshold = atof(argv[++i]);
            if (g_nms_threshold > 1.0f) g_nms_threshold /= 100.0f;
        } else if (strcmp(argv[i], "--debug") == 0) {
            mars_set_debug(1);
        } else if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
            printf("Usage: %s [options] [model.mars] [image.jpg] [output.ppm]\n", argv[0]);
            printf("  --info         Probe T41 NNA hardware and print JSON\n");
            printf("  -q, --quiet    Suppress verbose progress output\n");
            printf("  -d, --daemon   Watch image file and write JSON detections\n");
            printf("  -j <path|->    JSON output path (or '-' for stdout)\n");
            printf("  -p <ms>        Daemon poll interval in ms (default: 500)\n");
            printf("  -t <thresh>    Confidence threshold (default: 0.25)\n");
            printf("  -n <thresh>    NMS IoU threshold (default: 0.45)\n");
            return 0;
        } else if (argv[i][0] != '-' && positional_count < 3) {
            positional[positional_count++] = argv[i];
        }
    }

    if (g_quiet) nna_set_quiet(1);

    if (info_mode) {
        if (nna_init() != NNA_SUCCESS) {
            printf("{\"nna_ready\":false,\"error\":\"nna_init failed\"}\n");
            return 1;
        }
        nna_hw_info_t hw;
        memset(&hw, 0, sizeof(hw));
        nna_get_hw_info(&hw);
        printf("{\"nna_ready\":true,\"version\":\"0x%02x\",\"oram_kb\":%u,\"oram_paddr\":\"0x%08x\",\"nmem_mb\":%u,\"nmem_paddr\":\"0x%08x\",\"runtime\":\"%s\"}\n",
               hw.version, hw.oram_size / 1024U, hw.oram_pbase,
               nna_device_get_nmem_size() / (1024U * 1024U),
               nna_device_get_nmem_pbase(), nna_get_version());
        nna_deinit();
        return 0;
    }

    // Assign positional args
    if (positional_count >= 1) model_path = positional[0];
    if (positional_count >= 2) image_path = positional[1];
    if (positional_count >= 3) output_path = positional[2];

    if (daemon_mode && positional_count < 2) {
        image_path = "/tmp/ai_frame.jpg";
    }

    if (daemon_mode) {
        signal(SIGINT, signal_handler);
        signal(SIGTERM, signal_handler);
        QPRINTF("Mars Detection Daemon starting...\n");
        QPRINTF("  Model: %s\n", model_path);
        QPRINTF("  Watch: %s\n", image_path);
        QPRINTF("  JSON:  %s\n", json_path);
        QPRINTF("  Poll:  %d ms\n", poll_ms);
    } else {
        QPRINTF("\n");
        QPRINTF("╔══════════════════════════════════════════════════════════╗\n");
        QPRINTF("║  Mars YOLOv5 Detection                                   ║\n");
        QPRINTF("╚══════════════════════════════════════════════════════════╝\n\n");
    }

    // Initialize NNA
    QPRINTF("Initializing NNA...\n");
    if (nna_init() != NNA_SUCCESS) {
        QPRINTF("Failed to initialize NNA\n");
        return 1;
    }

    // Load model
    QPRINTF("Loading model: %s\n", model_path);
    mars_model_t* model = NULL;
    mars_error_t err = mars_load_file(model_path, &model);
    if (err != MARS_OK) {
        QPRINTF("Failed to load model: %s\n", mars_get_error_string(err));
        nna_deinit();
        return 1;
    }

    // Get input tensor to determine actual input size
    mars_runtime_tensor_t* input = mars_get_input(model, 0);
    if (!input || !input->vaddr) {
        QPRINTF("Failed to get input tensor\n");
        mars_free(model);
        nna_deinit();
        return 1;
    }

    // Validate input dimensions before allocating or writing NNA nmem (guards untrusted .mars uploads)
    if (input->desc.ndims < 4) {
        QPRINTF("Invalid model input ndims=%u (expected >=4)\n", input->desc.ndims);
        mars_free(model);
        nna_deinit();
        return 1;
    }
    int s1 = input->desc.shape[1];
    int s2 = input->desc.shape[2];
    int s3 = input->desc.shape[3];
    int input_is_nchw = (s1 < s2 && s1 < s3);  // smallest dim in position 1 = NCHW

    int input_h, input_w, input_c;
    if (input_is_nchw) {
        input_c = s1;
        input_h = s2;
        input_w = s3;
        QPRINTF("Model input (NCHW): %dx%dx%d (HxWxC)\n", input_h, input_w, input_c);
    } else {
        input_h = s1;
        input_w = s2;
        input_c = s3;
        QPRINTF("Model input (NHWC): %dx%dx%d (HxWxC)\n", input_h, input_w, input_c);
    }

    size_t in_elem_sz = (input->desc.dtype == MARS_DTYPE_FLOAT32) ? sizeof(float) : sizeof(int8_t);
    if (input_c != 3 || input_h < 16 || input_h > 2048 || input_w < 16 || input_w > 2048 ||
        (size_t)input_h * (size_t)input_w * 3u * in_elem_sz > input->alloc_size) {
        QPRINTF("Invalid model input shape %dx%dx%d (alloc=%zu)\n", input_h, input_w, input_c, input->alloc_size);
        mars_free(model);
        nna_deinit();
        return 1;
    }

    // Allocate image buffer from regular heap (doesn't need NNA memory)
    uint8_t* rgb_image = (uint8_t*)malloc((size_t)input_h * (size_t)input_w * 3u);
    if (!rgb_image) {
        QPRINTF("Failed to allocate image buffer\n");
        mars_free(model);
        nna_deinit();
        return 1;
    }

    // Pre-compute model type info - detect output format too
    int num_outputs = mars_get_num_outputs(model);
    mars_runtime_tensor_t* out0 = mars_get_output(model, 0);
    int os1 = out0 ? out0->desc.shape[1] : 0;
    int os2 = out0 ? out0->desc.shape[2] : 0;
    int os3 = out0 ? out0->desc.shape[3] : 0;
    int out_is_nchw = (os1 < os2 && os1 < os3);
    int out_channels = out_is_nchw ? os1 : os3;
    int is_tinydet = (num_outputs == 1 && out_channels < 255);
    int num_classes = out_channels - 5;  // output_channels = 5 + num_classes
    const char** class_names_ptr;
    int max_class_names = 80;
    if (is_tinydet && num_classes == 3) {
        class_names_ptr = tinydet_classes;
        max_class_names = 3;
    } else if (is_tinydet && num_classes == 4) {
        class_names_ptr = security_classes;
        max_class_names = 4;
    } else {
        class_names_ptr = coco_classes;
        max_class_names = 80;
    }

    /* Use static to avoid stack overflow on embedded systems */
    static Detection detections[200];
    time_t last_mtime = 0;
    long last_mtime_nsec = -1;
    ino_t last_ino = 0;
    off_t last_size = -1;

    // Main loop (runs once in normal mode, continuously in daemon mode)
    do {
        // In daemon mode, wait for sub-second mtime, inode, or size change
        // (tmpfs can reuse freed inodes within the same 1-second mtime tick)
        if (daemon_mode) {
            struct stat st;
            if (stat(image_path, &st) != 0 ||
                (st.st_mtim.tv_sec == last_mtime &&
                 st.st_mtim.tv_nsec == last_mtime_nsec &&
                 st.st_ino == last_ino &&
                 st.st_size == last_size)) {
                usleep(poll_ms * 1000);
                continue;
            }
            last_mtime = st.st_mtim.tv_sec;
            last_mtime_nsec = st.st_mtim.tv_nsec;
            last_ino = st.st_ino;
            last_size = st.st_size;
        }

        // Load original image for output drawing
        int orig_w = 0, orig_h = 0;
        uint8_t* orig_image = NULL;
        if (output_path && !daemon_mode) {
            orig_image = load_original_image(image_path, &orig_w, &orig_h);
        }

        // Load image (resized for inference) & measure preprocess latency
        struct timespec tp0, tp1;
        clock_gettime(CLOCK_MONOTONIC, &tp0);
        if (!daemon_mode) QPRINTF("Loading image: %s\n", image_path);
        if (load_test_image(image_path, rgb_image, input_w, input_h) != 0) {
            fprintf(stderr, "ERROR: Failed to load image: %s\n", image_path);
            if (daemon_mode) { usleep(poll_ms * 1000); continue; }
            if (orig_image) { free(orig_image); orig_image = NULL; }
            free(rgb_image);
            mars_free(model);
            nna_deinit();
            return 1;
        }

        if (!daemon_mode) QPRINTF("Preprocessing image...\n");
        // Check input tensor dtype and format consistently with input_is_nchw
        int is_float32_input = (input->desc.dtype == MARS_DTYPE_FLOAT32);
        int is_nhwc = (input->desc.format == MARS_FORMAT_NHWC) || !input_is_nchw;

        if (is_float32_input && is_nhwc) {
            preprocess_image_float32_nhwc(rgb_image, (float*)input->vaddr, input_w, input_h);
            nna_cache_flush(input->vaddr, input_h * input_w * input_c * sizeof(float));
        } else if (is_float32_input) {
            // NCHW format
            preprocess_image_float32_nchw(rgb_image, (float*)input->vaddr, input_w, input_h);
            nna_cache_flush(input->vaddr, input_h * input_w * input_c * sizeof(float));
        } else if (is_nhwc) {
            preprocess_image_int8(rgb_image, (int8_t*)input->vaddr, input_w, input_h, input->desc.scale);
            nna_cache_flush(input->vaddr, input_h * input_w * input_c);
        } else {
            // INT8 NCHW format
            preprocess_image_int8_nchw(rgb_image, (int8_t*)input->vaddr, input_w, input_h, input->desc.scale);
            nna_cache_flush(input->vaddr, input_h * input_w * input_c);
        }
        clock_gettime(CLOCK_MONOTONIC, &tp1);
        float preprocess_ms = (tp1.tv_sec - tp0.tv_sec) * 1000.0f + (tp1.tv_nsec - tp0.tv_nsec) / 1e6f;

        // Run inference with timing
        struct timespec t0, t1;
        clock_gettime(CLOCK_MONOTONIC, &t0);

        if (!daemon_mode) QPRINTF("Running inference...\n");
        int ret = mars_run(model);
        if (ret != MARS_OK) {
            if (!daemon_mode) QPRINTF("Inference failed: %d\n", ret);
            if (daemon_mode) { usleep(poll_ms * 1000); continue; }
            else break;
        }

        clock_gettime(CLOCK_MONOTONIC, &t1);
        float inference_ms = (t1.tv_sec - t0.tv_sec) * 1000.0f + (t1.tv_nsec - t0.tv_nsec) / 1e6f;

        memset(detections, 0, sizeof(detections));
        int num_dets = 0;

        if (is_tinydet) {
            if (!daemon_mode) QPRINTF("Detected TinyDet model (output channels=%d)\n", out_channels);
            num_dets = decode_tinydet_output(model, detections, 200, input_w, input_h);
        } else {
            if (!daemon_mode) QPRINTF("Detected YOLOv5 model (%d outputs)\n", num_outputs);
            num_dets = decode_yolov5_heads(model, detections, 200);
        }

        // Save JSON if requested (daemon or single-shot --json)
        if (json_path) {
            save_detections_json(json_path, detections, num_dets, inference_ms, preprocess_ms, class_names_ptr, max_class_names);
        }
        if (daemon_mode) {
            if (!g_quiet) fprintf(stderr, "[%ld] %d detections (%.0fms)\n", (long)last_mtime, num_dets, inference_ms);
        } else if (!g_quiet) {
            // Normal mode: pretty print
            QPRINTF("\nDetections: %d (%.1f ms)\n", num_dets, inference_ms);

            for (int i = 0; i < num_dets && i < 20; i++) {
                Detection* d = &detections[i];
                const char* cname = (d->class_id >= 0 && d->class_id < max_class_names) ? class_names_ptr[d->class_id] : "object";
                QPRINTF("  [%2d] %s (%.1f%%): [%.2f, %.2f, %.2f, %.2f]\n",
                       i, cname, d->confidence * 100,
                       d->x1, d->y1, d->x2, d->y2);
            }

            if (num_dets == 0) {
                QPRINTF("  No detections above threshold (%.0f%%)\n", CONF_THRESHOLD * 100);
            }
        }
        // Draw bounding boxes and save output image if requested (works in both normal and -q modes)
        if (!daemon_mode && output_path) {
            if (num_dets > 0) {
                if (orig_image && orig_w > 0 && orig_h > 0) {
                    draw_detections(orig_image, orig_w, orig_h, detections, num_dets);
                    save_image(output_path, orig_image, orig_w, orig_h);
                } else {
                    draw_detections(rgb_image, input_w, input_h, detections, num_dets);
                    save_image(output_path, rgb_image, input_w, input_h);
                }
            } else {
                if (orig_image && orig_w > 0 && orig_h > 0) {
                    save_image(output_path, orig_image, orig_w, orig_h);
                } else {
                    save_image(output_path, rgb_image, input_w, input_h);
                }
            }
        }

        // Free original image if allocated
        if (orig_image) { free(orig_image); orig_image = NULL; }

    } while (daemon_mode && g_running);

    // Cleanup
    if (!daemon_mode) QPRINTF("\nCleaning up...\n");
    else fprintf(stderr, "Shutting down...\n");
    free(rgb_image);
    mars_free(model);
    nna_deinit();
    if (!daemon_mode) QPRINTF("Done!\n");

    return 0;
}

