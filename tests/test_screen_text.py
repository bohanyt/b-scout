"""Synthetic frames only. The fake reader decodes marks drawn on the frame, so no model is needed."""
import unittest

import numpy as np

from bscout.screen_text import Scanner, same

FPS = 30


def mark(frame, code, x=320, y=160):
    """Draw `code` as eight white or gray blocks that `read` can decode."""
    for i in range(8):
        frame[y:y + 16, x + i * 16:x + i * 16 + 12] = 250 if code >> i & 1 else 150


def read(image):
    gray, found = image[:, :, 0], []
    ys, xs = np.nonzero(gray >= 140)
    seen = set()
    for y, x in zip(ys.tolist(), xs.tolist()):
        if (y // 32, ) in seen or y + 16 > gray.shape[0] or x + 124 > gray.shape[1]:
            continue
        seen.add((y // 32, ))
        code = sum(1 << i for i in range(8) if gray[y + 8, x + i * 16 + 6] > 200)
        found.append((f"code {code}", (x, y, x + 124, y + 16), 1.0))
    return found


def scan(draw, n, **options):
    scanner = Scanner(read, **options)

    def frames():
        for i in range(n):
            f = np.full((360, 640), 20, np.uint8)
            draw(f, i)
            yield round(i / FPS, 3), f, lambda f=f: np.dstack([f] * 3)

    return [(t.text, round(t.start * FPS), round(t.end * FPS)) for t in scanner.texts(frames())], scanner


class ScreenText(unittest.TestCase):
    def test_short_text_is_found_with_exact_frames(self):
        for length in (1, 3, 5):
            with self.subTest(length=length):
                found, _ = scan(lambda f, i: 40 <= i < 40 + length and mark(f, 77), 90)
                self.assertEqual(found, [("code 77", 40, 40 + length)])

    def test_new_text_in_the_same_place_and_reopened_text_are_separate(self):
        def draw(f, i):
            if 10 <= i < 20 or 40 <= i < 50:
                mark(f, 5)
            if 20 <= i < 30:
                mark(f, 6)

        found, _ = scan(draw, 60)
        self.assertEqual(found, [("code 5", 10, 20), ("code 6", 20, 30), ("code 5", 40, 50)])

    def test_still_text_survives_motion_elsewhere_and_motion_is_not_read_every_frame(self):
        def draw(f, i):
            mark(f, 9, y=32)
            x = 20 + i * 6 % 500
            f[300:340, x:x + 40] = 120

        found, scanner = scan(draw, 120)
        self.assertEqual(found, [("code 9", 0, 119)])
        self.assertLess(scanner.count["ocr"], 60)

    def test_min_show_skips_brief_text_only(self):
        def draw(f, i):
            if 10 <= i < 13:
                mark(f, 5)
            if 20 <= i < 65:
                mark(f, 6)

        found, _ = scan(draw, 90, min_show=1)
        self.assertEqual(found, [("code 6", 20, 65)])

    def test_min_show_reads_a_still_part_next_to_constant_motion(self):
        def draw(f, i):
            f[300:340, 20 + i * 6 % 500:60 + i * 6 % 500] = 120
            if 20 <= i < 80:
                mark(f, 6, y=32)

        found, scanner = scan(draw, 120, min_show=1)
        self.assertEqual([t[:2] for t in found], [("code 6", 20)])
        self.assertLess(scanner.count["ocr"], 12)

    def test_still_video_is_read_once(self):
        found, scanner = scan(lambda f, i: mark(f, 3), 300)
        self.assertEqual((len(found), scanner.count["ocr"]), (1, 1))

    def test_numbers_must_match_exactly(self):
        self.assertTrue(same("Purchase order", "Purchase 0rder".replace("0", "o")))
        self.assertTrue(same("Meeting agenda", "Meeting agend"))
        self.assertFalse(same("SKU 114-A", "SKU 115-A"))


if __name__ == "__main__":
    unittest.main()
