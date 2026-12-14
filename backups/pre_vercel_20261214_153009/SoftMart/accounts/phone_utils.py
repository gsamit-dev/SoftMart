import re


_DIGIT_TRANSLATION = str.maketrans(
    '০১২৩৪৫৬৭৮৯٠١٢٣٤٥٦٧٨٩',
    '01234567890123456789',
)


def normalize_bd_mobile(value):
    """Return a Bangladesh mobile number as 11 ASCII digits, or an empty string."""
    value = (value or '').strip().translate(_DIGIT_TRANSLATION)
    digits = re.sub(r'\D', '', value)
    if digits.startswith('00880') and len(digits) == 15:
        digits = '0' + digits[5:]
    elif digits.startswith('880') and len(digits) == 13:
        digits = '0' + digits[3:]
    if re.fullmatch(r'01[3-9]\d{8}', digits):
        return digits
    return ''
