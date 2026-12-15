"""Exercise the local model, composition and old saved postcards."""
from io import BytesIO
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops

import card_cutout
import greetings
import studio_render as art


class Postcards(unittest.TestCase):
    def test_isolate_cat_and_person(self):
        for atlas in ("cards2", "cards1"):
            with self.subTest(atlas=atlas):
                photo = art.tile(atlas, 2)
                subject = card_cutout.cutout(photo)
                self.assertIsNotNone(subject)
                mask = subject.getchannel("A")
                self.assertEqual(mask.getextrema(), (0, 255))
                self.assertGreater(mask.width, 180)
                if atlas == "cards2":
                    # The car and garage are part of the background.
                    self.assertLess(mask.width, photo.width * .6)
                    self.assertGreater(mask.height, photo.height * .4)

    def test_png_keeps_transparent_hole_and_corners_on_custom_background(self):
        img = Image.new("RGBA", (90, 90), "red")
        img.paste((0, 0, 0, 0), (30, 30, 60, 60))
        src, bg = BytesIO(), BytesIO()
        img.save(src, "PNG")
        Image.new("RGB", (320, 320), "white").save(bg, "PNG")
        spec = dict(kind="card", style=4, text="", wish="")
        with patch.object(card_cutout, "_predict") as model:
            out = Image.open(BytesIO(art.render(spec, src.getvalue(), bg.getvalue())))
            model.assert_not_called()
        self.assertGreater(out.getpixel((540, 500))[1], 230)
        self.assertLess(out.getpixel((300, 265))[1], 25)
        self.assertGreater(out.getpixel((540, 100))[1], 230)

    def test_fallback_without_circle_and_no_inference_for_background(self):
        bg = Image.new("RGB", (1080, 1080), "white")
        with patch.object(card_cutout, "_predict", return_value=None) as model, \
                patch.object(art, "_portrait", side_effect=AssertionError):
            same = art.card("", "", None, 1, bg)
            model.assert_not_called()
            self.assertIsNone(ImageChops.difference(same, bg).getbbox())
            result = art.card("", "", Image.new("RGB", (240, 300), "red"), 1, bg)
            self.assertEqual(result.getpixel((540, 500)), (255, 0, 0))
            self.assertEqual(result.getpixel((0, 0)), (255, 255, 255))

    def test_old_wish_and_all_presets(self):
        unique = set()
        for index, (name, title, _) in enumerate(greetings.CARDS):
            options = greetings.WISHES[name]
            self.assertEqual(len(set(options)), 6)
            self.assertFalse(unique.intersection(options))
            unique.update(options)
            spec = dict(preset=index, text=title, wish="Так вот кто у нас в соседях", photo="file")
            cycle = []
            for _ in range(7):
                greetings.next_wish(spec)
                cycle.append(spec["wish"])
            self.assertEqual(set(cycle[:6]), set(options))
            self.assertNotEqual(cycle[5], cycle[6])
            self.assertEqual((spec["photo"], spec["text"]), ("file", title))
