"""Generate a crisp macOS squircle app icon (.png / .iconset / .icns) using Python stdlib."""
import argparse
import math
import shutil
import struct
import subprocess
import sys
import zlib
from pathlib import Path


def _png_chunk(chunk_type, data):
    chunk = chunk_type + data
    return struct.pack('>I', len(data)) + chunk + struct.pack('>I', zlib.crc32(chunk) & 0xFFFFFFFF)


def render_icon_png(size, path):
    """Render a minimal Apple-inspired teal book+lens squircle icon as RGBA PNG."""
    rows = []
    half = size / 2.0
    radius = size * 0.22
    pad = size * 0.08
    inner = half - pad

    for y in range(size):
        row = bytearray([0])  # PNG filter type 0
        dy = abs(y + 0.5 - half)
        for x in range(size):
            dx = abs(x + 0.5 - half)
            # Rounded square SDF
            qx = max(dx - (inner - radius), 0.0)
            qy = max(dy - (inner - radius), 0.0)
            dist = math.hypot(qx, qy) - radius
            alpha = max(0.0, min(1.0, 0.5 - dist))
            if alpha <= 0.0:
                row.extend((0, 0, 0, 0))
                continue
            # Subtle vertical clinical-teal gradient (#0E8C98 -> #085A66)
            t = y / max(1, size - 1)
            r = int(14 * (1 - t) + 8 * t)
            g = int(142 * (1 - t) + 92 * t)
            b = int(152 * (1 - t) + 104 * t)

            # Minimal white book-page & search-ring glyph in center
            nx = (x + 0.5 - half) / (size * 0.36)
            ny = (y + 0.5 - half) / (size * 0.36)
            # Book frame
            in_book_outer = (-0.72 <= nx <= 0.72) and (-0.82 <= ny <= 0.82)
            in_book_inner = (-0.56 <= nx <= 0.56) and (-0.66 <= ny <= 0.66)
            in_spine = (-0.72 <= nx <= -0.44) and (-0.82 <= ny <= 0.82)
            # Magnifying ring inside page
            ring_d = abs(math.hypot(nx - 0.08, ny + 0.08) - 0.26)
            in_ring = ring_d <= 0.075
            # Handle line from ring
            hx, hy = nx - 0.26, ny - 0.10
            proj = max(0.0, min(0.28, (hx + hy) * 0.7071))
            handle_d = math.hypot(hx - proj * 0.7071, hy - proj * 0.7071)
            in_handle = handle_d <= 0.065

            if (in_book_outer and not in_book_inner) or (in_spine and abs(nx + 0.44) <= 0.05) or in_ring or in_handle:
                r, g, b = 246, 250, 252

            row.extend((r, g, b, int(round(alpha * 255))))
        rows.append(bytes(row))

    raw = b''.join(rows)
    ihdr = struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)
    png = b'\x89PNG\r\n\x1a\n' + _png_chunk(b'IHDR', ihdr) + _png_chunk(b'IDAT', zlib.compress(raw, 9)) + _png_chunk(b'IEND', b'')
    Path(path).write_bytes(png)


def build_icns(output_path):
    """Build a macOS .icns file via iconutil (falls back to .png on non-macOS)."""
    output = Path(output_path).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == 'darwin' and shutil.which('iconutil'):
        iconset = output.with_suffix('.iconset')
        if iconset.exists():
            shutil.rmtree(iconset)
        iconset.mkdir(parents=True)
        for pt in (16, 32, 128, 256, 512):
            render_icon_png(pt, iconset / f'icon_{pt}x{pt}.png')
            render_icon_png(pt * 2, iconset / f'icon_{pt}x{pt}@2x.png')
        subprocess.run(['iconutil', '-c', 'icns', str(iconset), '-o', str(output)], check=True)
        shutil.rmtree(iconset, ignore_errors=True)
        return output
    png_out = output.with_suffix('.png')
    render_icon_png(512, png_out)
    return png_out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', default='build/LiteratureExplorer.icns')
    args = parser.parse_args()
    result = build_icns(args.output)
    print(result)


if __name__ == '__main__':
    main()
