"""What text was on screen, and when.

Every decoded frame gets a cheap change check. OCR only runs on the parts that changed.

    bscout video.mp4 out.jsonl                 every text, even if shown for one frame
    bscout video.mp4 out.jsonl --min-show 5    meetings and slides: much less OCR
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher

import av
import cv2
import numpy as np

TILE = 16
PIXEL_DELTA = 24  # Luma change that counts. Compression noise stays below it.
TILE_PIXELS = 6  # Changed pixels per 16x16 tile. A single thin letter is enough.
MOTION_RUN = 5  # After this many changing frames in a row it is motion (scrolling, video).
MOTION_GAP = 0.25  # Seconds between OCR runs during motion.
MARGIN = 24  # Pixels around a changed part, so OCR sees whole words.

Box = tuple[int, int, int, int]
Reader = Callable[[np.ndarray], list[tuple[str, Box, float]]]


@dataclass
class Text:
    text: str
    start: float
    end: float
    box: Box
    score: float


def rapidocr_reader() -> Reader:
    from rapidocr import RapidOCR

    # The default enlarges every small crop to 736 pixels, which is slow and not needed for screens.
    engine = RapidOCR(params={"Global.log_level": "error", "Det.limit_type": "max", "Det.limit_side_len": 2560})

    def read(image: np.ndarray) -> list[tuple[str, Box, float]]:
        r = engine(image)
        if r.boxes is None:
            return []
        return [
            (t, (int(b[:, 0].min()), int(b[:, 1].min()), int(b[:, 0].max()), int(b[:, 1].max())), float(s))
            for t, b, s in zip(r.txts, np.asarray(r.boxes), r.scores)
        ]

    return read


def changed_tiles(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """True for every tile whose luma differs between two frames."""
    diff = (cv2.absdiff(a, b) > PIXEL_DELTA).astype(np.uint8)
    h, w = diff.shape
    diff = np.pad(diff, ((0, -h % TILE), (0, -w % TILE)))
    # INTER_AREA averages each tile, which is much faster than reshaping in numpy.
    mean = cv2.resize(diff * 255, (diff.shape[1] // TILE, diff.shape[0] // TILE), interpolation=cv2.INTER_AREA)
    return mean >= max(1, round(255 * TILE_PIXELS / TILE**2))


def parts(tiles: np.ndarray, shape: tuple[int, int]) -> list[Box]:
    """Bounding boxes of nearby changed tiles, with a margin. Overlapping boxes are joined."""
    joined = cv2.dilate(tiles.astype(np.uint8), np.ones((3, 7), np.uint8))
    stats = cv2.connectedComponentsWithStats(joined)[2][1:]
    h, w = shape
    boxes = [
        (max(0, x * TILE - MARGIN), max(0, y * TILE - MARGIN),
         min(w, (x + bw) * TILE + MARGIN), min(h, (y + bh) * TILE + MARGIN))
        for x, y, bw, bh, _ in stats.tolist()
    ]
    merged: list[Box] = []
    while boxes:
        box = boxes.pop()
        hit = next((o for o in boxes if overlap(box, o) > 0), None)
        if hit is None:
            merged.append(box)
        else:
            boxes.remove(hit)
            boxes.append((min(box[0], hit[0]), min(box[1], hit[1]), max(box[2], hit[2]), max(box[3], hit[3])))
    return merged


def tiles_of(box: Box) -> tuple[slice, slice]:
    return np.s_[box[1] // TILE : -(-box[3] // TILE), box[0] // TILE : -(-box[2] // TILE)]


def overlap(a: Box, b: Box) -> float:
    """Shared area as a fraction of the smaller box."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / max(1, min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])))


def same(a: str, b: str) -> bool:
    a, b = ("".join(t.lower().split()) for t in (a, b))
    # Codes and amounts must match exactly: "SKU 114" and "SKU 115" are different.
    if [c for c in a if c.isdigit()] != [c for c in b if c.isdigit()]:
        return False
    return a == b or SequenceMatcher(None, a, b).ratio() >= 0.85


class Scanner:
    """Feed frames in order. `texts` yields each text once it has disappeared or changed."""

    def __init__(self, read: Reader, min_show: float = 0):
        self.read = read
        self.min_show = min_show  # Only read parts that stay still this long.
        self.live: list[Text] = []
        self.known: np.ndarray | None = None  # Luma as of the last OCR.
        self.count: Counter[str] = Counter()

    def look(self, image: np.ndarray, luma: np.ndarray, t: float) -> Iterator[Text]:
        """OCR what differs from the last look. The state started at `t`."""
        if self.known is None:
            areas = [(0, 0, luma.shape[1], luma.shape[0])]
        else:
            areas = parts(changed_tiles(self.known, luma), luma.shape)
        self.known = luma
        yield from self.read_areas(image, areas, lambda _: t)

    def read_areas(self, image: np.ndarray, areas: list[Box], since: Callable[[Box], float | None]) -> Iterator[Text]:
        """`since` tells when a box took its current look, or None while it is still changing."""
        for x0, y0, x1, y1 in areas:
            # Include known text that sticks out, so a changed digit is read with its whole line.
            while True:
                cut = [o.box for o in self.live if overlap(o.box, (x0, y0, x1, y1)) > 0]
                grown = [min(v) if i < 2 else max(v) for i, v in enumerate(zip((x0, y0, x1, y1), *cut))]
                if grown == [x0, y0, x1, y1]:
                    break
                x0, y0, x1, y1 = grown
            area = (x0, y0, x1, y1)
            self.count["ocr"] += 1
            found = []
            for text, b, score in self.read(image[y0:y1, x0:x1]):
                box = (b[0] + x0, b[1] + y0, b[2] + x0, b[3] + y0)
                t = since(box)
                if text.strip() and t is not None:
                    found.append(Text(text, t, t, box, round(score, 3)))
            for old in [o for o in self.live if overlap(o.box, area) > 0]:
                t = since(old.box)
                match = next((n for n in found if overlap(n.box, old.box) > 0.5 and same(n.text, old.text)), None)
                if match:
                    found.remove(match)
                elif t is not None:
                    self.live.remove(old)
                    old.end = t
                    yield old
            self.live += found

    def texts(self, frames: Iterable[tuple[float, np.ndarray, Callable[[], np.ndarray]]]) -> Iterator[Text]:
        """`frames` holds (seconds, luma, function returning the BGR image)."""
        yield from self.settled(frames) if self.min_show else self.every_state(frames)

    def settled(self, frames) -> Iterator[Text]:
        """Read each part of the screen once it has been still for `min_show` seconds."""
        previous = changed = None
        checked = t = 0.0
        for t, luma, image in frames:
            self.count["frames"] += 1
            if previous is None:
                changed = np.full(changed_tiles(luma, luma).shape, t)  # Last change of each tile.
                self.known = np.full_like(luma, 0)
                unread = np.ones(changed.shape, bool)
                checked = t
            else:
                changed[changed_tiles(previous, luma)] = t
            previous = luma
            if t - checked < self.min_show / 2:
                continue
            checked = t
            due = (unread | changed_tiles(self.known, luma)) & (t - changed >= self.min_show)
            if not due.any():
                continue

            def since(box: Box) -> float | None:
                last = float(changed[tiles_of(box)].max(initial=0.0))
                return last if t - last >= self.min_show else None

            areas = parts(due, luma.shape)
            yield from self.read_areas(image(), areas, since)
            unread &= ~due
            keep = cv2.resize(due.astype(np.uint8), None, fx=TILE, fy=TILE, interpolation=cv2.INTER_NEAREST)
            np.copyto(self.known, luma, where=keep[: luma.shape[0], : luma.shape[1]].astype(bool))
        if previous is not None:
            gone = changed_tiles(self.known, previous)
            for text in self.live:
                part = tiles_of(text.box)
                text.end = float(changed[part].max(initial=0.0)) if gone[part].any() else t
                yield text
        self.live = []

    def every_state(self, frames) -> Iterator[Text]:
        """Read every distinct picture, even if it was shown for one frame."""
        state = None  # First frame of the current unchanged picture.
        run, last_look, t = 0, float("-inf"), 0.0
        for t, luma, image in frames:
            self.count["frames"] += 1
            if state is None:
                state = (t, luma, image)
                continue
            if not changed_tiles(state[1], luma).any():
                run = 0
                continue
            # The previous picture is over. During motion only some of them are read.
            if run < MOTION_RUN or state[0] - last_look >= MOTION_GAP:
                last_look = state[0]
                yield from self.look(state[2](), state[1], state[0])
            else:
                self.count["skipped_motion"] += 1
            run += 1
            state = (t, luma, image)
        if state:
            yield from self.look(state[2](), state[1], state[0])
        for text in self.live:
            text.end = t
            yield text
        self.live = []


def video_frames(path: str, start: float = 0, end: float = float("inf")):
    with av.open(path) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        origin = float((stream.start_time or 0) * stream.time_base)
        if start:
            container.seek(int((start + origin) / stream.time_base), stream=stream)
        for frame in container.decode(stream):
            t = round(float(frame.pts * stream.time_base) - origin, 3)
            if t < start:
                continue
            if t >= end:
                return
            plane = frame.planes[0]
            if frame.format.name in ("yuv420p", "yuvj420p", "nv12"):
                luma = np.frombuffer(plane, np.uint8).reshape(-1, plane.line_size)[: frame.height, : frame.width].copy()
            else:
                luma = frame.to_ndarray(format="gray")
            yield t, luma, lambda f=frame: f.to_ndarray(format="bgr24")


def main() -> None:
    p = argparse.ArgumentParser(description="List the text shown in a video, with start and end times.")
    p.add_argument("video")
    p.add_argument("output", help="JSON Lines file")
    p.add_argument("--start", type=float, default=0)
    p.add_argument("--end", type=float, default=float("inf"))
    p.add_argument("--min-show", type=float, default=0, help="only read parts that stay still this many seconds. Faster. Always finds text shown 1.5 times this long")
    a = p.parse_args()
    scanner, began, n = Scanner(rapidocr_reader(), a.min_show), time.time(), 0
    with open(a.output, "x", encoding="utf-8") as out:
        for text in scanner.texts(video_frames(a.video, a.start, a.end)):
            print(json.dumps(asdict(text), ensure_ascii=False), file=out, flush=True)
            n += 1
    print(f"{n} texts, {dict(scanner.count)}, {time.time() - began:.0f} s", file=sys.stderr)


if __name__ == "__main__":
    main()
