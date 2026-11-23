"""Offline analysis and encoding of detail image segments."""
import io

from PIL import Image, ImageChops, ImageOps


def load_detail_rgb(path):
    with Image.open(path) as source:
        source.load()
        with ImageOps.exif_transpose(source) as image, image.convert('RGBA') as rgba:
            rgb = Image.new('RGB', image.size, 'white')
            with rgba.getchannel('A') as alpha:
                rgb.paste(rgba, mask=alpha)
            return rgb


def _white_candidates(rgb, max_h):
    width, height = rgb.size
    if width < 2 or height < 2:
        return {}
    red, green, blue = rgb.split()
    low = memoryview(ImageChops.darker(ImageChops.darker(red, green), blue).tobytes())
    high = memoryview(ImageChops.lighter(ImageChops.lighter(red, green), blue).tobytes())
    trim = width // 100
    minimum = 4 if width < 300 else 6
    start = 0
    candidates = {}
    for y in range(height + 1):
        if y < height:
            left, right = y * width + trim, (y + 1) * width - trim
            darkest = min(low[left:right])
            if darkest >= 235 and max(high[left:right]) - darkest <= 15:
                continue
        size = y - start
        if size >= minimum:
            candidates[(start + y) // 2] = size
            if size > max_h // 4:
                for cut in range(start + 3, y - 2, max(1, max_h // 4)):
                    candidates[cut] = size
        start = y + 1
    return candidates


def find_detail_cuts(height, candidates, min_h, max_h):
    points = [0, *sorted(candidates), height]
    paths = {0: ((0, 0, 0), None)}
    for i, end in enumerate(points[1:], 1):
        best = None
        for j in range(i - 1, -1, -1):
            start = points[j]
            length = end - start
            if length > max_h:
                break
            if length < min_h or start not in paths:
                continue
            count, band_cost, squares = paths[start][0]
            # At fixed count, minimizing squared lengths minimizes variance.
            option = ((count + 1, band_cost - candidates.get(end, 0),
                       squares + length * length), start)
            if best is None or option < best:
                best = option
        if best is not None:
            paths[end] = best
    if height not in paths:
        return None
    cuts = []
    point = paths[height][1]
    while point:
        cuts.append(point)
        point = paths[point][1]
    return cuts[::-1]


def segment_heights(height, cuts):
    points = [0, *cuts, height]
    return [end - start for start, end in zip(points, points[1:])]


def _fallback(rgb, candidates, min_h, max_h):
    width, height = rgb.size
    count = (height + max_h - 1) // max_h
    gray = memoryview(rgb.convert('L').tobytes())
    stride = max(1, width // 64)
    cuts = []
    previous = 0
    for i in range(1, count):
        remaining = count - i
        ideal = round(height * i / count)
        low = max(previous + min_h, height - remaining * max_h)
        high = min(previous + max_h, height - remaining * min_h)
        center = min(high, max(low, ideal))
        radius = max(1, max_h // 16)

        def score(y):
            difference = sum(abs(gray[y * width + x] - gray[(y - 1) * width + x])
                             for x in range(0, width, stride))
            return (y not in candidates, difference, abs(y - ideal))

        previous = min(range(max(low, center - radius), min(high, center + radius) + 1), key=score)
        cuts.append(previous)
    return cuts


def analyze_detail_splits(rgb):
    width, height = rgb.size
    max_h = int(width * 2.0)
    if height <= max_h:
        return dict(width=width, height=height, too_tall=False, can_auto_split=False,
                    mode=None, cuts=[], segment_heights=[height])
    min_h = min(max(80, int(width * 0.25)), max(1, max_h // 2))
    candidates = _white_candidates(rgb, max_h)
    cuts = find_detail_cuts(height, candidates, min_h, max_h)
    auto = cuts is not None
    if not auto:
        cuts = _fallback(rgb, candidates, min_h, max_h)
    return dict(width=width, height=height, too_tall=True, can_auto_split=auto,
                mode='white_band' if auto else 'uniform_fallback', cuts=cuts,
                segment_heights=segment_heights(height, cuts))


def encode_detail_segments(rgb, cuts, max_image_bytes):
    width, height = rgb.size
    points = [0, *cuts, height]
    for start, end in zip(points, points[1:]):
        with rgb.crop((0, start, width, end)) as segment, io.BytesIO() as output:
            segment.save(output, format='JPEG', quality=95, subsampling=0)
            content = output.getvalue()
        if not 0 < len(content) <= max_image_bytes:
            raise ValueError('切段图片超过大小上限')
        yield content
