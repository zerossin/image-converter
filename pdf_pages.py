"""One request-wide PDF budget. Poppler receives only a stream, never an upload name."""
import io
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

DPI = 200
MAX_PAGES = 64
MAX_PAGE_PIXELS = 8 * 1024 * 1024
MAX_SECONDS = 20
INFO_BYTES = 128 * 1024
ADDRESS_SPACE = 192 * 1024 * 1024


def worker(page):
    # Set limits in a fresh single-threaded child, never in the web worker.
    import resource
    if not 0 <= page <= MAX_PAGES:
        raise ValueError
    if page == 0:
        command = ['pdfinfo', '-f', '1', '-l', str(MAX_PAGES), '-box', '-']
        limit = INFO_BYTES
    else:
        command = ['pdftoppm', '-r', str(DPI), '-f', str(page), '-l', str(page), '-singlefile', '-']
        limit = 3 * MAX_PAGE_PIXELS + 1024
    for key, cap in ((resource.RLIMIT_AS, ADDRESS_SPACE), (resource.RLIMIT_FSIZE, limit),
                     (resource.RLIMIT_CORE, 0)):
        soft, hard = resource.getrlimit(key)
        effective = min(n for n in (soft, hard, cap) if n != resource.RLIM_INFINITY)
        resource.setrlimit(key, (effective, effective))
    os.execvp(command[0], command)


def seconds_left(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError('PDF conversion deadline reached')
    return seconds


@contextmanager
def poppler(stream, page, deadline):
    stream.seek(0)
    # Werkzeug spools uploads to private files. Reuse the descriptor for all pages.
    with tempfile.TemporaryFile() as output:
        subprocess.run([sys.executable, '-ISB', os.path.abspath(__file__), str(page)],
                       stdin=stream, stdout=output, stderr=subprocess.DEVNULL, check=True,
                       env={k: os.environ[k] for k in ('PATH', 'LD_LIBRARY_PATH', 'TMPDIR') if k in os.environ},
                       timeout=seconds_left(deadline))
        output.seek(0)
        yield output


def preflight(stream, remaining_pages, remaining_pixels, deadline):
    if not remaining_pages:
        raise ValueError
    with poppler(stream, 0, deadline) as output:
        data = output.read(INFO_BYTES + 1)
    if len(data) > INFO_BYTES:
        raise ValueError
    count, = re.findall(rb'^Pages:[ \t]+([0-9]+)[ \t]*$', data, re.M)
    count = int(count)
    boxes = re.findall(rb'^Page[ \t]+([0-9]+) MediaBox:[ \t]+([^\r\n]+)$', data, re.M)
    if count < 1 or count > remaining_pages or len(boxes) != count:
        raise ValueError
    pixels = 0
    for expected, (number, coords) in enumerate(boxes, 1):
        x1, y1, x2, y2 = map(float, coords.split())
        width, height = math.ceil((x2-x1)*DPI/72), math.ceil((y2-y1)*DPI/72)
        if int(number) != expected or min(width, height) <= 0 or width*height > MAX_PAGE_PIXELS:
            raise ValueError
        pixels += width*height
        if pixels > remaining_pixels:
            raise ValueError
    return count, pixels


def convert(files, extension, pixel_budget):
    from PIL import Image
    deadline = time.monotonic() + MAX_SECONDS
    plan = []
    pages_left, estimate = MAX_PAGES, pixel_budget
    for stream, stem in files:
        count, pixels = preflight(stream, pages_left, estimate, deadline)
        plan.append((stream, stem, count))
        pages_left -= count
        estimate -= pixels
    results = []
    for stream, stem, count in plan:
        for index in range(1, count + 1):
            with poppler(stream, index, deadline) as raster, Image.open(raster, formats=['PPM']) as page:
                # PDF box reporting can round coordinates. Check the actual raster before decoding.
                pixels = page.width * page.height
                if pixels > min(pixel_budget, MAX_PAGE_PIXELS):
                    raise ValueError
                pixel_budget -= pixels
                buffer = io.BytesIO()
                page.save(buffer, format='JPEG' if extension in ('jpg','jpeg') else extension.upper())
                seconds_left(deadline)
                buffer.seek(0)
                results.append((f'{stem}_page_{index}.{extension}', buffer))
    return results


if __name__ == '__main__':
    worker(int(sys.argv[1]))
