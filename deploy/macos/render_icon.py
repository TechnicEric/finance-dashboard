"""Render icon.svg to a transparent 1024x1024 PNG (used by build_app.sh).

Quick Look (`qlmanage -t`) paints SVG thumbnails onto an opaque white background, which
leaves a white square around the rounded icon, so draw it with AppKit instead (NSImage
reads SVG natively on macOS 13+).

Usage: python render_icon.py <icon.svg> <out.png>
"""

import sys

from AppKit import (
    NSBitmapImageFileTypePNG,
    NSBitmapImageRep,
    NSCalibratedRGBColorSpace,
    NSCompositingOperationSourceOver,
    NSGraphicsContext,
    NSImage,
    NSMakeRect,
)

SIZE = 1024


def main(svg_path, png_path):
    """Draw `svg_path` at SIZE x SIZE onto a transparent bitmap and save it as PNG."""
    image = NSImage.alloc().initWithContentsOfFile_(svg_path)
    if image is None:
        sys.exit(f"Could not load {svg_path}")
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, SIZE, SIZE, 8, 4, True, False, NSCalibratedRGBColorSpace, 0, 0
    )
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    image.drawInRect_fromRect_operation_fraction_(
        NSMakeRect(0, 0, SIZE, SIZE), NSMakeRect(0, 0, 0, 0), NSCompositingOperationSourceOver, 1.0
    )
    NSGraphicsContext.restoreGraphicsState()
    data = rep.representationUsingType_properties_(NSBitmapImageFileTypePNG, {})
    if not data.writeToFile_atomically_(png_path, True):
        sys.exit(f"Could not write {png_path}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
