"""
utils/export_security.py
------------------------
Defends against spreadsheet formula injection (CSV/Excel injection) across all
exported workbooks and CSV files.
"""

import re
from typing import Any

_NUMERIC_SIGNED_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


def sanitize_spreadsheet_cell(value: Any) -> Any:
    """
    Neutralizes spreadsheet formula triggers (=, +, -, @, leading tab/CR) in text cells
    by prepending a single quote ('), while preserving genuine numbers and numeric strings.
    """
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if not isinstance(value, str):
        return value
    if not value or value.startswith("'"):
        return value

    if value[0] in ("\t", "\r", "\n"):
        return "'" + value

    stripped = value.lstrip()
    if not stripped:
        return value

    first = stripped[0]
    if first in ("=", "@"):
        return "'" + value
    if first in ("+", "-") and not _NUMERIC_SIGNED_RE.match(stripped):
        return "'" + value
    return value


def sanitize_row_for_export(row: list | tuple) -> list:
    """Sanitizes a sequence of cells for CSV or spreadsheet row writing."""
    return [sanitize_spreadsheet_cell(cell) for cell in row]


def sanitize_dataframe_for_export(df):
    """Returns a copy of a pandas DataFrame with all string/object cells sanitized."""
    import pandas as pd

    safe_df = df.copy()
    safe_df.columns = [
        sanitize_spreadsheet_cell(col) if isinstance(col, str) else col
        for col in safe_df.columns
    ]
    for col in safe_df.columns:
        dtype = safe_df[col].dtype
        if pd.api.types.is_object_dtype(dtype) or pd.api.types.is_string_dtype(dtype):
            safe_df[col] = safe_df[col].map(sanitize_spreadsheet_cell)
    return safe_df
