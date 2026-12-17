// libvpx decoders and their pictures in the layouts games read (hle_movie.c), shared with the Switch 2 decoder API (hle_codec_video.c)
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "vpx/vpx_image.h"
#include "vpx/vpx_decoder.h"

// I420 → NV12 into separate Y and UV planes with caller-specified strides; a smaller picture is padded with black (Y=16, UV=128), a larger one cropped
void md_i420_to_nv12(const uint8_t *sy, const uint8_t *su, const uint8_t *sv,
                     size_t sys, size_t sus, size_t svs, int sw, int sh,
                     uint8_t *dy, size_t dys, uint8_t *duv, size_t duvs, int dw, int dh);
// NV12 → NV12 into separate Y and UV planes with caller-specified strides; a smaller picture is padded with black (Y=16, UV=128), a larger one cropped
void md_nv12_to_nv12(const uint8_t *sy, const uint8_t *suv,
                     size_t sys, size_t suvs, int sw, int sh,
                     uint8_t *dy, size_t dys, uint8_t *duv, size_t duvs, int dw, int dh);
// I420 → RGBA with caller-specified stride by colour space (BT.601 / BT.709 / BT.2020) and range; a smaller picture is padded with black (0xff000000), a larger one cropped
void md_i420_to_rgba(const uint8_t *sy, const uint8_t *su, const uint8_t *sv,
                     size_t sys, size_t sus, size_t svs, int sw, int sh,
                     vpx_color_space_t cs, vpx_color_range_t range,
                     uint8_t *dst, size_t dstride, int dw, int dh);
// NV12 → RGBA with caller-specified stride by colour space (BT.601 / BT.709 / BT.2020) and range; a smaller picture is padded with black (0xff000000), a larger one cropped
void md_nv12_to_rgba(const uint8_t *sy, const uint8_t *suv,
                     size_t sys, size_t suvs, int sw, int sh,
                     vpx_color_space_t cs, vpx_color_range_t range,
                     uint8_t *dst, size_t dstride, int dw, int dh);

// I420 → NV12 at dst: the Y plane (stride w, h rows), then the interleaved UV plane (stride w, h / 2 rows); a smaller picture is padded with black, a larger one cropped
void md_nv12(const vpx_image_t *im, uint8_t *dst, int w, int h);
// I420 → RGBA (stride 4 w) by the colour space and range the picture declares; a smaller picture is padded with black, a larger one cropped
void md_rgba(const vpx_image_t *im, uint8_t *dst, int w, int h);
// A libvpx decoder as both movie paths make it: 4 threads on a machine with 8 cores or more (2 below), and VP9 decoding rows in parallel within a tile (VP9D_SET_ROW_MT).
// → vpx_codec_dec_init's result
vpx_codec_err_t md_vpx_open(vpx_codec_ctx_t *ctx, int vp9, unsigned w, unsigned h);
