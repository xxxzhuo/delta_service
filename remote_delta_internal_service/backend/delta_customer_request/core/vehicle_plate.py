"""Vehicle plate normalization shared by Delta lookup stages.

Customer-entered plates often contain spaces, dots, hyphens, full-width
characters, or lower-case letters.  The Delta reference workbooks key vehicles
with compact plates such as ``青KDZ020``.  Normalizing at every boundary keeps
database storage, service requests, and workbook lookups aligned.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any


def normalize_vehicle_plate(value: Any) -> str:
    """Return the compact vehicle-plate format used by the reference data.

    The function intentionally keeps only Chinese characters, ASCII letters, and
    digits after Unicode width normalization.  Common user separators such as
    ``.``/``·``/spaces therefore disappear, making inputs like ``青K.DZ020`` and
    ``青 kdz020`` resolve to ``青KDZ020``.
    """

    normalized = unicodedata.normalize("NFKC", str(value or "")).upper()
    return re.sub(r"[^0-9A-Z一-龥]+", "", normalized)
