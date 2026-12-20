"""Synthetic CPU-only checks. No models, saved frames or inference required."""
import unittest

import numpy as np

from afterimage import portrait_motion as motion

try:
    import cv2 as cv
except ImportError:
    cv = None


def box(x, y=48):
    return np.array([x, y, x+64, y+76]) / [320, 192, 320, 192]


def frame(*heads, background=44):
    image = np.full((192, 320, 3), background, np.uint8)
    for x, patch in heads:
        image[48:124, x:x+64] = patch
    return image


class InputTests(unittest.TestCase):
    def test_invalid_pairs_do_not_enter_opencv(self):
        image = frame()
        valid = [box(80)]
        for elapsed in (0, -1, 2.1, np.inf, np.nan, None, True, "1"):
            self.assertEqual(motion.links(None, image, image, valid, valid, elapsed), [])
            self.assertIsNone(motion.project(None, image, image, valid[0], elapsed))
        for bad in (None, image[:0], image[:12], image[:, :-1], image[..., 0], image.astype(float)):
            self.assertEqual(motion.links(None, image, bad, valid, valid, 1), [])
            self.assertIsNone(motion.project(None, bad, image, valid[0], 1))
        for bad in (None, (), np.empty((0, 4)), box(80), [[1, 2]], [[np.nan]*4], [["0"]*4],
                    [[.6, .2, .3, .4]], [[0, 0, np.inf, 1]], [[0, -.1, .4, .4]]):
            self.assertEqual(motion.links(None, image, image, valid, bad, 1), [])
            self.assertEqual(motion.links(None, image, image, bad, valid, 1), [])
        self.assertIsNone(motion.project(None, image, image, [0, 0, 0, 0], 1))


@unittest.skipUnless(cv, "OpenCV is optional")
class MotionTests(unittest.TestCase):
    def test_cut_veto_differs_from_empty_evidence_on_an_unchanged_scene(self):
        a = frame()
        boxes = [box(80)]
        self.assertIsNone(motion.evidence(cv, a, frame(background=200), boxes, boxes, 1))
        self.assertEqual(motion.evidence(cv, a, a, boxes, boxes, 1), ([], []))

    def setUp(self):
        rng = np.random.default_rng(81)
        self.head, self.other = [cv.resize(rng.integers(20, 210, (19, 16, 3), dtype=np.uint8),
                                           (64, 76)) for _ in range(2)]
        self.a = frame((80, self.head))
        self.left = box(80)

    def assertRejected(self, after):
        self.assertEqual(motion.links(cv, self.a, after, [self.left], [self.left], .4), [])
        self.assertIsNone(motion.project(cv, self.a, after, self.left, .4))

    def test_exposure_translation_reverse_and_duration(self):
        after = frame((100, self.head)) + 27
        original = after.copy()
        for a, b, left, right in ((self.a, after, self.left, box(100)),
                                  (after, self.a, box(100), self.left)):
            predicted, score = motion.project(cv, a, b, left, 1.5)
            self.assertIsInstance(predicted, tuple)
            np.testing.assert_allclose(predicted, right, atol=.005)
            self.assertTrue(0 < score <= 1)
            short, = motion.links(cv, a, b, [left], [right], .2)
            long, = motion.links(cv, a, b, [left], [right], 1.5)
            self.assertEqual(short[:2], (0, 0))
            self.assertTrue(0 < long[2] < short[2] <= 1)
        np.testing.assert_array_equal(after, original)

    def test_partial_turn_exposes_new_texture(self):
        # Foreshorten the original patch and reveal a previously hidden side.
        turned = self.other.copy()
        turned[:, :56] = cv.resize(self.head, (56, 76))
        after = frame((92, turned))
        for factor in (1, 3):
            size = (320*factor, 192*factor)
            a, b = cv.resize(self.a, size), cv.resize(after, size)
            link, = motion.links(cv, a, b, [self.left], [box(92)], .6)
            self.assertEqual(link[:2], (0, 0))
            self.assertTrue(0 < link[2] <= 1)

    def test_rotation_and_partial_occlusion_with_missing_detection(self):
        rotation = cv.getRotationMatrix2D((32, 38), 5, 1.03)
        turned = cv.warpAffine(self.head, rotation, (64, 76), borderMode=cv.BORDER_REFLECT)
        visible = frame((92, turned))
        clear, = motion.links(cv, self.a, visible, [self.left], [box(92)], .6)
        turned[:, :16] = 54
        obscured = frame((92, turned))
        self.assertEqual(motion.links(cv, self.a, obscured, [self.left], [], .6), [])
        predicted, score = motion.project(cv, self.a, obscured, self.left, .6)
        np.testing.assert_allclose(predicted, box(92), atol=.01)
        self.assertLess(score, clear[2])
        self.assertRejected(frame())
        covered = self.head.copy()
        covered[:, :50] = 54
        self.assertRejected(frame((80, covered)))

    def test_replacement_cut_and_untextured_regions(self):
        self.assertRejected(frame((80, self.other)))
        self.assertRejected(frame((80, self.head), background=(210, 60, 90)))
        self.assertRejected(frame((80, self.head), background=180))
        self.assertIsNone(motion.project(cv, frame(), frame(), self.left, 1))
        self.assertIsNone(motion.project(cv, self.a, self.a, [.3, .3, .32, .32], 1))

    def test_unique_reordered_indices_and_ambiguity_in_either_direction(self):
        a = frame((64, self.head), (200, self.other))
        b = frame((74, self.head), (192, self.other))
        left = np.array([box(64), [0]*4, box(200)], dtype=np.float32)
        right = np.array([box(192), box(74)], dtype=np.float32)
        links = motion.links(cv, a, b, left, right, .5)
        self.assertEqual([(i, j) for i, j, _ in links], [(0, 1), (2, 0)])
        self.assertEqual(motion.links(cv, a, b, [box(64)], [box(74), box(85)], .5), [])
        self.assertEqual(motion.links(cv, b, a, [box(74), box(85)], [box(64)], .5), [])
        self.assertEqual(motion.links(cv, a, b, [box(64)]*2, [box(74)], .5), [])

    def test_crossing_cannot_link_by_position_alone(self):
        a = frame((68, self.head), (156, self.other))
        b = frame((68, self.other), (156, self.head))
        boxes = [box(68), box(156)]
        self.assertEqual(motion.links(cv, a, b, boxes, boxes, .5), [])
