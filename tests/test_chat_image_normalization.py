import asyncio
import random
import threading
import time
import unittest
from io import BytesIO
from unittest.mock import patch

from PIL import Image

from ournotes_bot.domain.chat_images import Attachment, ImageError, parse_attachments
from ournotes_bot.sources.chat_images import ImageLoader, decode_image


URL = 'https://multimedia.nt.qq.com.cn/download?fileid=fixture'


def encode(image, fmt='PNG', **options):
    buf = BytesIO()
    image.save(buf, fmt, **options)
    return buf.getvalue()


def decode(data, mime='image/png'):
    return decode_image(Attachment('a', URL, mime, size=len(data)), data, mime)


class ChatImageNormalizationTests(unittest.TestCase):
    def test_small_images_keep_resolution_and_transparent_pixels_are_composited(self):
        for fmt, side in [('PNG', 1), ('WEBP', 16)]:
            data = encode(Image.new('RGB', (side, side), 'green'), fmt)
            self.assertEqual(decode(data, 'image/' + fmt.lower()).data, data)
        source = Image.new('RGBA', (32, 32), (255, 0, 0, 0))
        source.putpixel((4, 4), (0, 0, 255, 255))
        with Image.open(BytesIO(decode(encode(source)).data)) as result:
            self.assertEqual(result.mode, 'RGB')
            self.assertEqual(result.getpixel((0, 0)), (192, 192, 192))
            self.assertEqual(result.getpixel((4, 4)), (0, 0, 255))

    def test_gif_is_a_single_static_first_frame(self):
        first = Image.new('RGB', (64, 64), 'red')
        data = encode(first, 'GIF', save_all=True, append_images=[Image.new('RGB', first.size, 'blue')])
        loaded = decode(data, 'image/gif')
        self.assertEqual(loaded.mime, 'image/png')
        with Image.open(BytesIO(loaded.data)) as result:
            self.assertEqual(result.n_frames, 1)
            self.assertEqual(result.getpixel((5, 5)), (255, 0, 0))

    def test_exif_rotation_is_applied_once_after_source_validation(self):
        source = Image.new('RGB', (128, 64), 'white')
        source.paste('black', (0, 0, 64, 64))
        exif = Image.Exif()
        exif[274] = 6
        data = encode(source, 'JPEG', exif=exif)
        original = Attachment('a', URL, 'image/jpeg', len(data), 128, 64)
        loaded = decode_image(original, data, 'image/jpeg')
        self.assertEqual((loaded.width, loaded.height), (64, 128))
        with Image.open(BytesIO(loaded.data)) as result:
            self.assertEqual(result.getexif().get(274, 1), 1)
            self.assertLess(result.getpixel((16, 16))[0], 10)
            self.assertGreater(result.getpixel((16, 100))[0], 245)

    def test_long_screenshot_retains_both_ends(self):
        source = Image.new('RGB', (360, 12000), 'white')
        source.paste('red', (0, 0, 360, 50))
        source.paste('blue', (0, 11950, 360, 12000))
        loaded = decode(encode(source))
        self.assertTrue(8000 <= loaded.height <= 8192)
        self.assertAlmostEqual(loaded.height / loaded.width, 12000 / 360, delta=.1)
        with Image.open(BytesIO(loaded.data)) as result:
            self.assertEqual(result.getpixel((5, 5)), (255, 0, 0))
            self.assertEqual(result.getpixel((5, loaded.height - 5)), (0, 0, 255))

    def test_high_resolution_and_source_limits_apply_without_metadata(self):
        data = encode(Image.new('L', (5000, 5000)), 'JPEG')
        loaded = decode(data, 'image/jpeg')
        self.assertEqual((loaded.width, loaded.height), (2000, 2000))
        for size in [(5001, 5000), (16385, 1)]:
            with self.subTest(size=size), self.assertRaisesRegex(ImageError, 'image_too_large'):
                decode(encode(Image.new('1', size)))
        self.assertEqual(decode(encode(Image.new('RGB', (1, 16384)))).height, 8192)

    def test_large_noisy_png_fits_one_third_of_the_model_byte_budget(self):
        source = Image.frombytes('RGB', (1536, 1536), random.Random(123).randbytes(1536 * 1536 * 3))
        data = encode(source, compress_level=0)
        self.assertGreater(len(data), 6 * 1024 * 1024)
        loaded = decode(data)
        self.assertLessEqual(len(loaded.data), 4 * 1024 * 1024)
        self.assertEqual(loaded.mime, 'image/jpeg')
        with Image.open(BytesIO(loaded.data)) as result:
            result.load()
            self.assertEqual(result.size, source.size)

    def test_source_budget_mime_and_truncation(self):
        pair = [Attachment(name, URL, 'image/png', size=12 * 1024 * 1024) for name in ('a', 'b')]
        self.assertEqual(len(parse_attachments(pair)), 2)
        with self.assertRaisesRegex(ImageError, 'image_too_large'):
            parse_attachments([*pair, Attachment('c', URL, 'image/png', size=1)])
        data = encode(Image.new('RGB', (128, 128)))
        with self.assertRaisesRegex(ImageError, 'image_type_mismatch'):
            decode_image(Attachment('a', URL, 'image/png'), data, 'application/octet-stream')
        with self.assertRaisesRegex(ImageError, 'image_invalid_content'):
            decode(data[:-24])


class ChatImageWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_decoder_stays_bounded_until_worker_drains(self):
        loop = asyncio.get_running_loop()
        started, release = asyncio.Event(), threading.Event()

        def slow(*args):
            loop.call_soon_threadsafe(started.set)
            release.wait(5)
            return decode_image(*args)

        loader = ImageLoader()
        args = Attachment('a', URL, 'image/png'), encode(Image.new('RGB', (8, 8))), 'image/png'
        with patch('ournotes_bot.sources.chat_images.decode_image', side_effect=slow) as decode_mock:
            task = asyncio.create_task(loader._decode(*args, time.monotonic() + 5))
            try:
                await asyncio.wait_for(started.wait(), 2)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                with self.assertRaises(asyncio.TimeoutError):
                    await loader._decode(*args, time.monotonic() + .05)
                self.assertEqual(decode_mock.call_count, 1)
            finally:
                release.set()
        result = await loader._decode(*args, time.monotonic() + 2)
        self.assertEqual(result.data, args[1])
