# app_connector_uploads.py
# This module is imported by pages_manual/files.py to provide connector-aware
# upload parsing for CSV, Excel, JSON, and ZIP export files.
#
# FIXES APPLIED:
#   1. PDF binary detection: reject %PDF- files with a clear error message
#      instead of the opaque "Unsupported file type" ValueError
#   2. .txt and .tsv extension support added
#   3. Magic byte detection for files with missing/wrong extensions (common on iOS)
#   4. CSV fallback for truly unknown extensions so mobile uploads that lose
#      their .csv extension are still accepted
from __future__ import annotations
import io
import json
import os
import zipfile
from typing import Optional
import pandas as pd

CONNECTOR_UPLOAD_CONFIG = {
    "General / Local File": {
        "key": "general",
        "accept": ["csv", "xlsx", "xls", "json", "zip"],
        "help": "Upload local CSV, Excel, JSON, or ZIP data files directly into the session.",
        "examples": "Analyst workbooks, CSV exports, JSON payloads, zipped data packages.",
    },
    "Microsoft 365": {
        "key": "microsoft_365",
        "accept": ["csv", "xlsx", "xls", "json", "zip"],
        "help": "Import exported data files from Microsoft 365 tools such as Excel, SharePoint, Teams, and admin/reporting downloads.",
        "examples": "CSV/XLSX report exports, SharePoint list exports, JSON or ZIP bundles.",
    },
    "Google Workspace": {
        "key": "google_workspace",
        "accept": ["csv", "xlsx", "xls", "json", "zip"],
        "help": "Import exported data from Google Sheets, Google Workspace admin/audit reports, and other Workspace-generated files.",
        "examples": "Sheet exports, CSV audits, JSON logs, ZIP bundles.",
    },
    "Salesforce": {
        "key": "salesforce",
        "accept": ["csv", "xlsx", "xls", "json", "zip"],
        "help": "Import Salesforce report exports or API payload dumps saved as CSV, Excel, JSON, or ZIP.",
        "examples": "Report exports, object extracts, joined pipeline reports.",
    },
    "Slack": {
        "key": "slack",
        "accept": ["csv", "json", "zip", "xlsx", "xls"],
        "help": "Import Slack exports, including ZIP workspace exports and JSON files.",
        "examples": "Standard export ZIP, channel JSON files, message archives, analytics CSVs.",
    },
    "HubSpot": {
        "key": "hubspot",
        "accept": ["csv", "xlsx", "xls", "json", "zip"],
        "help": "Import HubSpot exports for contacts, companies, deals, tickets, forms, and marketing reports.",
        "examples": "CRM CSV/XLSX exports, JSON dumps, ZIP bundles.",
    },
    "DocuSign": {
        "key": "docusign",
        "accept": ["csv", "xlsx", "xls", "json", "zip"],
        "help": "Import DocuSign reporting exports such as envelopes, recipients, templates, and workflow datasets.",
        "examples": "Envelope reports, audit/event logs, recipient exports, ZIP bundles.",
    },
}

# Magic byte constants
_XLS_OLE_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
_ZIP_MAGIC = b"PK\x03\x04"
_PDF_MAGIC = b"%PDF-"


def _dedupe_headers(headers) -> list:
    seen = {}
    out = []
    for idx, h in enumerate(list(headers or []), start=1):
        base = str(h).strip() or f"column_{idx}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        out.append(base if count == 1 else f"{base}_{count}")
    return out


def _normalize_import_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None:
        return pd.DataFrame()
    if isinstance(df, pd.Series):
        df = df.to_frame()
    try:
        df = df.copy()
    except Exception:
        return pd.DataFrame()
    try:
        df = df.dropna(how="all")
    except Exception:
        pass
    try:
        if len(df.columns):
            df.columns = _dedupe_headers(df.columns)
    except Exception:
        pass
    for col in list(df.columns):
        try:
            if str(df[col].dtype) == "object":
                df[col] = df[col].apply(
                    lambda v: json.dumps(v, ensure_ascii=False)
                    if isinstance(v, (dict, list))
                    else v
                )
        except Exception:
            continue
    try:
        df = df.reset_index(drop=True)
    except Exception:
        pass
    return df


def _read_csv_with_fallbacks(raw: bytes, *, nrows: Optional[int] = None) -> pd.DataFrame:
    """
    Read CSV/TSV bytes with multiple encoding and separator fallbacks.
    Encodings tried: utf-8, utf-8-sig, cp1252, latin-1, mac_roman.
    Separators tried: sniffing (python engine), comma, tab, semicolon, pipe.
    """
    encodings = ["utf-8", "utf-8-sig", "cp1252", "latin-1", "mac_roman"]
    seps = [
        {"sep": None, "engine": "python"},
        {"sep": ","},
        {"sep": "\t"},
        {"sep": ";"},
        {"sep": "|"},
    ]
    last_err = None
    for enc in encodings:
        for kwargs in seps:
            try:
                read_kwargs = dict(kwargs)
                if nrows is not None:
                    read_kwargs["nrows"] = nrows
                return _normalize_import_df(
                    pd.read_csv(io.BytesIO(raw), encoding=enc, **read_kwargs)
                )
            except Exception as e:
                last_err = e
    raise ValueError(
        f"Could not parse as CSV/TSV after trying multiple encodings. "
        f"Last error: {last_err}"
    )


def _df_from_csv_bytes(raw: bytes) -> pd.DataFrame:
    return _read_csv_with_fallbacks(raw)


def _datasets_from_excel_bytes(raw: bytes, base_name: str) -> dict:
    sheets = pd.read_excel(io.BytesIO(raw), sheet_name=None)
    datasets = {}
    for sheet_name, df in (sheets or {}).items():
        clean = _normalize_import_df(df)
        if clean is None or (clean.empty and len(clean.columns) == 0):
            continue
        ds_name = base_name if len(sheets) == 1 else f"{base_name}__{sheet_name}"
        datasets[ds_name] = clean
    if not datasets:
        raise ValueError("Excel workbook did not contain any readable sheets.")
    return datasets


def _json_payload_to_datasets(payload, base_name: str) -> dict:
    datasets = {}

    def _frame_for(value):
        if isinstance(value, list):
            if not value:
                return pd.DataFrame()
            if all(isinstance(item, dict) for item in value):
                return _normalize_import_df(pd.json_normalize(value))
            return _normalize_import_df(pd.DataFrame({"value": value}))
        if isinstance(value, dict):
            return _normalize_import_df(pd.json_normalize(value))
        return _normalize_import_df(pd.DataFrame({"value": [value]}))

    if isinstance(payload, dict):
        preferred = ["data", "items", "results", "records", "rows", "values"]
        ordered_keys = preferred + [k for k in payload.keys() if k not in preferred]
        used_base = False
        for key in ordered_keys:
            if key not in payload:
                continue
            value = payload.get(key)
            if not isinstance(value, (list, dict)):
                continue
            df = _frame_for(value)
            if df is None or (df.empty and len(df.columns) == 0):
                continue
            ds_name = base_name if (not used_base and key in preferred) else f"{base_name}__{key}"
            datasets[ds_name] = df
            used_base = True
        if not datasets:
            datasets[base_name] = _frame_for(payload)
        return datasets
    datasets[base_name] = _frame_for(payload)
    return datasets


def _looks_like_slack_export(member_names: list) -> bool:
    basenames = {os.path.basename(m).lower() for m in member_names}
    slack_meta = {"channels.json", "users.json", "groups.json", "dms.json", "mpims.json"}
    has_slack_meta = bool(basenames.intersection(slack_meta))
    has_channel_json = any(
        "/" in str(m) and str(m).lower().endswith(".json")
        and os.path.basename(str(m)).lower() not in slack_meta
        for m in member_names
    )
    return has_slack_meta and has_channel_json


def _datasets_from_slack_zip(zf: zipfile.ZipFile, base_name: str) -> dict:
    datasets = {}
    message_rows = []
    for member in zf.namelist():
        if member.endswith("/") or member.startswith("__MACOSX/"):
            continue
        if not member.lower().endswith(".json"):
            continue
        try:
            payload = json.loads(zf.read(member).decode("utf-8-sig", errors="ignore"))
        except Exception:
            continue
        base_member = os.path.basename(member).lower()
        is_daily = "/" in member and base_member not in {"channels.json", "users.json", "groups.json", "dms.json", "mpims.json"}
        if is_daily and isinstance(payload, list):
            channel = member.split("/", 1)[0]
            export_day = os.path.splitext(os.path.basename(member))[0]
            for row in payload:
                rec = dict(row) if isinstance(row, dict) else {"value": row}
                rec.setdefault("channel", channel)
                rec.setdefault("export_day", export_day)
                rec.setdefault("source_file", member)
                message_rows.append(rec)
            continue
        try:
            member_base = f"{base_name}__{os.path.splitext(os.path.basename(member))[0]}"
            datasets.update(_json_payload_to_datasets(payload, member_base))
        except Exception:
            continue
    if message_rows:
        datasets[base_name] = _normalize_import_df(pd.json_normalize(message_rows))
    if not datasets:
        raise ValueError("Slack export ZIP did not contain readable JSON payloads.")
    return datasets


def _dataset_name_from_filename(file_name: str) -> str:
    try:
        base = os.path.splitext(os.path.basename(str(file_name or "dataset")))[0]
    except Exception:
        base = "dataset"
    return (str(base).strip() or "dataset").replace("/", "_").replace("\\", "_")


def _datasets_from_zip_bytes(raw: bytes, base_name: str, source_label: str) -> tuple:
    datasets = {}
    notes = []
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        members = [m for m in zf.namelist() if not m.endswith("/") and not os.path.basename(m).startswith(".")]
        if str(source_label or "").strip().lower() == "slack" or _looks_like_slack_export(members):
            datasets.update(_datasets_from_slack_zip(zf, base_name))
            return datasets, notes
        for member in members:
            ext = os.path.splitext(member)[1].lower()
            if ext not in (".csv", ".xlsx", ".xls", ".json"):
                continue
            member_base = f"{base_name}__{_dataset_name_from_filename(member)}"
            try:
                sub_sets, sub_notes = _datasets_from_uploaded_bytes(
                    zf.read(member),
                    os.path.basename(member),
                    source_label=source_label,
                    base_name_override=member_base,
                    allow_zip=False,
                )
                datasets.update(sub_sets)
                notes.extend([f"{member}: {note}" for note in sub_notes])
            except Exception as e:
                notes.append(f"{member}: {type(e).__name__}: {e}")
    if not datasets:
        raise ValueError("ZIP archive did not contain supported CSV, Excel, or JSON files.")
    return datasets, notes


def _datasets_from_uploaded_bytes(
    raw: bytes,
    file_name: str,
    *,
    source_label: str,
    base_name_override: Optional[str] = None,
    allow_zip: bool = True,
) -> tuple:
    """
    Parse uploaded file bytes into one or more DataFrames.

    FIXES vs original:
      1. PDF binary detection: files starting with %PDF- are rejected with a
         clear, actionable message instead of the generic "Unsupported file type"
         ValueError that gave no guidance to the user.
      2. .txt and .tsv extension support: these common mobile/export formats
         are now accepted without error.
      3. Magic byte detection for unknown/wrong extensions (common on iOS):
         if the extension is unrecognized but the bytes look like OLE2 (.xls)
         or ZIP (.xlsx), we attempt Excel parsing before giving up.
      4. CSV fallback for truly unknown extensions: iOS sometimes strips the
         .csv extension entirely or mislabels the file. We attempt CSV parsing
         as a last resort and include a note in the output.
    """
    file_name = str(file_name or "dataset")
    base_name = str(base_name_override or _dataset_name_from_filename(file_name)).strip() or "dataset"
    ext = os.path.splitext(file_name)[1].lower()
    notes: list = []
    raw_b = bytes(raw) if isinstance(raw, (bytes, bytearray)) else b""

    # FIX 1: Reject actual PDF binaries with a clear, actionable message.
    # On iOS, users sometimes accidentally tap "Share as PDF" which creates a PDF
    # instead of exporting the CSV data. This check provides a clear next step.
    if raw_b[:5] == _PDF_MAGIC:
        raise ValueError(
            "This file appears to be a PDF document and cannot be imported directly. "
            "Please export your data as CSV or Excel from the original application "
            "and re-upload the exported file."
        )

    # Known extensions — handle directly
    if ext == ".csv":
        return {base_name: _df_from_csv_bytes(raw)}, notes

    # FIX 2: .txt and .tsv are common mobile export formats; accept them
    if ext == ".tsv":
        df = _normalize_import_df(pd.read_csv(io.BytesIO(raw_b), sep="\t", encoding="utf-8-sig", engine="python"))
        return {base_name: df}, notes
    if ext == ".txt":
        return {base_name: _read_csv_with_fallbacks(raw_b)}, notes

    if ext in (".xlsx", ".xls"):
        return _datasets_from_excel_bytes(raw, base_name), notes
    if ext == ".json":
        payload = json.loads(raw_b.decode("utf-8-sig", errors="ignore"))
        return _json_payload_to_datasets(payload, base_name), notes
    if ext == ".zip" and allow_zip:
        return _datasets_from_zip_bytes(raw, base_name, source_label)

    # FIX 3: Magic byte detection for files with missing or wrong extensions.
    # iOS sometimes drops the extension or assigns .pdf to a CSV file.
    if raw_b[:8] == _XLS_OLE_MAGIC:
        notes.append(
            f"Detected as legacy Excel (.xls) by file content signature "
            f"(reported extension was '{ext}'): {file_name}"
        )
        return _datasets_from_excel_bytes(raw, base_name), notes

    if raw_b[:4] == _ZIP_MAGIC:
        # Could be .xlsx or a generic .zip
        try:
            result = _datasets_from_excel_bytes(raw, base_name)
            notes.append(
                f"Detected as Excel (.xlsx) by file content signature "
                f"(reported extension was '{ext}'): {file_name}"
            )
            return result, notes
        except Exception:
            if allow_zip:
                return _datasets_from_zip_bytes(raw, base_name, source_label)
            raise

    # FIX 4: CSV fallback for truly unknown/stripped extensions.
    # iOS uploads sometimes arrive without a file extension, or the extension
    # was already handled above. Attempt CSV parsing as a last resort.
    try:
        df = _read_csv_with_fallbacks(raw_b)
        notes.append(
            f"Parsed as CSV/TSV despite unrecognized extension '{ext}' "
            f"(mobile upload fallback): {file_name}"
        )
        return {base_name: df}, notes
    except Exception as csv_err:
        raise ValueError(
            f"Unsupported file type (extension: '{ext}'). "
            "Use CSV, Excel, JSON, or ZIP exports for this import flow. "
            f"CSV parse attempt also failed: {type(csv_err).__name__}: {csv_err}"
        ) from csv_err
