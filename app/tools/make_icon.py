"""
Renders app/static/icon.svg into a macOS .icns file (used by build_macos_app.sh).

    ./venv/bin/python app/tools/make_icon.py <output.icns>
"""
import os
import shutil
import subprocess
import sys
import tempfile

from AppKit import (  # type: ignore  (pyobjc, installed with pywebview)
    NSBitmapImageRep,
    NSCompositingOperationSourceOver,
    NSDeviceRGBColorSpace,
    NSGraphicsContext,
    NSImage,
    NSMakeRect,
    NSPNGFileType,
    NSZeroRect,
)

SVG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static", "icon.svg")


def render(svg: NSImage, size: int, path: str) -> None:
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, size, size, 8, 4, True, False, NSDeviceRGBColorSpace, 0, 0)
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.setCurrentContext_(ctx)
    # macOS icon grid: the rounded square fills ~80% of the canvas.
    inset = size * 0.1
    svg.drawInRect_fromRect_operation_fraction_(
        NSMakeRect(inset, inset, size - 2 * inset, size - 2 * inset), NSZeroRect, NSCompositingOperationSourceOver, 1.0)
    ctx.flushGraphics()
    NSGraphicsContext.restoreGraphicsState()
    data = rep.representationUsingType_properties_(NSPNGFileType, {})
    if not data.writeToFile_atomically_(path, True):
        raise RuntimeError(f"Could not write {path}")


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    icns_path = os.path.abspath(sys.argv[1])
    svg = NSImage.alloc().initWithContentsOfFile_(SVG)
    if svg is None:
        sys.exit(f"Could not load {SVG}")
    tmp = tempfile.mkdtemp()
    iconset = os.path.join(tmp, "Synk.iconset")
    os.makedirs(iconset)
    try:
        for base in (16, 32, 128, 256, 512):
            render(svg, base, os.path.join(iconset, f"icon_{base}x{base}.png"))
            render(svg, base * 2, os.path.join(iconset, f"icon_{base}x{base}@2x.png"))
        subprocess.run(["iconutil", "-c", "icns", iconset, "-o", icns_path], check=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
