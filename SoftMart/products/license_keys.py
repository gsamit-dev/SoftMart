"""Secure utilities for seller supplied software license keys."""

import base64
import csv
import hashlib
import hmac
import io
import secrets
import string
import zipfile
from xml.etree import ElementTree

from django.conf import settings


class LicenseKeyError(ValueError):
    pass


class LicenseEncryptionUnavailable(RuntimeError):
    pass


def _fernet():
    try:
        from cryptography.fernet import Fernet
    except ImportError as error:
        raise LicenseEncryptionUnavailable(
            'Install the cryptography dependency from requirements.txt before managing license keys.'
        ) from error
    material = hmac.new(
        settings.SOFTMART_LICENSE_KEY.encode('utf-8'),
        b'softmart:license-inventory:fernet:v1',
        hashlib.sha256,
    ).digest()
    return Fernet(base64.urlsafe_b64encode(material))


def encrypt_license_key(value):
    return _fernet().encrypt(value.encode('utf-8')).decode('ascii')


def decrypt_license_key(value):
    return _fernet().decrypt(value.encode('ascii')).decode('utf-8')


def license_fingerprint(value):
    return hmac.new(
        settings.SOFTMART_LICENSE_KEY.encode('utf-8'),
        b'softmart:license-inventory:fingerprint:v1:' + value.strip().casefold().encode('utf-8'),
        hashlib.sha256,
    ).hexdigest()


def masked_license(value):
    compact = ''.join(char for char in value if char.isalnum())
    return f'{compact[:4]}-••••-{compact[-4:]}' if len(compact) >= 8 else '••••••••'


def generate_license_key(length=24, prefix='SM'):
    alphabet = string.ascii_uppercase + string.digits
    length = max(16, min(int(length), 64))
    raw = ''.join(secrets.choice(alphabet) for _ in range(length))
    groups = [raw[index:index + 4] for index in range(0, len(raw), 4)]
    return '-'.join(([prefix[:8].upper()] if prefix else []) + groups)


def _xlsx_rows(upload):
    """Read the first worksheet using the XLSX ZIP/XML format (no extra package)."""
    try:
        with zipfile.ZipFile(upload) as workbook:
            if sum(entry.file_size for entry in workbook.infolist()) > 10 * 1024 * 1024:
                raise LicenseKeyError('The uncompressed Excel workbook must be no larger than 10 MB.')
            shared_strings = []
            if 'xl/sharedStrings.xml' in workbook.namelist():
                root = ElementTree.fromstring(workbook.read('xl/sharedStrings.xml'))
                shared_strings = [
                    ''.join(node.itertext())
                    for node in root.findall('.//{http://schemas.openxmlformats.org/spreadsheetml/2006/main}si')
                ]
            sheet_name = 'xl/worksheets/sheet1.xml'
            if sheet_name not in workbook.namelist():
                raise LicenseKeyError('The Excel file has no first worksheet.')
            root = ElementTree.fromstring(workbook.read(sheet_name))
            rows = []
            ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
            for row in root.findall(f'.//{ns}sheetData/{ns}row'):
                values = {}
                max_column = 0
                for cell in row.findall(f'{ns}c'):
                    reference = cell.get('r', '')
                    column = 0
                    for char in ''.join(value for value in reference if value.isalpha()).upper():
                        column = column * 26 + ord(char) - ord('A') + 1
                    column = max(column - 1, max_column)
                    max_column = max(max_column, column + 1)
                    value_node = cell.find(f'{ns}v')
                    value = value_node.text if value_node is not None else ''
                    if cell.get('t') == 's' and value:
                        value = shared_strings[int(value)]
                    elif cell.get('t') == 'inlineStr':
                        inline = cell.find(f'{ns}is')
                        value = ''.join(inline.itertext()) if inline is not None else ''
                    values[column] = value.strip()
                rows.append([values.get(index, '') for index in range(max_column)])
            return rows
    except (zipfile.BadZipFile, ElementTree.ParseError, IndexError, ValueError) as error:
        if isinstance(error, LicenseKeyError):
            raise
        raise LicenseKeyError('The Excel file could not be read. Upload a valid .xlsx file.') from error


def parse_license_upload(upload):
    if upload.size > 2 * 1024 * 1024:
        raise LicenseKeyError('License upload must be no larger than 2 MB.')
    name = upload.name.lower()
    try:
        if name.endswith('.csv'):
            text = upload.read().decode('utf-8-sig')
            rows = list(csv.reader(io.StringIO(text)))
        elif name.endswith('.xlsx'):
            rows = _xlsx_rows(upload)
        else:
            raise LicenseKeyError('Upload a .csv or .xlsx file.')
    except UnicodeDecodeError as error:
        raise LicenseKeyError('CSV must be encoded as UTF-8.') from error
    if not rows:
        raise LicenseKeyError('The uploaded file is empty.')
    header = [str(value).strip().lower() for value in rows[0]]
    if 'license_key' in header or 'key' in header:
        key_column = header.index('license_key') if 'license_key' in header else header.index('key')
        data_rows = rows[1:]
        notes_column = header.index('notes') if 'notes' in header else None
    else:
        key_column = 0
        data_rows = rows
        notes_column = None
    if len(data_rows) > 2000:
        raise LicenseKeyError('Upload up to 2,000 license keys at a time.')
    keys, errors, seen = [], [], set()
    for number, row in enumerate(data_rows, start=2 if data_rows is not rows else 1):
        value = row[key_column].strip() if key_column < len(row) else ''
        if not value:
            errors.append(f'Row {number}: missing license key.')
            continue
        if len(value) < 8 or len(value) > 512:
            errors.append(f'Row {number}: key must contain 8–512 characters.')
            continue
        fingerprint = license_fingerprint(value)
        if fingerprint in seen:
            errors.append(f'Row {number}: duplicate key in this file.')
            continue
        seen.add(fingerprint)
        note = row[notes_column].strip()[:500] if notes_column is not None and notes_column < len(row) else ''
        keys.append({'key': value, 'notes': note, 'row': number})
    return keys, errors


def preview_license_import(upload):
    """Strict preview parser for catalog key imports; no rows are written here."""
    if upload.size > 2 * 1024 * 1024:
        raise LicenseKeyError('License upload must be no larger than 2 MB.')
    name = upload.name.lower()
    try:
        if name.endswith('.csv'):
            rows = list(csv.reader(io.StringIO(upload.read().decode('utf-8-sig'))))
        elif name.endswith('.xlsx'):
            rows = _xlsx_rows(upload)
        else:
            raise LicenseKeyError('Upload a .csv or .xlsx file.')
    except UnicodeDecodeError as error:
        raise LicenseKeyError('CSV must be encoded as UTF-8.') from error
    if not rows:
        raise LicenseKeyError('The uploaded file is empty.')
    headers = [str(value).strip().lower() for value in rows[0]]
    if 'license_key' not in headers or 'validity_days' not in headers:
        raise LicenseKeyError('File must contain license_key and validity_days columns.')
    key_col, days_col = headers.index('license_key'), headers.index('validity_days')
    data_rows = rows[1:]
    if len(data_rows) > 2000:
        raise LicenseKeyError('Upload up to 2,000 keys at a time.')
    seen = set()
    result = []
    for row_number, row in enumerate(data_rows, start=2):
        key = str(row[key_col]).strip() if key_col < len(row) else ''
        raw_days = str(row[days_col]).strip() if days_col < len(row) else ''
        error = ''
        days = None
        if not key:
            error = 'License key is empty.'
        elif len(key) < 8 or len(key) > 512:
            error = 'License key must contain 8 to 512 characters.'
        elif not raw_days.isascii() or not raw_days.isdigit() or not 1 <= int(raw_days) <= 36500:
            error = 'Validity must be a whole number from 1 to 36,500 days.'
        else:
            days = int(raw_days)
            fingerprint = license_fingerprint(key)
            if fingerprint in seen:
                error = 'Duplicate key in this file.'
            seen.add(fingerprint)
        result.append({'row': row_number, 'key': key, 'validity_days': days, 'error': error})
    return result
