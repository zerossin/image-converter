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

    def test_mixed_batch_notice_is_private_and_consumed_once(self):
        site = 'https://localhost'
        files = [sample('BMP', 'solid.bmp'), (io.BytesIO(), 'empty-batch.png')]
        result = self.client.post('/', base_url=site, data=dict(
            files=files, convert_direction='image_conversion', convert_to='bmp', width='4'))
        self.assertEqual((result.status_code, result.location), (302, '/'))
        self.assertNotIn('Content-Disposition', result.headers)
        other = self.app.test_client()
        before = other.get('/', base_url=site)
        first = self.client.get('/', base_url=site)
        again = self.client.get('/', base_url=site)
        for page, count in [(before, 0), (first, 1), (again, 0)]:
            self.assertEqual(page.status_code, 200)
            self.assertEqual(page.data.count(b'class="flash-message"'), count)
            self.assertNotIn(b'empty-batch.png', page.data)
            self.assertNotIn(b'solid.bmp', page.data)
        for response in (result, first, before, again, other.head('/', base_url=site)):
            self.assertTrue(response.cache_control.private and response.cache_control.no_store)
            self.assertEqual(response.headers.get('X-Content-Type-Options'), 'nosniff')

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

    def test_pdf_request_budget_precedes_render(self):
        import pdf_pages
        document = self.make_pdf()
        for budget, values, expected in [
                (1, {}, [0]),
                (1000, {'MAX_PAGE_PIXELS': 152}, [0]),
                (1000, {'MAX_PAGES': 3}, [0, 0]),
                (611, {}, [0, 0]),
                (1000, {'MAX_SECONDS': 0}, [0])]:
            with self.subTest(budget=budget, values=values), patch('app.MAX_PIXELS', budget), \
                    patch.multiple(pdf_pages, **({'MAX_PAGES': 64} | values)), \
                    patch.object(pdf_pages, 'poppler', wraps=pdf_pages.poppler) as calls:
                response = self.submit([(io.BytesIO(document), 'one.pdf'), (io.BytesIO(document), 'two.pdf')],
                                       'pdf_to_image')
                self.assertEqual(response.status_code, 302)
                self.assertNotIn('Content-Disposition', response.headers)
                self.assertNotIn('X-Conversion-Result', response.headers)
                self.assertEqual([call.args[1] for call in calls.call_args_list], expected)

    def test_pdf_one_page_at_a_time_and_exact_limit(self):
        import pdf_pages
        document = self.make_pdf()
        # Each 6x3 pt page renders to 17x9 pixels at 200 dpi.
        with patch('app.MAX_PIXELS', 612), patch.object(pdf_pages, 'MAX_PAGES', 4), \
                patch.object(pdf_pages, 'poppler', wraps=pdf_pages.poppler) as calls:
            response = self.submit([(io.BytesIO(document), 'a.pdf'), (io.BytesIO(document), 'a.pdf')],
                                   'pdf_to_image', convert_to='jpg')
        self.assertEqual(response.status_code, 200)
        self.assertEqual([call.args[1] for call in calls.call_args_list], [0, 0, 1, 2, 1, 2])
        with zipfile.ZipFile(io.BytesIO(response.data)) as z:
            self.assertEqual(z.namelist(), ['a_page_1.jpg', 'a_page_2.jpg', 'a_page_1 (2).jpg', 'a_page_2 (2).jpg'])
            for name in z.namelist():
                with Image.open(io.BytesIO(z.read(name))) as page:
                    self.assertEqual((page.size, page.format), ((17, 9), 'JPEG'))

    def test_pdf_render_failure_is_atomic(self):
        import pdf_pages
        import subprocess
        document = self.make_pdf()
        real = pdf_pages.poppler
        def fail_second(stream, index, deadline):
            if index == 2:
                raise subprocess.TimeoutExpired('pdftoppm', 1)
            return real(stream, index, deadline)
        with patch.object(pdf_pages, 'poppler', side_effect=fail_second) as calls:
            response = self.submit([(io.BytesIO(document), 'synthetic-private.pdf')], 'pdf_to_image')
        self.assertEqual([call.args[1] for call in calls.call_args_list], [0, 1, 2])
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('Content-Disposition', response.headers)
        self.assertNotIn('X-Conversion-Result', response.headers)
        with self.client.session_transaction() as state:
            self.assertNotIn('synthetic-private', repr(state.get('_flashes')))

    def test_pdf_single_page_and_actual_size_check(self):
        document = self.submit([sample('PNG', 'input.png')], 'image_to_pdf').data
        result = self.submit([(io.BytesIO(document), 'sample.pdf')], 'pdf_to_image')
        self.assertEqual((result.status_code, result.mimetype), (200, 'image/png'))
        self.assertIn('sample_page_1.png', result.headers['Content-Disposition'])
        with patch('pdf_pages.preflight', return_value=(1, 1)), patch('app.MAX_PIXELS', 1), \
                patch.object(Image.Image, 'save', side_effect=AssertionError) as save:
            result = self.submit([(io.BytesIO(document), 'sample.pdf')], 'pdf_to_image')
            self.assertEqual(result.status_code, 302)
            save.assert_not_called()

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
