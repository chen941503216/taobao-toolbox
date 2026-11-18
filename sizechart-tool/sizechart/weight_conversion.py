"""Convert weight columns in a newly recognized chart from jin to kg."""
import re
from copy import deepcopy
from decimal import Decimal, localcontext

from .parse_chart import Chart, normalize_value


# Allow formatting cleanup, but do not let normalize_value guess O/l/I as digits.
_WEIGHT_TEXT = re.compile(r'[0-9０-９.．\s－–—~～至-]+(?:(?i:kg)|公?斤)?')
_NUMBER_OR_RANGE = re.compile(r'[0-9]+(?:\.[0-9]+)?(?:-[0-9]+(?:\.[0-9]+)?)?')


def _halve(value: str) -> str:
    with localcontext() as context:
        context.prec = max(context.prec, len(value) + 1)
        result = format(Decimal(value) / 2, 'f')
    return result.rstrip('0').rstrip('.') if '.' in result else result


def convert_weight_to_kg(chart: Chart) -> Chart:
    """Return a separate chart with exact ``体重`` columns halved once.

    Invalid weights retain their original text and become suspects. Call only
    on fresh OCR output: this function does not detect previously converted kg.
    """
    converted = deepcopy(chart)
    for column, header in enumerate(converted.headers):
        if header != '体重':
            continue
        for row_index, row in enumerate(converted.rows):
            raw = row[column]
            if not raw.strip():
                continue
            normalized = normalize_value(raw)
            if not _WEIGHT_TEXT.fullmatch(raw.strip()) or not _NUMBER_OR_RANGE.fullmatch(normalized):
                converted.suspects.add((row_index, column))
                continue
            row[column] = '-'.join(_halve(value) for value in normalized.split('-'))
    return converted
