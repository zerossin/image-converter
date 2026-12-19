from flask import Flask, render_template, request, send_file, redirect, url_for, flash
from PIL import Image
import os
import io
import zipfile
import re
from pdf2image import convert_from_bytes

app = Flask(__name__)
secret_key_file = os.environ.get('IMAGE_CONVERTER_SECRET_KEY_FILE')
if not secret_key_file:
    raise RuntimeError('IMAGE_CONVERTER_SECRET_KEY_FILE is required')
with open(secret_key_file, encoding='utf-8') as secret_file:
    app.secret_key = secret_file.read().strip()
if len(app.secret_key) < 32:
    raise RuntimeError('Image converter session key is too short')
app.config.update(SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
                  SESSION_COOKIE_SAMESITE='Lax')
app.config['UPLOAD_FOLDER'] = 'uploads'
app.config['ALLOWED_EXTENSIONS'] = {'png', 'jpg', 'jpeg', 'gif', 'bmp', 'tiff', 'webp', 'pdf'}
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 최대 파일 크기: 16MB

if not os.path.exists(app.config['UPLOAD_FOLDER']):
    os.makedirs(app.config['UPLOAD_FOLDER'])

# Single-worker F1 origin. No session data, stable host ID or additional route.
_conversion_instance = os.urandom(32)


@app.after_request
def private_download(response):
    if request.method == 'POST':
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


def checked_zip(response):
    challenge = request.headers.get('X-Conversion-Check', '')
    if re.fullmatch(r'[0-9a-f]{32}', challenge):
        import hmac
        response.headers['X-Conversion-Result'] = hmac.digest(
            _conversion_instance, challenge.encode('ascii'), 'sha256').hex()
    return response


# 허용된 파일 확장자 확인
def allowed_file(filename):
    return '.' in filename and \
        filename.rsplit('.', 1)[1].lower() in app.config['ALLOWED_EXTENSIONS']

# 안전한 파일 이름 생성 (비ASCII 문자 허용)
def safe_filename(filename):
    # NULL 바이트 제거
    filename = filename.replace('\x00', '')
    # 경로 구분자 제거
    filename = filename.replace('/', '').replace('\\', '')
    # 제어 문자 제거
    filename = re.sub(r'[\x00-\x1f\x7f-\x9f]', '', filename)
    return filename.replace(':', '_')

# 확장자에 따른 MIME 타입 매핑
MIMETYPES = {
    'jpg': 'image/jpeg',
    'jpeg': 'image/jpeg',
    'png': 'image/png',
    'gif': 'image/gif',
    'bmp': 'image/bmp',
    'tiff': 'image/tiff',
    'webp': 'image/webp',
    'pdf': 'application/pdf',
}

# Bound decoded raster work separately from the compressed upload limit.
MAX_PIXELS = 24 * 1024 * 1024
RASTER_FORMATS = ('JPEG', 'PNG', 'GIF', 'BMP', 'TIFF', 'WEBP')


def check_size(size, remaining):
    w, h = size
    if min(w, h) < 1 or w * h > remaining:
        raise ValueError('Image size outside the processing budget')
    return w * h


def output_size(size, width, height):
    if not width and not height:
        return size
    for field in (width, height):
        if field and not re.fullmatch(r'[0-9]{1,8}', field):
            raise ValueError('Invalid dimensions')
    w, h = size
    x = int(width) if width else max(1, w * int(height) // h)
    y = int(height) if height else max(1, h * int(width) // w)
    return x, y


def zip_members(processed):
    import unicodedata
    used = set()
    for name, buffer in processed:
        stem, extension = name.rsplit('.', 1)
        base = stem.strip(' .') or 'image'
        candidate = f'{base}.{extension}'
        suffix = 2
        while (key := unicodedata.normalize('NFC', candidate).casefold()) in used:
            candidate = f'{base} ({suffix}).{extension}'
            suffix += 1
        used.add(key)
        yield candidate, buffer


def process_pdf_to_image(file, original_filename, target_format='png'):
    images = []
    ext = target_format or 'png'
    stem = original_filename.rsplit('.', 1)[0]
    pages = convert_from_bytes(file.read())
    try:
        for i, page in enumerate(pages, 1):
            output = io.BytesIO()
            page.save(output, format='JPEG' if ext in ('jpeg', 'jpg') else ext.upper())
            output.seek(0)
            images.append((f'{stem}_page_{i}.{ext}', output))
    finally:
        for page in pages:
            page.close()
    return images


def process_image_conversion(file, original_filename, width, height, convert_to, remaining):
    with Image.open(file.stream, formats=RASTER_FORMATS) as source:
        check_size(source.size, MAX_PIXELS)
        size = output_size(source.size, width, height)
        pixels = check_size(size, remaining)
        # Pillow resize and mode conversion discard the decoder format.
        original = source.format.lower()
        target = convert_to or ('jpg' if original == 'jpeg' else original)
        image = source.resize(size) if size != source.size else source
        if target in ('jpg', 'jpeg', 'bmp') and (
                'A' in image.getbands() or 'transparency' in image.info):
            rgba = image.convert('RGBA')
            image = Image.new('RGB', size, 'white')
            image.paste(rgba, mask=rgba.getchannel('A'))
        elif image.mode == 'P' and target not in ('gif', 'png'):
            image = image.convert('RGB')
        output = io.BytesIO()
        image.save(output, format='JPEG' if target in ('jpg', 'jpeg') else target.upper())
        output.seek(0)
        stem = original_filename.rsplit('.', 1)[0]
        return (f'{stem}.{target}', output), pixels


@app.route('/', methods=['GET', 'POST'])
def upload_files():
    if request.method == 'POST':
        files = request.files.getlist('files')
        width = request.form.get('width')
        height = request.form.get('height')
        convert_to = request.form.get('convert_to', '').lower()
        convert_direction = request.form.get('convert_direction')

        if not files or files[0].filename == '':
            flash('파일을 선택해주세요.')
            return redirect(url_for('upload_files'))

        if (convert_direction not in ('image_conversion', 'image_to_pdf', 'pdf_to_image')
                or any(not f or not allowed_file(f.filename) or
                       f.filename.lower().endswith('.pdf') != (convert_direction == 'pdf_to_image')
                       for f in files)):
            flash('선택한 변환 방향에 맞는 파일만 올려주세요.')
            return redirect(url_for('upload_files'))

        if convert_direction != 'image_to_pdf' and convert_to and convert_to not in (MIMETYPES.keys() - {'pdf'}):
            flash('지원하지 않는 변환 형식입니다.')
            return redirect(url_for('upload_files'))
        processed_files = []
        remaining = MAX_PIXELS

        # Image to PDF는 모든 이미지를 하나로 합치는 로직이므로 별도 처리
        if convert_direction == 'image_to_pdf':
            pil_images = []
            try:
                for file in files:
                    with Image.open(file.stream, formats=RASTER_FORMATS) as img:
                        pixels = check_size(img.size, remaining)
                        pil_images.append(img.convert('RGB'))
                        remaining -= pixels
                pdf_io = io.BytesIO()
                pil_images[0].save(pdf_io, format='PDF', save_all=True, append_images=pil_images[1:])
                pdf_io.seek(0)
                return send_file(pdf_io, mimetype='application/pdf', as_attachment=True,
                                 download_name='converted.pdf')
            except Exception:
                flash('PDF를 생성할 수 없습니다. 이미지 형식과 전체 픽셀 수를 확인해주세요.')
                return redirect(url_for('upload_files'))
            finally:
                for image in pil_images:
                    image.close()

        try:
            for file in files:
                original_filename = safe_filename(file.filename)
                if convert_direction == 'pdf_to_image':
                    processed_files.extend(process_pdf_to_image(file, original_filename, convert_to))
                else:
                    result, pixels = process_image_conversion(
                        file, original_filename, width, height, convert_to, remaining)
                    processed_files.append(result)
                    remaining -= pixels
        except Exception:
            # Do not put submitted names or decoder details into logs or signed cookies.
            flash('변환할 수 없습니다. 파일 형식과 이미지 크기를 확인해주세요.')
            return redirect(url_for('upload_files'))

        if not processed_files:
            flash('변환할 수 있는 페이지가 없습니다.')
            return redirect(url_for('upload_files'))

        # 결과 반환 (단일 파일 또는 ZIP)
        if len(processed_files) == 1:
            filename, file_io = processed_files[0]
            ext = filename.rsplit('.', 1)[1].lower()
            mime = MIMETYPES.get(ext, 'application/octet-stream')
            
            return send_file(
                file_io,
                mimetype=mime,
                as_attachment=True,
                download_name=filename)
        else:
            zip_io = io.BytesIO()
            with zipfile.ZipFile(zip_io, mode='w') as zipf:
                for filename, file_io in zip_members(processed_files):
                    zipf.writestr(filename, file_io.getvalue())
            zip_io.seek(0)
            
            return checked_zip(send_file(
                zip_io,
                mimetype='application/zip',
                as_attachment=True,
                download_name='converted_files.zip'))

    return render_template('index.html')

if __name__ == '__main__':
    app.run(debug=True)
