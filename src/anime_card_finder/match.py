from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import asdict, dataclass
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Lock
from time import monotonic, sleep, time
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid
from zipfile import BadZipFile

os.environ.setdefault('OPENBLAS_NUM_THREADS', '2')
import numpy as np


INDEX_FPS = 4
FINE_FPS = 48
WIDTH, HEIGHT = 48, 32
FEATURE_SIZE = 160
FRAME_BYTES = WIDTH * HEIGHT
COARSE_BLOCK = 8192
INDEX_FORMAT = 2
DEFAULT_OUTPUT = Path(r'D:\原画卡')
DEFAULT_CACHE = Path(os.environ.get('LOCALAPPDATA', tempfile.gettempdir())) / 'AnimeCardFinder' / 'index'
REFERENCE_MAX_SECONDS = 90 * 60
SHORT_REFERENCE_SECONDS = 5 * 60
REFERENCE_DOWNLOAD_BYTES = 2 * 1024 ** 3
STANDARD_RATES = (1.0, 1000 / 1001, 1001 / 1000, 24 / 25, 25 / 24)
COARSE_RATES = (1.0, .96, .98, 1.02, 1.042, .94, 1.06)
LONG_RATES = (*STANDARD_RATES, 24000 / 1001 / 25, 25 / (24000 / 1001), .98, 1.02, .94, 1.06)
PREVIEW_WIDTH, PREVIEW_HEIGHT = 220, 126
PREVIEW_FILTER = (f'scale={PREVIEW_WIDTH}:{PREVIEW_HEIGHT}:force_original_aspect_ratio=decrease:force_divisible_by=2,'
                  f'pad={PREVIEW_WIDTH}:{PREVIEW_HEIGHT}:(ow-iw)/2:(oh-ih)/2')
BOORU_HOSTS = {'sakugabooru.com', 'www.sakugabooru.com', 'media.sakugabooru.com'}
BOORU_REQUEST_INTERVAL = 2.0
VIDEO_EXTENSIONS = {'.mp4', '.webm', '.gif', '.m4v'}
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)


@dataclass(frozen=True)
class Media:
    duration: float
    width: int
    height: int
    fps: float
    ten_bit: bool


@dataclass(frozen=True)
class Candidate:
    start: float
    end: float
    score: float
    speed: float
    coverage: float
    boundary_score: float
    ref_start: float | None = None
    ref_end: float | None = None


def seconds(value):
    ms = round(float(value) * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f'{h:02}:{m:02}:{s:02}.{ms:03}'


def parse_time(value):
    pieces = value.strip().split(':')
    if not 1 <= len(pieces) <= 3:
        raise ValueError('时间格式为秒数或 HH:MM:SS.mmm。')
    try:
        total = sum(float(part) * 60 ** power for power, part in enumerate(reversed(pieces)))
    except ValueError:
        raise ValueError('时间格式为秒数或 HH:MM:SS.mmm。') from None
    if not math.isfinite(total) or total < 0:
        raise ValueError('时间必须是非负数。')
    return total


def ffmpeg_executable():
    configured = os.environ.get('IMAGEIO_FFMPEG_EXE')
    if configured:
        path = Path(configured).expanduser()
        if path.is_absolute() and path.is_file():
            return str(path)
        raise ValueError('IMAGEIO_FFMPEG_EXE 必须指向有效的 FFmpeg 可执行文件的绝对路径。')
    if getattr(sys, 'frozen', False):
        companion = Path(sys.executable).with_name('ffmpeg.exe')
        if companion.is_file():
            return str(companion)
    if path := shutil.which('ffmpeg'):
        return path
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
    except ModuleNotFoundError as exc:
        raise ValueError('找不到 FFmpeg。请把 ffmpeg.exe 放在程序旁边、加入 PATH，或设置 IMAGEIO_FFMPEG_EXE。') from exc
    return get_ffmpeg_exe()


def ffmpeg(*args):
    return [ffmpeg_executable(), '-hide_banner', '-nostdin', *map(str, args)]


def run(*args):
    return subprocess.run(ffmpeg(*args), capture_output=True, creationflags=NO_WINDOW)


def fail(result, message):
    details = result.stderr.decode('utf-8', 'replace').strip().splitlines()
    raise ValueError(message + ('\n' + '\n'.join(details[-5:]) if details else ''))


def media_info(path):
    result = run('-i', path)
    info = result.stderr.decode('utf-8', 'replace')
    duration = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', info)
    streams = [line for line in info.splitlines() if 'Video:' in line and '(attached pic)' not in line]
    if not duration or not streams:
        fail(result, '无法读取视频或时长。')
    stream = streams[0]
    dimensions = re.search(r',\s*(\d{1,5})x(\d{1,5})\b', stream)
    fps = re.search(r'([\d.]+) fps\b', stream)
    if not dimensions:
        fail(result, '无法读取画面分辨率。')
    color = re.search(r'\b(?:[a-z0-9_]*(?:10|12|14|16)(?:le|be)|p010le|p016le)\b', stream)
    return Media(parse_time(':'.join(duration.groups())), *map(int, dimensions.groups()),
                 float(fps[1]) if fps else 24.0, bool(color))


class BooruPace:
    def __init__(self):
        self.lock = Lock()
        self.next_request = self.retry_at = 0.0

    def reserve(self):
        while True:
            with self.lock:
                now = monotonic()
                if now < self.retry_at:
                    wait = math.ceil(self.retry_at - now)
                    raise ValueError(f'站点暂时限制请求。请等待约 {wait} 秒，或改用本地参考。')
                delay = self.next_request - now
                if delay <= 0:
                    self.next_request = now + BOORU_REQUEST_INTERVAL
                    return
            sleep(delay)

    def cooldown(self, header):
        delay = 60.0
        if header:
            try:
                delay = float(int(header)) if header.isdecimal() else parsedate_to_datetime(header).timestamp() - time()
            except (ValueError, TypeError, OverflowError, AttributeError, OSError):
                pass
        with self.lock:
            self.retry_at = max(self.retry_at, monotonic() + max(5.0, delay))


BOORU_PACE = BooruPace()


class PublicRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            BOORU_PACE.reserve()
        return redirected


def check_url(url):
    parts = urlsplit(url)
    if (parts.scheme != 'https' or parts.hostname not in BOORU_HOSTS
            or parts.username is not None or parts.port not in (None, 443)):
        raise ValueError('只接受 Sakugabooru 的 HTTPS 帖子或视频地址。')
    return parts


def open_public(url):
    check_url(url)
    BOORU_PACE.reserve()
    try:
        return build_opener(PublicRedirect()).open(
            Request(url, headers={'User-Agent': 'AnimeCardFinder/6.0'}), timeout=18)
    except HTTPError as exc:
        if exc.code in (429, 503):
            BOORU_PACE.cooldown(exc.headers.get('Retry-After'))
            exc.close()
            raise ValueError(f'Sakugabooru 暂时限制请求（HTTP {exc.code}）。请稍后重试或使用本地参考。') from exc
        raise


class PostVideos(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag in {'video', 'source', 'a'}:
            self.links.append((0 if tag != 'a' else 2, attrs.get('src') or attrs.get('href')))
        if tag == 'meta' and (attrs.get('property') or '').startswith('og:video'):
            self.links.append((1, attrs.get('content')))


def post_video_url(html, page):
    parser = PostVideos()
    parser.feed(html)
    for _, link in sorted(parser.links, key=lambda item: item[0]):
        if not link:
            continue
        target = urljoin(page, link)
        parts = urlsplit(target)
        if Path(parts.path).suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        try:
            check_url(target)
            return target
        except ValueError:
            continue
    raise ValueError('帖子未返回公开的视频文件。可选择已下载的参考片段。')


def public_post_media(url, post_id):
    endpoint = f'https://www.sakugabooru.com/post.json?tags=id%3A{post_id}&limit=1'
    try:
        with open_public(endpoint) as response:
            entries = json.loads(response.read(256_000))
    except HTTPError as exc:
        if exc.code not in (404, 405, 406):
            raise
        entries = None
    except (json.JSONDecodeError, UnicodeError):
        entries = None
    if isinstance(entries, list):
        for post in entries:
            if not isinstance(post, dict) or str(post.get('id')) != post_id:
                continue
            if post.get('status') == 'deleted':
                break
            media = post.get('file_url')
            if isinstance(media, str):
                target = urljoin(endpoint, media)
                if Path(check_url(target).path).suffix.lower() in VIDEO_EXTENSIONS:
                    return target
            break
        raise ValueError('该帖子没有可访问的视频文件。可选择已保存的本地参考。')
    # The HTML fallback is only for an unavailable or changed metadata endpoint.
    with open_public(url) as response:
        return post_video_url(response.read(4_000_000).decode('utf-8', 'replace'), response.url)


def reference_file(reference, temporary):
    if not reference.lower().startswith(('https://', 'http://')):
        local = Path(reference).expanduser().resolve(strict=True)
        if not local.is_file():
            raise ValueError('请提供参考视频文件。')
        return local
    try:
        url = reference.split('#', 1)[0]
        parts = check_url(url)
        extension = Path(parts.path).suffix.lower()
        post_id = None
        if extension not in VIDEO_EXTENSIONS:
            post = re.fullmatch(r'/post/show/(\d{1,12})(?:/[^/]+)?/?', parts.path)
            if not post:
                raise ValueError('请使用单个帖子的 /post/show/编号 链接，或选择本地参考视频。')
            post_id = str(int(post[1]))
        key = hashlib.sha256((f'post:{post_id}' if post_id else url).encode()).hexdigest()
        directory = Path(temporary)
        for suffix in VIDEO_EXTENSIONS:
            leased = directory / (key + suffix)
            if leased.is_file():
                return leased
        if post_id:
            url = public_post_media(url, post_id)
            extension = Path(urlsplit(url).path).suffix.lower()
        target = directory / (key + extension)
        part = directory / (uuid.uuid4().hex + '.part')
        try:
            with open_public(url) as response, part.open('wb') as output:
                if 'text/html' in response.headers.get('Content-Type', ''):
                    raise ValueError('网站返回了网页。可选择已下载的参考片段。')
                size = response.headers.get('Content-Length', '')
                expected = int(size) if size.isdecimal() else None
                if expected is not None and expected > REFERENCE_DOWNLOAD_BYTES:
                    raise ValueError('在线参考超过 2 GB，请使用本地文件。')
                downloaded = 0
                while chunk := response.read(1024 * 1024):
                    downloaded += len(chunk)
                    if downloaded > REFERENCE_DOWNLOAD_BYTES:
                        raise ValueError('在线参考超过 2 GB，请使用本地文件。')
                    output.write(chunk)
                if not downloaded or (expected is not None and downloaded != expected):
                    raise ValueError('参考文件下载不完整。请稍后重试或使用本地参考。')
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)
        return target
    except OSError as exc:
        raise ValueError(f'访问 Sakugabooru 失败（{exc}）。可选择已下载的参考片段。') from exc


def frame_batches(path, fps, start=0, duration=None, batch_size=64):
    options = ['-ss', f'{start:.6f}'] if start else []
    if duration is not None:
        options += ['-t', f'{duration:.6f}']
    filters = (f'fps={fps}:start_time=0:round=up,'
               f'scale={WIDTH}:{HEIGHT}:flags=area,format=gray')
    argv = ffmpeg('-v', 'error', '-filter_threads', '2', *options, '-i', path,
                  '-map', '0:V:0', '-an', '-sn', '-vf', filters, '-threads', '1',
                  '-f', 'rawvideo', 'pipe:1')
    received = 0
    with tempfile.TemporaryFile() as errors:
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=errors, creationflags=NO_WINDOW) as process:
            try:
                while chunk := process.stdout.read(FRAME_BYTES * batch_size):
                    if len(chunk) % FRAME_BYTES:
                        raise ValueError('视频解码中断，收到不完整的画面。')
                    received += len(chunk) // FRAME_BYTES
                    yield np.frombuffer(chunk, dtype=np.uint8).reshape(-1, HEIGHT, WIDTH)
            except BaseException:
                if process.poll() is None:
                    process.kill()
                raise
            status = process.wait()
        if status or not received:
            errors.seek(0)
            detail = errors.read(3000).decode('utf-8', 'replace').strip()
            raise ValueError(f'无法解码画面。{detail}')


def frames(path, fps, start=0, duration=None):
    blocks = list(frame_batches(path, fps, start, duration))
    return blocks[0] if len(blocks) == 1 else np.concatenate(blocks)


def picture_area(raw):
    sample = raw[::max(len(raw) // 240, 1)]
    # Only remove persistent, nearly black borders. Dark but textured drawings
    # remain part of the picture, as do borders obscured by varied imagery.
    level = np.percentile(sample, 92, axis=0)
    rows = np.flatnonzero((np.percentile(level, 80, axis=1) > 11) | (level.std(axis=1) > 4))
    cols = np.flatnonzero((np.percentile(level, 80, axis=0) > 11) | (level.std(axis=0) > 4))
    if len(rows) < HEIGHT // 2 or len(cols) < WIDTH // 2:
        return (0, HEIGHT, 0, WIDTH)
    return (min(int(rows[0]), 8), max(int(rows[-1]) + 1, HEIGHT - 8),
            min(int(cols[0]), 8), max(int(cols[-1]) + 1, WIDTH - 8))


def features(raw, area):
    top, bottom, left, right = area
    # Ignore frame edges and the usual hard-subtitle band.
    rows = (top + (bottom - top) * np.linspace(.12, .72, 10)).round().astype(int)
    cols = (left + (right - left) * np.linspace(.07, .92, 16)).round().astype(int)
    samples = raw[:, rows[:, None], cols].astype(np.float32)
    samples += raw[:, rows[:, None], cols + 1]
    samples += raw[:, rows[:, None] + 1, cols]
    samples += raw[:, rows[:, None] + 1, cols + 1]
    samples *= .25
    texture = samples.reshape(len(raw), -1)
    brightness = texture.mean(axis=1, keepdims=True)
    threshold = np.clip((brightness + 7) * .72, 12, 42)
    weight = np.minimum(1, np.linalg.norm(texture - brightness, axis=1, keepdims=True) / threshold)
    reliable = weight[:, 0] >= 1
    # Log luma keeps frame structure similar under exposure and gamma changes.
    vectors = np.log1p(texture * .25)
    vectors -= vectors.mean(axis=1, keepdims=True)
    vectors *= weight / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), .001)
    return vectors, reliable


def source_index(path, info, folder, say, label='正片'):
    identity = path.stat()
    key = hashlib.sha256(f'{INDEX_FORMAT}\n{INDEX_FPS}\n{path}\n{identity.st_size}\n{identity.st_mtime_ns}'.encode()).hexdigest()
    cache = folder / f'{key}.npz'
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        cache = None
    try:
        if cache is not None and cache.is_file():
            with np.load(cache, allow_pickle=False) as data:
                vectors = data['vectors']
                area = tuple(map(int, data['area']))
            if (vectors.dtype == np.float32 and vectors.ndim == 2 and len(vectors)
                    and vectors.shape[1] == FEATURE_SIZE and len(area) == 4
                    and 0 <= area[0] < area[1] <= HEIGHT and 0 <= area[2] < area[3] <= WIDTH):
                say(f'复用{label}画面索引 · {seconds(info.duration)}')
                return vectors, area
    except (OSError, ValueError, KeyError, BadZipFile, EOFError):
        pass

    total = seconds(info.duration)
    say(f'首次扫描{label} 0% · {seconds(0)} / {total}')
    # Keep sampled pixels on disk while measuring the framing. Only compact
    # descriptors and a few batches need to stay in memory for the search.
    with tempfile.TemporaryFile() as samples_file:
        count = 0
        with closing(frame_batches(path, INDEX_FPS)) as batches:
            for batch in batches:
                samples_file.write(batch)
                count += len(batch)
                position = min(count / INDEX_FPS, info.duration)
                say(f'扫描{label} {position / info.duration:.0%} · {seconds(position)} / {total}')

        say(f'正在建立{label}索引 · {total}')
        sample_positions = range(0, count, max(count // 240, 1))
        sample = np.empty((len(sample_positions), HEIGHT, WIDTH), dtype=np.uint8)
        for row, position in zip(sample, sample_positions):
            samples_file.seek(position * FRAME_BYTES)
            row[:] = np.frombuffer(samples_file.read(FRAME_BYTES), dtype=np.uint8).reshape(HEIGHT, WIDTH)
        area = picture_area(sample)
        vectors = np.empty((count, FEATURE_SIZE), dtype=np.float32)
        samples_file.seek(0)
        for offset in range(0, count, 512):
            block = np.frombuffer(samples_file.read(512 * FRAME_BYTES), dtype=np.uint8).reshape(-1, HEIGHT, WIDTH)
            vectors[offset:offset + len(block)], _ = features(block, area)

    latest = path.stat()
    if (latest.st_size, latest.st_mtime_ns) != (identity.st_size, identity.st_mtime_ns):
        raise ValueError(f'{label}在扫描期间发生变化，请等文件保存完成后再匹配。')
    if cache is not None:
        temporary = cache.with_name(f'{key}.{uuid.uuid4().hex}.tmp.npz')
        try:
            np.savez(temporary, vectors=vectors, area=area)
            os.replace(temporary, cache)
        except OSError:
            temporary.unlink(missing_ok=True)
    return vectors, area


def anchors(vectors, reliable, limit):
    positions = np.flatnonzero(reliable)
    if len(positions) < 2:
        raise ValueError('参考画面太暗、太短或过于单一。可换一个包含更多画面变化的参考。')
    return positions[np.linspace(0, len(positions) - 1, min(limit, len(positions))).round().astype(int)]


def sequence_score(values):
    return .7 * values.mean(axis=0) + .3 * np.quantile(values, .2, axis=0)


def coarse_candidates(source, reference, duration):
    vectors, reliable = features(reference, picture_area(reference))
    return indexed_candidates(source, vectors, reliable, duration)


def indexed_candidates(source, vectors, reliable, duration, anchor_count=28, search_rates=COARSE_RATES):
    samples = anchors(vectors, reliable, anchor_count)
    query = vectors[samples]
    best = np.full(len(source), -2.0)
    rates = np.ones(len(source))
    plans = []
    for rate in search_rates:
        offsets = np.rint(samples * rate).astype(int)
        count = len(source) - max(int(np.ceil(duration * INDEX_FPS * rate)) - 1, offsets[-1])
        if count > 0:
            plans.append((rate, offsets, count))
    if not plans:
        return []
    overlap = max(offsets[-1] for _, offsets, _ in plans)
    for first in range(0, max(count for _, _, count in plans), COARSE_BLOCK):
        block_end = first + COARSE_BLOCK
        similarity = query @ source[first:block_end + overlap].T
        for rate, offsets, count in plans:
            last = min(block_end, count)
            if last <= first:
                continue
            size = last - first
            aligned = np.array([row[offset:offset + size] for row, offset in zip(similarity, offsets)])
            scores = sequence_score(aligned)
            better = scores > best[first:last]
            best[first:last][better] = scores[better]
            rates[first:last][better] = rate
    choices = []
    radius = round(max(.5, min(2, duration * .2)) * INDEX_FPS)
    for _ in range(6):
        index = int(best.argmax())
        if best[index] < .32:
            break
        choices.append((index / INDEX_FPS, rates[index]))
        best[max(0, index - radius):index + radius + 1] = -2
    return choices


def refine(path, info, area, bounds, speed, duration, ref_vectors, samples):
    beginning, last_start = bounds
    ending = min(info.duration, last_start + duration * (max(speed, 1.042) + .025))
    source, _ = features(frames(path, FINE_FPS, beginning, ending - beginning), area)
    similarity = ref_vectors[samples] @ source.T
    starts = np.arange(min(len(source), round((last_start - beginning) * FINE_FPS) + 1))
    edge_length = FINE_FPS * min(.85, duration / 3)
    first = samples < edge_length
    last = samples >= duration * FINE_FPS - edge_length - 1
    variants = sorted(set(list(STANDARD_RATES) + list(np.arange(speed - .017, speed + .018, .002))
                          + list(np.arange(.95, 1.061, .005))),
                      key=lambda rate: abs(rate - 1))
    best = None
    for rate in variants:
        valid = starts[beginning + starts / FINE_FPS + duration * rate <= info.duration + .021]
        offsets = np.rint(samples * rate).astype(int)
        valid = valid[valid + offsets[-1] < len(source)]
        if not len(valid):
            continue
        positions = valid[None, :] + offsets[:, None]
        comparisons = np.take_along_axis(similarity, positions, axis=1)
        scores = sequence_score(comparisons)
        peak = int(scores.argmax())
        score = float(scores[peak])
        rank = score - (0 if rate in STANDARD_RATES else .004) - .015 * abs(rate - 1)
        if best is None or rank > best[0]:
            # A still drawing can occupy multiple samples. Use the center of a tied peak.
            near = np.flatnonzero(scores >= score - .001)
            adjacent = near[np.abs(near - peak) <= 3]
            chosen = adjacent[len(adjacent) // 2]
            start = beginning + float(valid[chosen]) / FINE_FPS
            aligned = comparisons[:, chosen]
            coverage = float(np.mean(aligned >= .78))
            boundary_score = min(float(aligned[group].mean()) if group.any() else 0.0 for group in (first, last))
            best = (rank, Candidate(start, min(info.duration, start + duration * rate), score, float(rate),
                                    coverage, boundary_score))
    return best[1] if best else None


def segment_seeds(index, low):
    vectors, reliable = features(low, picture_area(low))
    groups = {}
    width = 6
    for start in range(0, len(low) - width + 1, 3):
        samples = np.flatnonzero(reliable[start:start + width])
        if len(samples) < 4 or len(index) < width:
            continue
        comparisons = vectors[start + samples] @ index.T
        aligned = np.array([row[offset:len(index) - width + offset + 1]
                            for row, offset in zip(comparisons, samples)])
        scores = .7 * aligned.mean(axis=0) + .3 * aligned.min(axis=0)
        peak = int(scores.argmax())
        quality = float(scores[peak])
        if quality < .72:
            continue
        # Two equally plausible occurrences cannot establish a splice by themselves.
        rivals = scores.copy()
        rivals[max(0, peak - INDEX_FPS):peak + INDEX_FPS + 1] = -1
        if float(rivals.max()) > quality - .035:
            continue
        offset = peak - start
        key = next((key for key in (offset, offset - 1, offset + 1) if key in groups), offset)
        groups.setdefault(key, []).append((start, quality))
    ordered = sorted(groups.items(), key=lambda pair: len(pair[1]), reverse=True)
    for shift, support in ordered[:24]:
        if len(support) < 2 and support[0][1] < .91:
            continue
        first, last = support[0][0], support[-1][0] + width
        yield shift / INDEX_FPS, max(0, first / INDEX_FPS - 1.6), min(len(low) / INDEX_FPS, last / INDEX_FPS + 1.6)


def matching_run(mask):
    # Bridge low-detail frames inside a match, but preserve real jumps in the source.
    connected = mask.copy()
    hits = np.flatnonzero(mask)
    for left, right in zip(hits, hits[1:]):
        if 1 < right - left <= 5:
            connected[left:right] = True
    transitions = np.flatnonzero(np.diff(np.r_[False, connected, False]))
    return list(zip(transitions[::2], transitions[1::2]))


def segment_matches(path, info, index, area, low, vectors, reliable, duration):
    matches = []
    for shift, first, last in segment_seeds(index, low):
        left, right = round(first * FINE_FPS), min(len(vectors), round(last * FINE_FPS))
        reference = vectors[left:right]
        base = max(0, shift + first - .5)
        stop = min(info.duration, shift + last + .5)
        if not len(reference) or stop <= base:
            continue
        source, _ = features(frames(path, FINE_FPS, base, stop - base), area)
        center = round((shift + left / FINE_FPS - base) * FINE_FPS)
        best = None
        for delta in range(center - 22, center + 23):
            indexes = np.arange(len(reference)) + delta
            valid = (indexes >= 0) & (indexes < len(source)) & reliable[left:right]
            values = np.zeros(len(reference))
            values[valid] = np.einsum('ij,ij->i', reference[valid], source[indexes[valid]])
            mask = values >= .91
            runs = [(a, b) for a, b in matching_run(mask) if b - a >= FINE_FPS * .65]
            strength = sum(float(values[a:b].sum()) for a, b in runs)
            if runs and (best is None or strength > best[0]):
                best = strength, delta, values, runs
        if best is None:
            continue
        _, delta, values, runs = best
        for a, b in runs:
            start, end = base + (a + delta) / FINE_FPS, min(info.duration, base + (b + delta) / FINE_FPS)
            ref_start, ref_end = (left + a) / FINE_FPS, min(duration, (left + b) / FINE_FPS)
            scores = values[a:b]
            if end > start and ref_end > ref_start and scores.mean() >= .88:
                matches.append(Candidate(float(start), float(end), float(scores.mean()), 1.0,
                                         float(np.mean(scores >= .91)), float(min(scores[0], scores[-1])),
                                         float(ref_start), float(ref_end)))
    selected = []
    for candidate in sorted(matches, key=lambda item: (item.ref_end - item.ref_start) * item.score, reverse=True):
        overlaps = [item for item in selected if min(candidate.ref_end, item.ref_end)
                    - max(candidate.ref_start, item.ref_start) > .15]
        if any(abs(candidate.score - item.score) < .02 and abs(candidate.start - item.start) > .5
               and abs((candidate.ref_end - candidate.ref_start) - (item.ref_end - item.ref_start)) < .2
               for item in overlaps):
            return []
        if not overlaps:
            selected.append(candidate)
    selected.sort(key=lambda item: item.ref_start)
    if len(selected) < 2:
        return []
    coverage = sum(item.ref_end - item.ref_start for item in selected) / duration
    offsets = [item.start - item.ref_start for item in selected]
    return selected if coverage >= .7 and max(offsets) - min(offsets) > .35 else []


def alignment_quality(source, reference, reliable, start, speed):
    values = np.zeros(len(reference), dtype=np.float32)
    for first in range(0, len(reference), 1024):
        last = min(first + 1024, len(reference))
        expected = np.rint(start * INDEX_FPS + np.arange(first, last) * speed).astype(int)
        block = reference[first:last]
        scores = values[first:last]
        for offset in (0, -1, 1):
            indexes = expected + offset
            valid = (indexes >= 0) & (indexes < len(source))
            compare = np.einsum('ij,ij->i', block[valid], source[indexes[valid]])
            scores[valid] = np.maximum(scores[valid], compare)
    evidence = values[reliable]
    score = float(sequence_score(evidence))
    verified = values >= .78
    coverage = float(np.mean(verified[reliable]))
    # A strong global average cannot excuse a visibly different stretch of the cut.
    changes = np.flatnonzero(np.diff(np.r_[False, reliable & ~verified, False]))
    uninterrupted = not np.any(changes[1::2] - changes[::2] >= 3 * INDEX_FPS)
    return score, coverage, bool(uninterrupted)


def boundary_probe(path, info, area, query, expected, speed):
    if query is None:
        return expected, 0.0
    vectors, samples, span = query
    beginning = max(0.0, expected - 1.0)
    ending = min(info.duration, expected + span * speed + 1.0)
    if ending - beginning < .1:
        return expected, 0.0
    source, _ = features(frames(path, FINE_FPS, beginning, ending - beginning), area)
    offsets = np.rint(samples * speed).astype(int)
    count = len(source) - offsets[-1]
    if count <= 0:
        return expected, 0.0
    similarity = vectors @ source.T
    aligned = np.array([row[offset:offset + count] for row, offset in zip(similarity, offsets)])
    scores = sequence_score(aligned)
    peak = int(scores.argmax())
    similar = np.flatnonzero(scores >= scores[peak] - .002)
    near = similar[np.abs(similar - peak) <= 3]
    position = int(near[len(near) // 2])
    quality = float(scores[position])
    if np.any(np.abs(similar - position) > 7):
        quality = min(quality, .75)
    return beginning + position / FINE_FPS, quality


def long_candidates(source, info, source_vectors, area, reference, clip, cache, say):
    vectors, ref_area = source_index(reference, clip, cache, say, label='长参考')
    reliable = np.einsum('ij,ij->i', vectors, vectors) >= .99
    say(f'在整部正片中查找长参考 · 正片 {seconds(info.duration)} · 参考 {seconds(clip.duration)}')
    points = indexed_candidates(source_vectors, vectors, reliable, clip.duration, anchor_count=72, search_rates=LONG_RATES)
    shortlist = []
    for point, speed in points:
        score, coverage, uninterrupted = alignment_quality(source_vectors, vectors, reliable, point, speed)
        if score >= .4:
            shortlist.append((score, coverage, uninterrupted, point, speed))
    shortlist.sort(reverse=True)
    if not shortlist:
        return []

    probe_span = 3.0
    last_probe = clip.duration - probe_span
    probes = []
    for begin in (0, last_probe):
        raw = frames(reference, FINE_FPS, begin, probe_span)
        probe, usable = features(raw, ref_area)
        if usable.sum() < 4:
            probes.append(None)
        else:
            samples = anchors(probe, usable, 30)
            probes.append((probe[samples], samples, probe_span))

    results = []
    for number, (score, coverage, uninterrupted, point, speed) in enumerate(shortlist, 1):
        say(f'核对长参考首尾 {number}/{len(shortlist)} · {seconds(point)}')
        start, head = boundary_probe(source, info, area, probes[0], point, speed)
        tail_time, tail = boundary_probe(source, info, area, probes[1], point + last_probe * speed, speed)
        fitted_speed = (tail_time - start) / last_probe
        anchored = min(head, tail) >= .78 and abs(fitted_speed - speed) <= .003
        if anchored:
            score, coverage, uninterrupted = alignment_quality(source_vectors, vectors, reliable, start, fitted_speed)
            end = start + clip.duration * fitted_speed
        else:
            start, fitted_speed = point, speed
            end = start + clip.duration * speed
        boundary = min(head, tail) if anchored and uninterrupted else 0.0
        if end > info.duration + .1:
            boundary = 0.0
        end = min(info.duration, end)
        if end > start:
            results.append(Candidate(float(start), float(end), score, fitted_speed, coverage, boundary))
    distinct = []
    for candidate in sorted(results, key=lambda item: item.score, reverse=True):
        if all(abs(candidate.start - other.start) > .3 for other in distinct):
            distinct.append(candidate)
    return distinct


class SourceSearch:
    def __init__(self, source, cache=DEFAULT_CACHE):
        self.path = Path(source).resolve(strict=True)
        self.info = media_info(self.path)
        self.cache = Path(cache)
        self.index = None

    def locate(self, reference, say=print):
        source, info = self.path, self.info
        reference = Path(reference).resolve(strict=True)
        clip = media_info(reference)
        if not .45 <= clip.duration <= REFERENCE_MAX_SECONDS:
            raise ValueError(f'参考片段须在 0.45 秒到 {REFERENCE_MAX_SECONDS // 60} 分钟之间。'
                             f'当前正片时长 {seconds(info.duration)}，可作为搜索来源。')
        if clip.duration > info.duration * 1.06:
            raise ValueError('参考比正片还长，请检查两个输入的位置。')
        if self.index is None:
            self.index = source_index(source, info, self.cache, say)
        else:
            say(f'复用本次扫描的正片索引 · {seconds(info.duration)}')
        index, area = self.index
        if clip.duration > SHORT_REFERENCE_SECONDS:
            return long_candidates(source, info, index, area, reference, clip, self.cache, say)
        low = frames(reference, INDEX_FPS)
        if len(low) < 2:
            raise ValueError('参考太短。请提供包含连续画面的参考。')
        say(f'在整部正片中查找参考 · {seconds(info.duration)}')
        points = coarse_candidates(index, low, clip.duration)
        high = frames(reference, FINE_FPS)
        vectors, reliable = features(high, picture_area(high))
        samples = anchors(vectors, reliable, 56)
        edge_count = max(2, round(min(.85, clip.duration / 3) * FINE_FPS))
        edge_samples = np.r_[np.flatnonzero(reliable[:edge_count])[::3],
                             len(high) - edge_count + np.flatnonzero(reliable[-edge_count:])[::3]]
        samples = np.union1d(samples, edge_samples)
        candidates = []
        window = max(1.1, clip.duration * .022)
        for number, (point, speed) in enumerate(points, 1):
            say(f'校准候选 {number}/{len(points)} · {seconds(point)}')
            previous = max((p for p, _ in points if p < point), default=point - 2 * window)
            following = min((p for p, _ in points if p > point), default=point + 2 * window)
            bounds = (max(0, point - window, (previous + point) / 2), min(point + window, (point + following) / 2))
            if candidate := refine(source, info, area, bounds, speed, clip.duration, vectors, samples):
                if candidate.score >= .38:
                    candidates.append(candidate)
        distinct = []
        for candidate in sorted(candidates, key=lambda candidate: candidate.score, reverse=True):
            if all(abs(candidate.start - prior.start) > .15 for prior in distinct):
                distinct.append(candidate)
        if clip.duration >= 2.5 and confidence(distinct) not in {'相似度高', '多处相似'}:
            say('整段未对齐，正在检查参考是否由多段镜头拼接。')
            split = segment_matches(source, info, index, area, low, vectors, reliable, clip.duration)
            if split:
                return split
        return distinct


def locate(source, reference, cache=DEFAULT_CACHE, say=print):
    return SourceSearch(source, cache).locate(reference, say)


def confidence(candidates):
    if candidates and candidates[0].ref_start is not None:
        return f'分段匹配 · {len(candidates)} 段'
    if not candidates or candidates[0].score < .78:
        return '待核对'
    if len(candidates) > 1 and candidates[0].score - candidates[1].score < .045:
        return '多处相似'
    if candidates[0].coverage < .86 or candidates[0].boundary_score < .78:
        return '片段或边界待核对'
    return '相似度高'


def file_part(value):
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '＿', value).strip(' .')[:52].rstrip(' .')
    if not cleaned:
        raise ValueError('请填写作品名和原画师名。')
    if cleaned.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL',
                                         *(f'{p}{i}' for p in ('COM', 'LPT') for i in range(1, 10))}:
        cleaned = '_' + cleaned
    return cleaned


def nearby_frame_times(source, position):
    seek = max(0, position - 1.25)
    result = run('-v', 'info', '-ss', f'{seek:.6f}', '-t', '2.5', '-copyts', '-start_at_zero',
                 '-i', source, '-map', '0:V:0', '-an', '-sn', '-dn', '-vf', 'showinfo=checksum=0',
                 '-fps_mode:v', 'passthrough', '-f', 'null', '-')
    if result.returncode:
        fail(result, '无法核对截取时间附近的视频帧。')
    details = result.stderr.decode('utf-8', 'replace')
    unit = re.search(r'config in time_base:\s*(\d+)/(\d+)', details)
    if unit is None:
        return []
    scale = int(unit[1]) / int(unit[2])
    return [int(value) * scale for value in re.findall(r'\bn:\s*\d+\s+pts:\s*(-?\d+)', details)]


def export(source, start, end, work, artist, output=DEFAULT_OUTPUT, audio=True):
    source = Path(source).resolve(strict=True)
    info = media_info(source)
    if not 0 <= start < end <= info.duration + .002:
        raise ValueError('请选择正片范围内、至少一帧的起止时间。')
    work, artist = file_part(work), file_part(artist)
    head = nearby_frame_times(source, start)
    tail = head if end - start <= .8 else nearby_frame_times(source, end)
    if not head:
        raise ValueError('开始时间附近没有可解码的视频帧。')
    first_frame = min(head, key=lambda time: abs(time - start))
    # The end boundary is exclusive. Include the final source frame when the
    # requested endpoint is the file end and there is no following boundary.
    cut_end = min(tail, key=lambda time: abs(time - end)) if tail and end < info.duration - .005 else end
    if cut_end <= first_frame:
        raise ValueError('起止时间落在同一帧上，请把结束时间延后。')
    folder = Path(output).expanduser().resolve() / work / artist
    folder.mkdir(parents=True, exist_ok=True)
    label = f'作品 {work}，原画 {artist} [{seconds(start).replace(":", "-")}]'
    temporary = folder / f'.anime-card-{uuid.uuid4().hex}.mp4'
    sound = ['-map', '0:a:0?', '-c:a', 'aac', '-b:a', '256k'] if audio else ['-an']
    pixel = 'yuv420p10le' if info.ten_bit else 'yuv420p'
    seek = max(0, first_frame - .000005)
    stop = cut_end - .000005
    if stop <= seek:
        raise ValueError('截取区间太短。')
    try:
        result = run('-v', 'error', '-n', '-ss', f'{seek:.6f}', '-i', source,
                     '-t', f'{stop - seek:.6f}', '-map', '0:V:0', *sound, '-sn', '-dn',
                     '-c:v', 'libx264', '-preset', 'medium', '-crf', '15', '-pix_fmt', pixel,
                     '-fps_mode:v', 'passthrough', '-enc_time_base:v', 'demux',
                     '-movflags', '+faststart', '-map_metadata', '-1', '-map_chapters', '-1', temporary)
        if result.returncode:
            fail(result, 'FFmpeg 导出失败。')
        media_info(temporary)
        serial = 1
        while True:
            suffix = '' if serial == 1 else f' ({serial})'
            target = folder / f'{label}{suffix}.mp4'
            try:
                # Linking avoids exposing a partly written MP4 or replacing an existing clip.
                os.link(temporary, target)
                return target
            except FileExistsError:
                serial += 1
            except OSError:
                # exFAT lacks hard links. A Windows rename still refuses an existing target.
                if os.name != 'nt':
                    raise
                try:
                    temporary.rename(target)
                    return target
                except FileExistsError:
                    serial += 1
    finally:
        temporary.unlink(missing_ok=True)


def still(path, position):
    result = run('-v', 'error', '-ss', f'{position:.6f}', '-i', path,
                 '-map', '0:V:0', '-frames:v', '1', '-vf', PREVIEW_FILTER,
                 '-threads', '1', '-c:v', 'png', '-f', 'image2pipe', 'pipe:1')
    if not result.stdout:
        fail(result, '无法预览这个时间点。')
    return result.stdout


def preview_strip(path, start, end, count):
    span = end - start
    result = run('-v', 'error', '-filter_threads', '1', '-ss', f'{start:.6f}', '-t', f'{span:.6f}',
                 '-i', path, '-map', '0:V:0', '-an', '-sn', '-frames:v', count, '-vf',
                 f'fps={count}/{span:.6f}:start_time=0:round=up,{PREVIEW_FILTER}',
                 '-threads', '1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', 'pipe:1')
    if result.returncode or len(result.stdout) != count * PREVIEW_WIDTH * PREVIEW_HEIGHT * 3:
        fail(result, '未能生成拖动预览的缩略帧。')
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description='用参考视频定位正片画面并导出。')
    parser.add_argument('source')
    parser.add_argument('reference', nargs='?')
    parser.add_argument('--work')
    parser.add_argument('--artist')
    parser.add_argument('--output', type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument('--cache', type=Path, default=DEFAULT_CACHE)
    parser.add_argument('--export', action='store_true', help='相似度高且位置唯一时导出')
    parser.add_argument('--mute', action='store_true')
    parser.add_argument('--range', nargs=2, metavar=('START', 'END'), help='手动指定正片起止时间并导出')
    args = parser.parse_args()
    if (args.export or args.range) and not (args.work and args.artist):
        parser.error('导出需要 --work 和 --artist。')
    if not (args.reference or args.range):
        parser.error('请提供参考片段路径或帖子链接。')
    with tempfile.TemporaryDirectory(prefix='AnimeCardFinder-') as temporary:
        if args.range:
            start, end = map(parse_time, args.range)
            print(export(args.source, start, end, args.work, args.artist, args.output, not args.mute))
            return
        ref = reference_file(args.reference, temporary)
        matches = locate(args.source, ref, args.cache)
        state = confidence(matches)
        print(json.dumps({'status': state, 'candidates': [asdict(match) for match in matches]},
                         ensure_ascii=False, indent=2))
        if args.export and state == '相似度高':
            best = matches[0]
            print(export(args.source, best.start, best.end, args.work, args.artist, args.output, not args.mute))


if __name__ == '__main__':
    main()
