// The guest always sees BC bytes. Only Metal texture storage and sampling change.
#pragma once
#import <Metal/Metal.h>

extern id<MTLComputePipelineState> dm_bc_pipeline;
bool dm_bc_init(id<MTLDevice> dev);
MTLPixelFormat dm_bc_storage(MTLPixelFormat guest);

typedef struct {
    uint32_t fmt, width, height, inputRow, inputImage, outputRow, outputImage, pixelBytes;
} BCUpload;
BCUpload dm_bc_layout(MTLPixelFormat fmt, MTLSize size, NSUInteger row, NSUInteger image);

// Split on block boundaries. Four rows at the largest supported texture
// width fit even when BC6H expands to eight bytes per pixel.
enum { DM_BC_SCRATCH = 4 << 20 };
static inline NSUInteger dm_bc_stripe(BCUpload p) {
    return DM_BC_SCRATCH / p.outputRow / (p.pixelBytes ? 4 : 1) * 4;
}
void dm_bc_small(BCUpload p, const uint8_t *src, uint8_t *dst);

// A level of the original BC blocks, tightly packed. A raw copy or readback
// must never use the sampled texture, even when both formats have 16-byte blocks.
typedef struct {
    __unsafe_unretained id<MTLBuffer> buf;
    NSUInteger off, row, image;
} BCRegion;
@interface DMBCStorage : NSObject {
@public
    MTLPixelFormat format;
    id<MTLBuffer> raw;
    NSUInteger blockBytes;
}
@end
DMBCStorage *dm_bc_attach(id<MTLTexture> tex, MTLPixelFormat guest, Class type, bool keepRaw);
DMBCStorage *dm_bc_get(id<MTLTexture> tex);
BCRegion dm_bc_region(id<MTLTexture> tex, NSUInteger slice, NSUInteger level, MTLOrigin origin);
void dm_bc_copy(id encoder, BCRegion src, BCRegion dst, MTLSize size, NSUInteger blockBytes);
void dm_bc_upload(id<MTLCommandBuffer> cb, BCRegion src, MTLSize size, id<MTLTexture> tex,
                  NSUInteger slice, NSUInteger level, MTLOrigin origin);
