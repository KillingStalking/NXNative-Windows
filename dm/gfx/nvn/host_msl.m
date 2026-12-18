#import "host_msl.h"
#include "host_msl_gen.h"
#include <os/lock.h>
#include <string.h>
#include <time.h>

#define HLOG(...) do { fprintf(stderr, "[dm] [msl] " __VA_ARGS__); fputc('\n', stderr); } while (0)

id<MTLLibrary> host_msl_lib(id<MTLDevice> dev, id<MTL4Compiler> comp, const char *name, NSError **e) {
    static os_unfair_lock lk = OS_UNFAIR_LOCK_INIT; static NSMutableDictionary<NSString *, id<MTLLibrary>> *libs; static int said;
    if (!dev || !name) return nil;
    NSString *key = [NSString stringWithFormat:@"%p/%s", (__bridge void *)dev, name];
    os_unfair_lock_lock(&lk);
    if (!libs) libs = [NSMutableDictionary dictionary];
    id<MTLLibrary> lib = libs[key];
    if (!said++) HLOG("host shader libraries: %lu, compiled for %s by %s", sizeof k_host_msl / sizeof *k_host_msl, HOST_MSL_SDK, HOST_MSL_COMPILER);
    os_unfair_lock_unlock(&lk);
    if (lib) return lib;
    int i = 0, n = (int)(sizeof k_host_msl / sizeof *k_host_msl);
    while (i < n && strcmp(k_host_msl[i].name, name)) i++;
    if (i == n) { HLOG("[RED] no host shader library %s (dm/gfx/msl/%s.metal)", name, name); return nil; }
    NSError *le = nil;
    if (k_host_msl[i].lib_len) {
        dispatch_data_t d = dispatch_data_create(k_host_msl[i].lib, k_host_msl[i].lib_len, NULL, ^{});   // static bytes: nothing to free
        lib = [dev newLibraryWithData:d error:&le];
    }
    if (!lib) {   // the build had no Metal compiler, or this system does not take the library: compile its source (through the MTLDevice, also from MTL4Compiler)
        uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
        NSString *src = @(k_host_msl[i].src);
        if (comp) { MTL4LibraryDescriptor *ld = [MTL4LibraryDescriptor new]; ld.source = src; lib = [comp newLibraryWithDescriptor:ld error:e]; }
        else lib = [dev newLibraryWithSource:src options:nil error:e];
        HLOG("[RED] host shader library %s %s: compiled from its source in %.1f ms%s", name,
             k_host_msl[i].lib_len ? [NSString stringWithFormat:@"did not load (%@)", le.localizedDescription].UTF8String : "was not compiled when the host was built (no Metal toolchain)",
             (clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1e6, lib ? "" : " and failed");
        if (!lib) return nil;
    }
    lib.label = @(name);
    os_unfair_lock_lock(&lk);
    id<MTLLibrary> had = libs[key]; if (had) lib = had; else libs[key] = lib;   // another thread made it meanwhile: one library per name
    os_unfair_lock_unlock(&lk);
    return lib;
}

#import "bc_upload.h"
#import <objc/runtime.h>

// Tiny temporary mip levels are populated synchronously under the NVN pool
// lock, where a command buffer cannot be opened. Share the GPU codec with them.
#define DM_BC_HOST
#include "../msl/bc_astc.metal"
void dm_bc_small(BCUpload p, const uint8_t *src, uint8_t *dst) {
    for (uint32_t y = 0; y < (p.height+3)/4; ++y)
        for (uint32_t x = 0; x < (p.width+3)/4; ++x)
            bc_astc(src, dst, p, (uint3){x,y,0});
}

// The codec's input tags are Metal's BC format numbers.
_Static_assert(MTLPixelFormatBC1_RGBA == 130 && MTLPixelFormatBC2_RGBA == 132 && MTLPixelFormatBC3_RGBA == 134 &&
               MTLPixelFormatBC4_RUnorm == 140 && MTLPixelFormatBC5_RGUnorm == 142 &&
               MTLPixelFormatBC6H_RGBFloat == 150 && MTLPixelFormatBC6H_RGBUfloat == 151 &&
               MTLPixelFormatBC7_RGBAUnorm == 152, "BC format tags in bc_astc.metal");
id<MTLComputePipelineState> dm_bc_pipeline;

bool dm_bc_init(id<MTLDevice> dev) {
    const char *force = getenv("DM_FORCE_BC_ASTC");
    if (dev.supportsBCTextureCompression && !(force && atoi(force))) return true;
    if (![dev supportsFamily:MTLGPUFamilyApple7]) return false;
    NSError *error = nil;
    id<MTLLibrary> lib = host_msl_lib(dev, nil, "bc_astc", &error);
    id<MTLFunction> fn = [lib newFunctionWithName:@"bc_astc"];
    if (fn) dm_bc_pipeline = [dev newComputePipelineStateWithFunction:fn error:&error];
    if (!dm_bc_pipeline) {
        fprintf(stderr, "[RED] BC texture conversion unavailable on %s: %s\n", dev.name.UTF8String, error.localizedDescription.UTF8String);
        return false;
    }
    HLOG("BC texture conversion active on %s (ASTC 4x4 color, R/RG data, RGBA16F HDR)", dev.name.UTF8String);
    return true;
}

MTLPixelFormat dm_bc_storage(MTLPixelFormat f) {
    if (!dm_bc_pipeline) return f;
    switch (f) {
        case MTLPixelFormatBC1_RGBA: case MTLPixelFormatBC2_RGBA:
        case MTLPixelFormatBC3_RGBA: case MTLPixelFormatBC7_RGBAUnorm: return MTLPixelFormatASTC_4x4_LDR;
        case MTLPixelFormatBC1_RGBA_sRGB: case MTLPixelFormatBC2_RGBA_sRGB:
        case MTLPixelFormatBC3_RGBA_sRGB: case MTLPixelFormatBC7_RGBAUnorm_sRGB: return MTLPixelFormatASTC_4x4_sRGB;
        case MTLPixelFormatBC4_RUnorm: return MTLPixelFormatR8Unorm;
        case MTLPixelFormatBC4_RSnorm: return MTLPixelFormatR8Snorm;
        case MTLPixelFormatBC5_RGUnorm: return MTLPixelFormatRG8Unorm;
        case MTLPixelFormatBC5_RGSnorm: return MTLPixelFormatRG8Snorm;
        case MTLPixelFormatBC6H_RGBFloat: case MTLPixelFormatBC6H_RGBUfloat: return MTLPixelFormatRGBA16Float;
        default: return f;
    }
}

BCUpload dm_bc_layout(MTLPixelFormat f, MTLSize z, NSUInteger row, NSUInteger img) {
    NSUInteger bytes = f == MTLPixelFormatBC4_RUnorm || f == MTLPixelFormatBC4_RSnorm ? 1 :
                       f == MTLPixelFormatBC5_RGUnorm || f == MTLPixelFormatBC5_RGSnorm ? 2 :
                       f == MTLPixelFormatBC6H_RGBFloat || f == MTLPixelFormatBC6H_RGBUfloat ? 8 : 0;
    NSUInteger pitch = bytes ? z.width * bytes : ((z.width + 3) / 4) * 16;
    NSUInteger rows = bytes ? z.height : (z.height + 3) / 4;
    return (BCUpload){(uint32_t)f, (uint32_t)z.width, (uint32_t)z.height, (uint32_t)row, (uint32_t)img,
                      (uint32_t)pitch, (uint32_t)(pitch * rows), (uint32_t)bytes};
}

@implementation DMBCStorage
@end
static char bc_key;
DMBCStorage *dm_bc_get(id<MTLTexture> tex) {
    if (!dm_bc_pipeline || !tex) return nil;
    return objc_getAssociatedObject(tex.parentTexture ?: tex, &bc_key);
}

static NSUInteger bc_level_bytes(id<MTLTexture> tex, NSUInteger l, NSUInteger b) {
    return ((MAX(1u, tex.width >> l) + 3) / 4) * ((MAX(1u, tex.height >> l) + 3) / 4) * MAX(1u, tex.depth >> l) * b;
}
DMBCStorage *dm_bc_attach(id<MTLTexture> tex, MTLPixelFormat f, Class type, bool keepRaw) {
    if (!tex || dm_bc_storage(f) == f) return nil;
    DMBCStorage *s = [type new];
    s->format = f;
    s->blockBytes = f == MTLPixelFormatBC1_RGBA || f == MTLPixelFormatBC1_RGBA_sRGB ||
                    f == MTLPixelFormatBC4_RUnorm || f == MTLPixelFormatBC4_RSnorm ? 8 : 16;
    if (keepRaw) {
        NSUInteger bytes = 0;
        for (NSUInteger l = 0; l < tex.mipmapLevelCount; ++l) bytes += bc_level_bytes(tex, l, s->blockBytes);
        NSUInteger faces = tex.textureType == MTLTextureTypeCube || tex.textureType == MTLTextureTypeCubeArray ? 6 : 1;
        s->raw = [tex.device newBufferWithLength:bytes * tex.arrayLength * faces options:MTLResourceStorageModePrivate];
        if (!s->raw) return nil;
    }
    objc_setAssociatedObject(tex, &bc_key, s, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    return s;
}

BCRegion dm_bc_region(id<MTLTexture> tex, NSUInteger slice, NSUInteger level, MTLOrigin o) {
    DMBCStorage *s = dm_bc_get(tex);
    if (!s || !s->raw) return (BCRegion){0};
    if (tex.parentTexture) { slice += tex.parentRelativeSlice; level += tex.parentRelativeLevel; tex = tex.parentTexture; }
    NSUInteger base = 0, stride = 0, b = s->blockBytes;
    for (NSUInteger l = 0; l < tex.mipmapLevelCount; ++l) {
        NSUInteger bytes = bc_level_bytes(tex, l, b);
        if (l < level) base += bytes;
        stride += bytes;
    }
    NSUInteger row = ((MAX(1u, tex.width >> level) + 3) / 4) * b;
    NSUInteger img = row * ((MAX(1u, tex.height >> level) + 3) / 4);
    return (BCRegion){s->raw, base + stride * slice + img * o.z + row * (o.y / 4) + b * (o.x / 4), row, img};
}

void dm_bc_copy(id e, BCRegion src, BCRegion dst, MTLSize z, NSUInteger b) {
    NSUInteger width = ((z.width + 3) / 4) * b, rows = (z.height + 3) / 4;
    if (src.row == width && dst.row == width) { width *= rows; rows = 1; }
    for (NSUInteger i = 0; i < z.depth; ++i)
        for (NSUInteger y = 0; y < rows; ++y)
            [e copyFromBuffer:src.buf sourceOffset:src.off + src.image*i + src.row*y
                     toBuffer:dst.buf destinationOffset:dst.off + dst.image*i + dst.row*y size:width];
}

// Classic Metal tracks hazards between encoders on the same queue. Reuse a
// bounded private buffer per queue, including across command buffers, so a
// loading burst cannot retain a second decoded copy of every texture.
void dm_bc_upload(id<MTLCommandBuffer> cb, BCRegion src, MTLSize z, id<MTLTexture> tex,
                  NSUInteger slice, NSUInteger level, MTLOrigin origin) {
    if (!z.width || !z.height || !z.depth) return;
    DMBCStorage *s = dm_bc_get(tex);
    BCUpload p = dm_bc_layout(s->format, z, src.row, src.image);
    static char scratch_key;
    id<MTLBuffer> out = objc_getAssociatedObject(cb.commandQueue, &scratch_key);
    if (!out) {
        out = [tex.device newBufferWithLength:DM_BC_SCRATCH options:MTLResourceStorageModePrivate | MTLResourceHazardTrackingModeTracked];
        if (!out) { fprintf(stderr, "[RED] BC conversion staging allocation failed\n"); return; }
        objc_setAssociatedObject(cb.commandQueue, &scratch_key, out, OBJC_ASSOCIATION_RETAIN);
    }
    NSUInteger step = dm_bc_stripe(p);
    for (NSUInteger i = 0; i < z.depth; ++i) for (NSUInteger y = 0; y < z.height; y += step) {
        NSUInteger h = MIN(step, z.height - y);
        p.height = (uint32_t)h;
        p.outputImage = p.outputRow * (uint32_t)(p.pixelBytes ? h : (h + 3) / 4);
        id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
        [ce setComputePipelineState:dm_bc_pipeline];
        [ce setBuffer:src.buf offset:src.off + i * src.image + (y / 4) * src.row atIndex:0];
        [ce setBuffer:out offset:0 atIndex:1];
        [ce setBytes:&p length:sizeof p atIndex:2];
        [ce dispatchThreadgroups:MTLSizeMake((z.width+31)/32, (h+15)/16, 1) threadsPerThreadgroup:MTLSizeMake(8,4,1)];
        [ce endEncoding];
        id<MTLBlitCommandEncoder> be = [cb blitCommandEncoder];
        if (!i && !y && s->raw) dm_bc_copy(be, src, dm_bc_region(tex, slice, level, origin), z, s->blockBytes);
        [be copyFromBuffer:out sourceOffset:0 sourceBytesPerRow:p.outputRow sourceBytesPerImage:p.outputImage
                sourceSize:MTLSizeMake(z.width,h,1) toTexture:tex destinationSlice:slice destinationLevel:level
         destinationOrigin:MTLOriginMake(origin.x,origin.y+y,origin.z+i)];
        [be endEncoding];
    }
}

const void *host_msl_bytes(const char *name, size_t *len) {
    if (!name) return NULL;
    int i = 0, n = (int)(sizeof k_host_msl / sizeof *k_host_msl);
    while (i < n && strcmp(k_host_msl[i].name, name)) i++;
    if (i == n) return NULL;
    if (k_host_msl[i].lib_len) { if (len) *len = k_host_msl[i].lib_len; return k_host_msl[i].lib; }
    if (len) *len = strlen(k_host_msl[i].src);
    return k_host_msl[i].src;
}
