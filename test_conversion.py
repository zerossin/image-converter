"""Tiny, offline release checks. Never import the app with an operator's settings."""
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image


def sample(fmt, label, color='red'):
    buf = io.BytesIO()
    with Image.new('RGB', (6, 3), color) as image:
        image.save(buf, format=fmt)
    buf.seek(0)
    return buf, label


class Conversion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if 'IMAGE_CONVERTER_SECRET_KEY_FILE' in os.environ:
            raise RuntimeError('Run only in an empty fixture environment')
        with TemporaryDirectory() as folder:
            marker = Path(folder) / 'fixture'
            marker.write_text('isolated-application-test-' * 2)
            with patch.dict(os.environ, IMAGE_CONVERTER_SECRET_KEY_FILE=str(marker)):
                from app import app
        app.testing = True
        cls.app = app

    def setUp(self):
        self.client = self.app.test_client()

    def submit(self, files, direction='image_conversion', **options):
        response = self.client.post('/', data=dict(files=files, convert_direction=direction, **options),
                                    headers={'X-Conversion-Check': 'a' * 32})
        self.assertTrue(response.cache_control.no_store)
        self.assertTrue(response.cache_control.private)
        self.assertEqual(response.headers['X-Content-Type-Options'], 'nosniff')
        return response

    def test_original_format(self):
        for fmt, ext in [('JPEG', 'jpg'), ('PNG', 'png'), ('BMP','bmp'), ('TIFF','tiff'),
                         ('GIF','gif'), ('WEBP','webp')]:
            with self.subTest(fmt=fmt):
                result = self.submit([sample(fmt, 'first.' + ext)], width='4')
                self.assertEqual(result.status_code, 200)
                self.assertIn('first.' + ext, result.headers['Content-Disposition'])
                with Image.open(io.BytesIO(result.data)) as out:
                    self.assertEqual((out.format, out.size), (fmt, (4, 2)))
                    out.load()

    def test_distinct_archive_members(self):
        files = [sample('BMP','합계.bmp'), sample('PNG','합계.png','blue'),
                 sample('PNG','합계 (2).png','green'), sample('BMP','합계.bmp','white')]
        result = self.submit(files, convert_to='png', height='2')
        self.assertEqual(result.status_code, 200)
        self.assertRegex(result.headers['X-Conversion-Result'], r'^[a-f0-9]{64}$')
        with zipfile.ZipFile(io.BytesIO(result.data)) as z:
            self.assertEqual(len(z.namelist()), 4)
            self.assertEqual(len(set(z.namelist())), 4)
            self.assertEqual(z.namelist()[0], '합계.png')
            for item, rgb in zip(z.namelist(), [(255,0,0),(0,0,255),(0,128,0),(255,255,255)]):
                with Image.open(io.BytesIO(z.read(item))) as page:
                    self.assertEqual(page.size, (4,2))
                    self.assertEqual(page.getpixel((0,0)), rgb)

    def test_small_limits_and_failures(self):
        for fields in [dict(width='0'),dict(height='-1'),dict(convert_to='unsupported'),
                       dict(width='50000',height='50000')]:
            with patch.object(Image.Image, 'resize', side_effect=AssertionError) as resize:
                result = self.submit([sample('PNG','fixture.png')], **fields)
                self.assertEqual(result.status_code,302)
                resize.assert_not_called()
        with patch('app.MAX_PIXELS', 20):
            for mode in ('image_conversion','image_to_pdf'):
                response = self.submit([sample('PNG','a.png'),sample('PNG','b.png')], mode)
                self.assertEqual(response.status_code,302)
                self.assertNotIn('X-Conversion-Result',response.headers)
        for mode in ('image_conversion','image_to_pdf'):
            result = self.submit([sample('PNG','ok.png'),(io.BytesIO(b'bad'),'private-fixture.png')],mode)
            self.assertEqual(result.status_code,302)
            with self.client.session_transaction() as state:
                messages = repr(state.get('_flashes'))
                self.assertNotIn('private-fixture', messages)
                self.assertNotIn('SpooledTemporaryFile', messages)

    def make_pdf(self):
        result = self.submit([sample('PNG','first.png'),sample('BMP','second.bmp','blue')], 'image_to_pdf')
        self.assertEqual((result.status_code, result.mimetype), (200, 'application/pdf'))
        self.assertTrue(result.data.startswith(b'%PDF-'))
        return result.data

    def test_pdf(self):
        self.make_pdf()

    def test_poppler_round_trip(self):
        response = self.submit([(io.BytesIO(self.make_pdf()), 'test.pdf')], 'pdf_to_image', convert_to='png')
        self.assertEqual(response.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(response.data)) as pages:
            self.assertEqual(pages.namelist(), ['test_page_1.png', 'test_page_2.png'])
            for i, name in enumerate(pages.namelist()):
                with Image.open(io.BytesIO(pages.read(name))) as image:
                    r, _, b = image.convert('RGB').getpixel((image.width//2, image.height//2))
                    self.assertGreater((r-b) if not i else (b-r), 100)


if __name__ == '__main__':
    unittest.main()
