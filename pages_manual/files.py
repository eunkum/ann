# pages_manual/files.py
from __future__ import annotations
import io
import json
import base64
import hashlib
import re
import traceback
from datetime import datetime
from typing import Optional, Dict, Any, Tuple, List, Callable
import pandas as pd
import numpy as np
import streamlit as st
from utils.project_store import (
    autosave_project_if_needed,
    create_project_for_user,
    list_projects_for_user,
    load_project_into_session,
    record_analysis_run,
    save_session_to_project,
    set_active_dataframe,
    split_to_df,
)
# ================================================================
# Safe imports (do not crash Files page if optional utils are absent)
# ================================================================
def _fallback_rerun() -> None:
    try:
        st.rerun()
    except Exception:
        try:
            st.experimental_rerun()
        except Exception:
            pass
try:
    from utils.navigation import safe_rerun  # type: ignore
except Exception:
    safe_rerun = _fallback_rerun  # type: ignore
try:
    from utils.native import ensure_native  # type: ignore
except Exception:
    def ensure_native(x):  # type: ignore
        return x
# ================================================================
# Connector upload helpers (optional; graceful fallback if absent)
# ================================================================
_CONNECTOR_IMPORT_ERROR = ""
try:
    from app_connector_uploads import (
        CONNECTOR_UPLOAD_CONFIG,
        _datasets_from_uploaded_bytes,
    )
    _CONNECTOR_UPLOADS_AVAILABLE = True
except Exception as _connector_exc:
    _CONNECTOR_UPLOADS_AVAILABLE = False
    _CONNECTOR_IMPORT_ERROR = f"{type(_connector_exc).__name__}: {_connector_exc}"
    CONNECTOR_UPLOAD_CONFIG = {
        "General / Local File": {
            "key": "general",
            "accept": ["csv", "xlsx", "xls", "json", "zip"],
            "help": "Upload local CSV, Excel, JSON, or ZIP data files directly into the session.",
            "examples": "Analyst workbooks, CSV exports, JSON payloads, zipped data packages.",
        }
    }
    def _datasets_from_uploaded_bytes(*args, **kwargs):
        raise RuntimeError(
            f"Connector upload helpers are unavailable: {_CONNECTOR_IMPORT_ERROR}"
        )
def _default_upload_source_label() -> str:
    """Return the safest default upload source label for local-file uploads."""
    try:
        keys = [str(k) for k in CONNECTOR_UPLOAD_CONFIG.keys() if str(k).strip()]
    except Exception:
        keys = []
    preferred = (
        "General / Local File",
        "Local File",
        "General",
        "File Upload",
        "Upload",
    )
    for label in preferred:
        if label in keys:
            return label
    for label in keys:
        lower = label.lower()
        if ("local" in lower) or ("file" in lower) or ("general" in lower):
            return label
    return keys[0] if keys else "General / Local File"
def _ordered_auto_source_labels_for_upload(raw_filename: str) -> List[str]:
    try:
        keys = [str(k) for k in CONNECTOR_UPLOAD_CONFIG.keys() if str(k).strip()]
    except Exception:
        keys = []
    local_label = _default_upload_source_label()
    if not keys:
        return [local_label]
    other_labels = [k for k in keys if k != local_label]
    filename_lower = str(raw_filename or "").lower().strip()
    prefer_connector_specific = filename_lower.endswith((".json", ".zip"))
    ordered = (other_labels + [local_label]) if prefer_connector_specific else ([local_label] + other_labels)
    out: List[str] = []
    seen = set()
    for label in ordered:
        if label and label not in seen:
            out.append(label)
            seen.add(label)
    if local_label not in seen:
        out.append(local_label)
    return out
# ================================================================
# Small helpers (defensive against ambiguous truthiness)
# ================================================================
def _as_dict(x: Any) -> Dict[str, Any]:
    return x if isinstance(x, dict) else {}
def _as_list(x: Any) -> List[Any]:
    return x if isinstance(x, list) else []
# ================================================================
# Robust dataframe preview
# ================================================================
def _safe_preview_dataframe(df: pd.DataFrame, *, max_rows: int = 25) -> None:
    if not isinstance(df, pd.DataFrame):
        st.write(df)
        return
    df_view = df.head(int(max_rows)).copy()
    try:
        df_view = ensure_native(df_view)
    except Exception:
        pass
    preflight_failed = False
    try:
        import pyarrow as pa  # type: ignore
        pa.Table.from_pandas(df_view, preserve_index=False)
    except ModuleNotFoundError:
        preflight_failed = False
    except Exception:
        preflight_failed = True
    if not preflight_failed:
        try:
            st.dataframe(df_view, use_container_width=True)
            return
        except Exception:
            pass
    st.warning("Table preview rendered in safe mode (Arrow/serialization issue).")
    try:
        st.dataframe(df_view.astype(str), use_container_width=True)
        return
    except Exception:
        pass
    st.write(df_view.to_string(index=False))
# ================================================================
# Upload helpers (mobile-friendly + Excel sheet selection)
# FIXES APPLIED:
#   1. _PDF_MAGIC constant + _looks_like_pdf() added for early PDF rejection
#   2. _read_csv_bytes final fallback uses latin-1 (not default UTF-8) so
#      last_err is not overwritten with UnicodeDecodeError when UTF-8 fails
#   3. _read_tabular_bytes comment clarifies .pdf extension handling
#   4. _fallback_parse_upload_for_files_page rejects PDF binaries early
#      with a clear, actionable message before the CSV parser is invoked
# ================================================================
_XLS_OLE_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"

# FIX 1: PDF magic bytes — used to detect and reject binary PDF uploads early
_PDF_MAGIC = b"%PDF-"


def _looks_like_xls_ole(b: bytes) -> bool:
    '''Return True if bytes look like legacy .xls (OLE2) format.'''
    try:
        return isinstance(b, (bytes, bytearray)) and bytes(b).startswith(_XLS_OLE_MAGIC)
    except Exception:
        return False


def _looks_like_zip(b: bytes) -> bool:
    '''Return True if bytes look like a ZIP container (used by .xlsx).'''
    try:
        return isinstance(b, (bytes, bytearray)) and bytes(b).startswith(b"PK\x03\x04")
    except Exception:
        return False


# FIX 2: PDF binary detection helper
def _looks_like_pdf(b: bytes) -> bool:
    '''Return True if bytes look like a PDF binary (start with %PDF-).
    Used to give a clear rejection message instead of a cryptic
    UnicodeDecodeError when a PDF is passed to the CSV parser.'''
    try:
        return isinstance(b, (bytes, bytearray)) and bytes(b[:5]).startswith(_PDF_MAGIC)
    except Exception:
        return False


def _quick_upload_signature(filename: str, b: bytes) -> str:
    try:
        name = str(filename or "")
        size = int(len(b)) if isinstance(b, (bytes, bytearray)) else 0
        head = bytes(b[:65536]) if isinstance(b, (bytes, bytearray)) else b""
        h = hashlib.sha256(head).hexdigest() if head else "0" * 64
        return f"{name}|{size}|{h}"
    except Exception:
        return f"{str(filename or '')}|0|{'0'*64}"


def _read_csv_bytes(b: bytes, *, sep: Optional[str] = None) -> pd.DataFrame:
    '''
    Read a delimited text file from bytes robustly.
    - Tries multiple encodings (common on iOS exports).
    - If sep is None, we enable Python-engine delimiter sniffing.

    FIX 3: Final fallback now uses latin-1 encoding instead of the default
    (UTF-8).  latin-1 is defined for all 256 byte values (0x00-0xFF) and
    will never raise UnicodeDecodeError.  Previously the final fallback
    re-ran with UTF-8, which silently overwrote last_err with another
    UnicodeDecodeError even when latin-1 had already been tried above —
    producing an opaque error message like the one seen on iPhone uploads.
    '''
    if not isinstance(b, (bytes, bytearray)) or len(b) == 0:
        raise ValueError("Empty upload (no bytes).")
    kwargs: Dict[str, Any] = {}
    if sep is None:
        kwargs["sep"] = None
        kwargs["engine"] = "python"
    else:
        kwargs["sep"] = sep
    encodings = [None, "utf-8", "utf-8-sig", "utf-16", "latin-1"]
    last_err: Optional[Exception] = None
    for enc in encodings:
        try:
            if enc is None:
                return pd.read_csv(io.BytesIO(bytes(b)), **kwargs)
            return pd.read_csv(io.BytesIO(bytes(b)), encoding=enc, **kwargs)
        except Exception as e:
            last_err = e
            continue
    # FIX 3: Use latin-1 (not default UTF-8) for the final fallback so that
    # last_err preserves the most descriptive error from the loop above.
    try:
        return pd.read_csv(io.BytesIO(bytes(b)), encoding="latin-1")
    except Exception as e:
        last_err = e
    raise ValueError(f"Could not parse as CSV/TSV: {type(last_err).__name__}: {last_err}")


def _read_tabular_bytes(b: bytes, *, filename: str = "") -> pd.DataFrame:
    '''
    Read CSV/TSV/TXT-like uploads into a DataFrame.
    This is intentionally permissive to support iPhone/iPad uploads where:
    - file extensions may be missing or unusual
    - delimiter may be comma, tab, or semicolon

    FIX 4: .pdf extension is attempted as CSV (iOS sometimes mislabels a
    CSV export as .pdf).  Actual PDF binaries are caught UPSTREAM by
    _looks_like_pdf() in _fallback_parse_upload_for_files_page before
    this function is ever called.
    '''
    name = (filename or "").lower().strip()
    if name.endswith(".tsv"):
        return _read_csv_bytes(b, sep="\t")
    # CSV / TXT / .pdf (possible iOS mislabel) / unknown -> delimiter sniffing
    return _read_csv_bytes(b, sep=None)


def _clear_uploader_state(ss: Dict[str, Any], uploader_key: str) -> None:
    try:
        for k in (
            uploader_key,
            f"{uploader_key}_excel_sig",
            f"{uploader_key}_excel_sheet",
        ):
            ss.pop(k, None)
    except Exception:
        pass


def _clear_files_pending_upload(ss: Dict[str, Any]) -> None:
    ss["files_pending_upload_df"] = None
    ss["files_pending_upload_name"] = None
    ss["files_pending_upload_dataset_name"] = None
    ss["files_pending_upload_token"] = None
    ss["files_pending_upload_source_label"] = None


def _clear_connector_candidate_state(ss: Dict[str, Any]) -> None:
    ss["files_connector_candidates"] = {}
    ss["files_connector_candidate_names"] = []
    ss["files_connector_selected_name"] = None
    ss["files_connector_notes"] = []
    ss["files_connector_errors"] = []
    ss["files_connector_parse_token"] = None


def _base_dataset_name(filename: str) -> str:
    filename = str(filename or "dataset")
    return filename.rsplit(".", 1)[0] if "." in filename else filename


def _fallback_parse_upload_for_files_page(
    raw_filename: str,
    raw_bytes: bytes,
) -> Tuple[Dict[str, pd.DataFrame], List[str]]:
    """
    Preserve the old Files-page behavior when connector parsing does not apply.
    Why:
    - The existing Files page intentionally supports iPhone/iPad uploads with type=None.
    - Some mobile uploads lose extensions.
    - The old page already handles extensionless Excel and loose CSV/TSV/TXT parsing well.

    FIX 5: PDF magic-byte check at the top.
    iOS occasionally saves a CSV with a .pdf extension; if the content is a real
    PDF binary we now return a clear, actionable error instead of feeding binary
    data to the CSV parser (which previously raised an opaque UnicodeDecodeError).
    """
    filename_lower = str(raw_filename or "").lower().strip()
    base_name = _base_dataset_name(raw_filename)

    # FIX 5: Reject actual PDF binaries with a clear, actionable message.
    # This check must come BEFORE the Excel/CSV fallback logic below so that a
    # binary PDF file is never passed to pd.read_csv().
    if _looks_like_pdf(raw_bytes):
        raise ValueError(
            "This file appears to be a PDF document and cannot be imported directly. "
            "Please export your data as CSV or Excel from the original application "
            "and re-upload the exported file."
        )

    looks_excel = (
        filename_lower.endswith((".xlsx", ".xls"))
        or _looks_like_xls_ole(raw_bytes)
        or _looks_like_zip(raw_bytes)
    )
    if looks_excel and not filename_lower.endswith((".csv", ".tsv", ".txt", ".json", ".zip")):
        xls = pd.ExcelFile(io.BytesIO(bytes(raw_bytes)))
        sheet_names = list(getattr(xls, "sheet_names", []) or [])
        if not sheet_names:
            raise ValueError("Workbook has no readable sheets.")
        out: Dict[str, pd.DataFrame] = {}
        for sheet_name in sheet_names:
            ds_name = f"{base_name}__{sheet_name}" if len(sheet_names) > 1 else base_name
            out[ds_name] = ensure_native(xls.parse(sheet_name=sheet_name))
        return out, [f"Used mobile-friendly fallback parser for workbook: {raw_filename}"]
    df = _read_tabular_bytes(bytes(raw_bytes), filename=raw_filename)
    return {base_name: ensure_native(df)}, [f"Used mobile-friendly fallback parser for delimited text: {raw_filename}"]


def _parse_upload_candidates_for_files_page(
    raw_filename: str,
    raw_bytes: bytes,
    *,
    source_label: str,
) -> Tuple[Dict[str, pd.DataFrame], List[str], List[str]]:
    """
    Returns:
      datasets: {dataset_name: DataFrame}
      notes:    informational notes to show in UI
      errors:   blocking parse errors to show in UI
    """
    primary_err: Optional[Exception] = None
    attempted_connector_errors: List[str] = []
    for candidate_source_label in _ordered_auto_source_labels_for_upload(raw_filename):
        try:
            data_sets, notes = _datasets_from_uploaded_bytes(
                bytes(raw_bytes),
                raw_filename,
                source_label=candidate_source_label,
            )
            clean_sets: Dict[str, pd.DataFrame] = {}
            for name, df in (data_sets or {}).items():
                if isinstance(df, pd.DataFrame):
                    clean_sets[str(name)] = ensure_native(df.copy())
            if clean_sets:
                out_notes = list(notes or [])
                if candidate_source_label != source_label:
                    out_notes = [
                        f"Detected export format automatically: {candidate_source_label}"
                    ] + out_notes
                return clean_sets, out_notes, []
        except Exception as e:
            if primary_err is None:
                primary_err = e
            attempted_connector_errors.append(
                f"{candidate_source_label}: {type(e).__name__}: {e}"
            )
    try:
        fallback_sets, fallback_notes = _fallback_parse_upload_for_files_page(
            raw_filename,
            bytes(raw_bytes),
        )
        if primary_err is not None:
            fallback_notes = [
                f"Automatic connector detection did not apply. Used Files-page fallback instead: {type(primary_err).__name__}: {primary_err}"
            ] + list(fallback_notes or [])
        return fallback_sets, list(fallback_notes or []), []
    except Exception as fallback_err:
        if primary_err is not None:
            return {}, [], attempted_connector_errors[:4] + [
                f"{raw_filename}: {type(fallback_err).__name__}: {fallback_err}",
            ]
        return {}, [], [f"{raw_filename}: {type(fallback_err).__name__}: {fallback_err}"]


def _stage_pending_upload(
    ss: Dict[str, Any],
    *,
    df: pd.DataFrame,
    raw_filename: str,
    dataset_name: str,
    source_label: str,
    token: str,
) -> None:
    if ss.get("files_pending_upload_token") != token:
        _discard_cleaned_outputs_for_active_project(ss)
    ss["files_pending_upload_token"] = token
    ss["files_pending_upload_df"] = ensure_native(df.copy())
    ss["files_pending_upload_name"] = raw_filename
    ss["files_pending_upload_dataset_name"] = dataset_name
    ss["files_pending_upload_source_label"] = source_label
# ================================================================
# Shared DF getters/setters (avoid DataFrame boolean evaluation)
# ================================================================
def _get_active_df(ss: Dict[str, Any]) -> Optional[pd.DataFrame]:
    df = ss.get("df_ready")
    if isinstance(df, pd.DataFrame):
        return df
    df2 = ss.get("df")
    if isinstance(df2, pd.DataFrame):
        return df2
    return None
def _set_df_ready(ss: Dict[str, Any], df: pd.DataFrame, label: Optional[str] = None) -> None:
    df2 = ensure_native(df.copy()) if isinstance(df, pd.DataFrame) else df
    if callable(set_active_dataframe):
        try:
            set_active_dataframe(ss, df2, label=label or "Active dataset")  # type: ignore
        except TypeError:
            try:
                set_active_dataframe(ss, df2)  # type: ignore
            except Exception:
                pass
        except Exception:
            pass
    ss["df_ready"] = df2
    ss["df"] = df2
def _normalize_role_name(role: str) -> str:
    role_s = str(role or "").strip().lower()
    if role_s == "admin":
        return "Admin"
    if role_s == "editor":
        return "Editor"
    if role_s == "owner":
        return "Owner"
    return "Viewer"
def _role_can_edit(role: str) -> bool:
    return _normalize_role_name(role) in {"Editor", "Admin", "Owner"}
def _active_project_owner_username(ss: Dict[str, Any]) -> str:
    owner = str(ss.get("active_project_owner") or "").strip()
    current_user = str(ss.get("current_user") or "").strip()
    return owner or current_user
def _active_project_role_name(ss: Dict[str, Any]) -> str:
    is_shared = _is_shared_project_session_local(ss)
    role = _normalize_role_name(ss.get("active_project_role") or ("Viewer" if is_shared else "Owner"))
    return role if is_shared else "Owner"
def _is_shared_project_session_local(ss: Dict[str, Any]) -> bool:
    current_user = str(ss.get("current_user") or "").strip()
    owner = str(ss.get("active_project_owner") or "").strip()
    explicit = bool(ss.get("active_project_is_shared"))
    return explicit or bool(owner and current_user and owner != current_user)
def _can_edit_active_project(ss: Dict[str, Any]) -> bool:
    if not _is_shared_project_session_local(ss):
        return True
    return _role_can_edit(_active_project_role_name(ss))
def _active_project_save_user(ss: Dict[str, Any]) -> str:
    return _active_project_owner_username(ss)
def _set_loaded_project_context(
    ss: Dict[str, Any],
    *,
    owner_username: str,
    project_id: str,
    project_name: Optional[str] = None,
    role: str = "Owner",
    is_shared: bool = False,
) -> None:
    owner_username = str(owner_username or ss.get("current_user") or "").strip()
    project_id = str(project_id or "").strip()
    project_name = str(project_name or ss.get("active_project_name") or "").strip()
    current_user = str(ss.get("current_user") or "").strip()
    shared_flag = bool(is_shared and owner_username and current_user and owner_username != current_user)
    ss["active_project_owner"] = owner_username or current_user
    ss["active_project_role"] = "Owner" if not shared_flag else _normalize_role_name(role)
    ss["active_project_is_shared"] = shared_flag
    ss["active_project_id"] = project_id or None
    if project_name:
        ss["active_project_name"] = project_name
        ss["dash_title"] = project_name
def _project_option_key(owner_username: str, project_id: str) -> str:
    return f"{str(owner_username or '').strip()}::{str(project_id or '').strip()}"
def _split_project_option_key(value: str) -> Tuple[str, str]:
    raw = str(value or "")
    if "::" in raw:
        owner, project_id = raw.split("::", 1)
        return owner.strip(), project_id.strip()
    return "", raw.strip()
def _combined_project_entries(ss: Dict[str, Any], current_user: str) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    seen: set = set()
    owned_projects = list_projects_for_user(current_user) or []
    for proj in owned_projects:
        project_id = str(proj.get("project_id") or "").strip()
        if not project_id:
            continue
        key = (current_user, project_id)
        if key in seen:
            continue
        project_name = str(proj.get("name") or proj.get("project_name") or project_id).strip()
        entries.append(
            {
                "key": _project_option_key(current_user, project_id),
                "project_id": project_id,
                "project_name": project_name,
                "owner_username": current_user,
                "role": "Owner",
                "is_shared": False,
                "updated_at": str(proj.get("updated_at") or "").strip(),
                "label": f"[My project] {project_name} · updated {str(proj.get('updated_at') or '').strip()}",
            }
        )
        seen.add(key)
    for item in _as_list(ss.get("shared_workspace_projects")):
        if not isinstance(item, dict):
            continue
        owner = str(item.get("owner_username") or "").strip()
        project_id = str(item.get("project_id") or "").strip()
        if not owner or not project_id:
            continue
        key = (owner, project_id)
        if key in seen:
            continue
        project_name = str(item.get("project_name") or project_id).strip()
        role = _normalize_role_name(item.get("role") or "Viewer")
        updated_at = str(item.get("updated_at") or "").strip()
        label_parts = [f"[Shared] {project_name}", f"owner {owner}", f"role {role}"]
        if updated_at:
            label_parts.append(f"updated {updated_at}")
        entries.append(
            {
                "key": _project_option_key(owner, project_id),
                "project_id": project_id,
                "project_name": project_name,
                "owner_username": owner,
                "role": role,
                "is_shared": True,
                "updated_at": updated_at,
                "label": " · ".join(label_parts),
            }
        )
        seen.add(key)
    entries.sort(
        key=lambda e: (
            0 if bool(e.get("is_shared")) else 1,
            str(e.get("owner_username") or "").lower(),
            str(e.get("project_name") or "").lower(),
            str(e.get("project_id") or "").lower(),
        )
    )
    return entries
def _persist_active_project(ss: Dict[str, Any], *, original_filename: Optional[str] = None) -> Tuple[bool, str]:
    pid = ss.get("active_project_id")
    target_user = _active_project_save_user(ss)
    if not (target_user and pid and callable(save_session_to_project)):
        return False, "Project persistence unavailable (no active project)."
    if not _can_edit_active_project(ss):
        return False, "This shared project is read-only for your role."
    try:
        try:
            save_session_to_project(target_user, pid, ss=ss, save_df=True, original_filename=original_filename)  # type: ignore
        except TypeError:
            save_session_to_project(target_user, pid, ss=ss, save_df=True)  # type: ignore
        return True, "Saved to active project."
    except Exception as e:
        return False, f"Save failed: {type(e).__name__}: {e}"
# ================================================================
# Project-scoped state helpers (prevent cross-project leakage)
# ================================================================
def _active_project_id(ss: Dict[str, Any]) -> Optional[str]:
    pid = ss.get("active_project_id")
    if not pid:
        return None
    return str(pid)
def _download_widget_prefix(ss: Dict[str, Any], base: str = "files_prep") -> str:
    pid = _active_project_id(ss) or "no_project"
    return f"{base}_{pid}"
def _cleaned_payloads(ss: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    payloads = ss.get("prep_cleaned_payloads")
    if not isinstance(payloads, dict):
        payloads = {}
        ss["prep_cleaned_payloads"] = payloads
    return payloads
def _clean_reports(ss: Dict[str, Any]) -> Dict[str, Any]:
    reports = ss.get("prep_last_clean_report_by_project")
    if not isinstance(reports, dict):
        reports = {}
        ss["prep_last_clean_report_by_project"] = reports
    return reports
def _clear_legacy_cleaned_payload_keys(ss: Dict[str, Any]) -> None:
    ss["prep_cleaned_csv_bytes"] = None
    ss["prep_cleaned_xlsx_bytes"] = None
    ss["prep_cleaned_meta"] = None
def _get_cleaned_payload_for_active_project(ss: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    pid = _active_project_id(ss)
    if not pid:
        return None
    payload = _cleaned_payloads(ss).get(pid)
    if isinstance(payload, dict):
        return payload
    meta = ss.get("prep_cleaned_meta")
    csv_b = ss.get("prep_cleaned_csv_bytes")
    xlsx_b = ss.get("prep_cleaned_xlsx_bytes")
    if isinstance(meta, dict) and isinstance(csv_b, (bytes, bytearray)):
        migrated = {
            "meta": meta,
            "csv_bytes": bytes(csv_b),
            "xlsx_bytes": bytes(xlsx_b) if isinstance(xlsx_b, (bytes, bytearray)) else None,
        }
        _cleaned_payloads(ss)[pid] = migrated
        return migrated
    return None
def _set_cleaned_payload_for_project(ss: Dict[str, Any], project_id: str, payload: Optional[Dict[str, Any]]) -> None:
    payloads = _cleaned_payloads(ss)
    if payload is None:
        payloads.pop(str(project_id), None)
        return
    payloads[str(project_id)] = payload
def _discard_cleaned_outputs_for_active_project(ss: Dict[str, Any]) -> None:
    pid = _active_project_id(ss)
    if pid:
        _cleaned_payloads(ss).pop(pid, None)
        _clean_reports(ss).pop(pid, None)
    ss["prep_last_clean_report"] = None
    _clear_legacy_cleaned_payload_keys(ss)
def _set_last_clean_report_for_active_project(ss: Dict[str, Any], report: Optional[Dict[str, Any]]) -> None:
    pid = _active_project_id(ss)
    if pid:
        if report is None:
            _clean_reports(ss).pop(pid, None)
        else:
            _clean_reports(ss)[pid] = report
    ss["prep_last_clean_report"] = report
def _get_last_clean_report_for_active_project(ss: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    pid = _active_project_id(ss)
    if pid:
        rep = _clean_reports(ss).get(pid)
        return rep if isinstance(rep, dict) else None
    rep = ss.get("prep_last_clean_report")
    return rep if isinstance(rep, dict) else None
def _reset_files_state_for_project_switch(ss: Dict[str, Any]) -> None:
    ss["files_uploader_epoch"] = int(ss.get("files_uploader_epoch") or 0) + 1
    ss["df_ready"] = None
    ss["df"] = None
    ss["datasets"] = {}
    ss["active_dataset"] = None
    _clear_files_pending_upload(ss)
    _clear_connector_candidate_state(ss)
    for k in list(ss.keys()):
        if k == "files_uploader" or str(k).startswith("files_uploader_"):
            try:
                ss.pop(k, None)
            except Exception:
                pass
    ss["analysis_runs"] = []
    ss["dash_publications"] = []
    ss["prep_last_clean_report"] = None
    _clear_legacy_cleaned_payload_keys(ss)
# ================================================================
# Download helpers (cleaned dataset)
# ================================================================
def _excel_engine() -> Optional[str]:
    try:
        import xlsxwriter  # noqa: F401
        return "xlsxwriter"
    except Exception:
        pass
    try:
        import openpyxl  # noqa: F401
        return "openpyxl"
    except Exception:
        return None
def _df_to_excel_bytes(df: pd.DataFrame, sheet_name: str = "cleaned") -> Optional[bytes]:
    eng = _excel_engine()
    if eng is None:
        return None
    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine=eng) as w:
        df.to_excel(w, index=False, sheet_name=sheet_name[:31])
    return bio.getvalue()
def _store_cleaned_download_payload(ss: Dict[str, Any], df_clean: pd.DataFrame, dataset_name: Optional[str]) -> None:
    pid = _active_project_id(ss) or "no_project"
    if not isinstance(df_clean, pd.DataFrame):
        _set_cleaned_payload_for_project(ss, pid, None)
        _clear_legacy_cleaned_payload_keys(ss)
        return
    df_clean2 = ensure_native(df_clean.copy())
    csv_bytes = df_clean2.to_csv(index=False).encode("utf-8")
    meta = {
        "rows": int(df_clean2.shape[0]),
        "cols": int(df_clean2.shape[1]),
        "dataset_name": dataset_name or "dataset",
        "project_id": pid,
        "timestamp": datetime.utcnow().isoformat() + "Z",
        "csv_bytes": int(len(csv_bytes)),
        "csv_sha256": hashlib.sha256(csv_bytes).hexdigest(),
    }
    payload = {"meta": meta, "csv_bytes": csv_bytes, "xlsx_bytes": None}
    _set_cleaned_payload_for_project(ss, pid, payload)
    ss["prep_cleaned_csv_bytes"] = csv_bytes
    ss["prep_cleaned_xlsx_bytes"] = None
    ss["prep_cleaned_meta"] = meta
def _render_cleaned_download_buttons(ss: Dict[str, Any], *, widget_prefix: str = "files_prep") -> None:
    payload = _get_cleaned_payload_for_active_project(ss)
    if not isinstance(payload, dict):
        return
    meta = _as_dict(payload.get("meta"))
    csv_bytes = payload.get("csv_bytes")
    if not isinstance(csv_bytes, (bytes, bytearray)) or len(csv_bytes) == 0:
        return
    ds_name = str(meta.get("dataset_name") or "dataset")
    rows = meta.get("rows")
    cols = meta.get("cols")
    ts = meta.get("timestamp")
    pid = _active_project_id(ss) or str(meta.get("project_id") or "no_project")
    key_prefix = widget_prefix
    if pid and (pid not in key_prefix):
        key_prefix = f"{widget_prefix}_{pid}"
    st.markdown("#### Download cleaned data")
    if rows is not None and cols is not None:
        st.caption(f"Cleaned dataset: {rows:,} rows × {cols:,} columns • Generated: {ts or '—'}")
    st.download_button(
        "Download your cleaned data (CSV)",
        bytes(csv_bytes),
        file_name=f"{ds_name}__cleaned.csv",
        mime="text/csv",
        key=f"{key_prefix}_dl_cleaned_csv",
        use_container_width=True,
    )
# ================================================================
# Cleaning helpers (Prepare Data logic embedded into Files page)
# ================================================================
def _df_fingerprint(df: pd.DataFrame, n: int = 200) -> Optional[int]:
    if not isinstance(df, pd.DataFrame):
        return None
    try:
        sample = df.head(n)
        return int(pd.util.hash_pandas_object(sample, index=True).sum())
    except Exception:
        try:
            sample_bytes = df.head(n).to_csv(index=False).encode("utf-8")
            return int(hashlib.sha256(sample_bytes).hexdigest(), 16)
        except Exception:
            return None
StepFn = Callable[[pd.DataFrame], pd.DataFrame]
def _apply_step_with_fallback(df: pd.DataFrame, primary: Optional[StepFn], fallback: Optional[StepFn]) -> pd.DataFrame:
    base_fp = _df_fingerprint(df)
    out = df
    if callable(primary):
        try:
            out2 = primary(out)
            if isinstance(out2, pd.DataFrame):
                out = out2
        except Exception:
            out = out
    out_fp = _df_fingerprint(out)
    if callable(fallback) and (base_fp is not None) and (out_fp is not None) and base_fp == out_fp:
        try:
            out2 = fallback(out)
            if isinstance(out2, pd.DataFrame):
                return out2
        except Exception:
            return out
    return out
_MISSING_TOKENS = {
    "",
    "na",
    "n/a",
    "nan",
    "null",
    "none",
    "nil",
    "missing",
    "unknown",
    "not available",
    "not applicable",
    "n.a.",
    "n.a",
    "n\\a",
    "-",
    "--",
}
def _safe_series_sample(s: pd.Series, n: int = 200) -> pd.Series:
    try:
        sn = s.dropna()
        if sn.empty:
            return sn
        return sn.head(n)
    except Exception:
        return s
def _looks_like_epoch_seconds(vals: pd.Series) -> bool:
    try:
        v = pd.to_numeric(vals, errors="coerce").dropna()
        if v.empty:
            return False
        med = float(v.median())
        return 946684800 <= med <= 2524608000
    except Exception:
        return False
def _looks_like_epoch_millis(vals: pd.Series) -> bool:
    try:
        v = pd.to_numeric(vals, errors="coerce").dropna()
        if v.empty:
            return False
        med = float(v.median())
        return 946684800000 <= med <= 2524608000000
    except Exception:
        return False
def _fallback_parse_dates(df: pd.DataFrame) -> pd.DataFrame:
    df2 = df.copy()
    for col in df2.columns:
        try:
            s = df2[col]
            if pd.api.types.is_datetime64_any_dtype(s):
                continue
            name = str(col).lower()
            name_hint = any(k in name for k in ("date", "time", "timestamp", "datetime", "dob"))
            if pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s):
                sample = _safe_series_sample(s, 200).astype(str)
                if sample.empty:
                    continue
                parsed = pd.to_datetime(sample, errors="coerce")
                ratio = float(parsed.notna().mean())
                if ratio >= 0.60 or (name_hint and ratio >= 0.30):
                    df2[col] = pd.to_datetime(s, errors="coerce")
            elif name_hint and pd.api.types.is_numeric_dtype(s):
                sample = _safe_series_sample(s, 200)
                if _looks_like_epoch_millis(sample):
                    df2[col] = pd.to_datetime(s, unit="ms", errors="coerce")
                elif _looks_like_epoch_seconds(sample):
                    df2[col] = pd.to_datetime(s, unit="s", errors="coerce")
        except Exception:
            continue
    return df2
def _fallback_normalize_missing(df: pd.DataFrame) -> pd.DataFrame:
    df2 = df.copy()
    try:
        df2 = df2.replace([np.inf, -np.inf], np.nan)
    except Exception:
        pass
    for col in df2.columns:
        try:
            s = df2[col]
            if pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s):
                ss_ = s.astype("string")
                ss_stripped = ss_.str.strip()
                lower = ss_stripped.str.lower()
                mask = lower.isin(_MISSING_TOKENS) | (ss_stripped == "")
                df2[col] = ss_stripped.mask(mask, other=pd.NA)
        except Exception:
            continue
    return df2
def _fallback_trim_whitespace(df: pd.DataFrame) -> pd.DataFrame:
    df2 = df.copy()
    for col in df2.columns:
        try:
            s = df2[col]
            if pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s):
                ss_ = s.astype("string")
                ss_ = ss_.str.replace(r"\s+", " ", regex=True).str.strip()
                df2[col] = ss_
        except Exception:
            continue
    return df2
def _fallback_standardize_categories(df: pd.DataFrame) -> pd.DataFrame:
    """
    Standardize categorical-like columns WITHOUT inventing new category values.
    This implementation only collapses repeated whitespace and trims
    leading/trailing whitespace. It does NOT recode category labels.
    """
    df2 = df.copy()
    n_rows = len(df2)
    for col in df2.columns:
        try:
            s = df2[col]
            if not (
                pd.api.types.is_object_dtype(s)
                or pd.api.types.is_string_dtype(s)
                or pd.api.types.is_categorical_dtype(s)
            ):
                continue
            nun = int(s.nunique(dropna=True)) if n_rows else 0
            if nun == 0:
                continue
            if nun <= 50 or (n_rows and nun <= max(10, int(0.10 * n_rows))):
                ss_ = s.astype("string").str.replace(r"\s+", " ", regex=True).str.strip()
                df2[col] = ss_
        except Exception:
            continue
    return df2
_NUM_CLEAN_RE = re.compile(r"[^\d\.\-\+eE]")
def _clean_numeric_like(series: pd.Series) -> pd.Series:
    s = series.astype("string").str.strip()
    s = s.str.replace(r"^\((.*)\)$", r"-\1", regex=True)
    s = s.str.replace("%", "", regex=False)
    s = s.str.replace(_NUM_CLEAN_RE, "", regex=True)
    return s
def _fallback_coerce_numeric(df: pd.DataFrame) -> pd.DataFrame:
    df2 = df.copy()
    for col in df2.columns:
        try:
            s = df2[col]
            if pd.api.types.is_numeric_dtype(s) or pd.api.types.is_bool_dtype(s):
                continue
            if not (pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s)):
                continue
            sample = _safe_series_sample(s, 200)
            if sample.empty:
                continue
            cleaned = _clean_numeric_like(sample)
            numeric_sample = pd.to_numeric(cleaned, errors="coerce")
            ratio = float(numeric_sample.notna().mean())
            if ratio >= 0.80:
                full_cleaned = _clean_numeric_like(s)
                df2[col] = pd.to_numeric(full_cleaned, errors="coerce")
        except Exception:
            continue
    return df2
def _fallback_deduplicate_rows(df: pd.DataFrame) -> pd.DataFrame:
    try:
        return df.drop_duplicates().copy()
    except Exception:
        return df.copy()
def _fallback_impute_simple(df: pd.DataFrame, exclude_cols: Optional[List[str]] = None) -> pd.DataFrame:
    df2 = df.copy()
    exclude = set(exclude_cols or [])
    for col in df2.columns:
        if col in exclude:
            continue
        s = df2[col]
        try:
            if pd.api.types.is_numeric_dtype(s):
                med = s.median(skipna=True)
                if pd.notna(med):
                    df2[col] = s.fillna(med)
            elif pd.api.types.is_bool_dtype(s):
                mode = s.mode(dropna=True)
                if not mode.empty:
                    df2[col] = s.fillna(bool(mode.iloc[0]))
            else:
                mode = s.mode(dropna=True)
                if not mode.empty:
                    df2[col] = s.fillna(mode.iloc[0])
        except Exception:
            continue
    return df2
def _fallback_numeric_cols(df: pd.DataFrame) -> List[str]:
    return [c for c in df.columns if pd.api.types.is_numeric_dtype(df[c])]
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SSN_RE = re.compile(r"\b\d{3}-?\d{2}-?\d{4}\b")
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_PHONE_RE = re.compile(r"^\+?[\d\-\s\(\)]{7,}$")
_PII_NAME_HINTS = (
    "email", "e-mail", "mail", "phone", "mobile", "cell", "ssn", "social",
    "sin", "passport", "driver", "license", "credit", "card", "cc", "iban",
    "swift", "bank", "routing", "account", "acct", "address", "street", "zip",
    "postal", "postcode", "dob", "date_of_birth", "birth", "first_name",
    "last_name", "fullname", "full_name",
)
def _fallback_detect_pii_columns(df: pd.DataFrame) -> List[str]:
    pii_cols: List[str] = []
    for col in df.columns:
        name = str(col).lower()
        if any(h in name for h in _PII_NAME_HINTS):
            pii_cols.append(str(col))
            continue
        s = df[col]
        if not (pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s)):
            continue
        sample = _safe_series_sample(s, 200).astype(str).str.strip()
        if sample.empty:
            continue
        if float(sample.str.match(_EMAIL_RE, na=False).mean()) >= 0.30:
            pii_cols.append(str(col))
            continue
        if float(sample.str.contains(_SSN_RE, na=False).mean()) >= 0.10:
            pii_cols.append(str(col))
            continue
        if float(sample.str.contains(_IP_RE, na=False).mean()) >= 0.20:
            pii_cols.append(str(col))
            continue
        phone_like = sample.str.match(_PHONE_RE, na=False)
        if phone_like.any():
            digits_len = sample[phone_like].str.replace(r"\D", "", regex=True).str.len()
            phone_ratio = float(digits_len.between(10, 15).mean()) if not digits_len.empty else 0.0
            if phone_ratio >= 0.30:
                pii_cols.append(str(col))
                continue
    seen = set()
    out: List[str] = []
    for c in pii_cols:
        if c not in seen:
            out.append(c)
            seen.add(c)
    return out
def _fallback_anonymize_columns(df: pd.DataFrame, cols: List[str], salt: str = "") -> pd.DataFrame:
    df2 = df.copy()
    salt_b = (salt or "").encode("utf-8")
    def _hash_val(x: Any) -> Any:
        if pd.isna(x):
            return pd.NA
        b = str(x).encode("utf-8")
        return hashlib.sha256(salt_b + b).hexdigest()
    for c in cols:
        if c in df2.columns:
            try:
                df2[c] = df2[c].apply(_hash_val)
            except Exception:
                pass
    return df2
def _fallback_encode_categoricals(df: pd.DataFrame) -> Tuple[pd.DataFrame, List[str]]:
    df2 = df.copy()
    cat_cols: List[str] = []
    n_rows = len(df2)
    for col in df2.columns:
        s = df2[col]
        if pd.api.types.is_object_dtype(s) or pd.api.types.is_string_dtype(s) or pd.api.types.is_categorical_dtype(s):
            try:
                nun = int(s.nunique(dropna=True)) if n_rows else 0
                if nun and (nun <= 50) and (not n_rows or nun <= max(10, int(0.10 * n_rows))):
                    cat_cols.append(col)
            except Exception:
                continue
    if not cat_cols:
        return df2, []
    try:
        df3 = pd.get_dummies(df2, columns=cat_cols, dummy_na=False)
        return df3, [str(c) for c in cat_cols]
    except Exception:
        return df2, []
# Optional: use utils.prep_helpers if present
_PREP_HELPERS_SOURCE = "built-in (fallback)"
_u_parse_dates = None
_u_normalize_missing = None
_u_trim_whitespace = None
_u_standardize_categories = None
_u_coerce_numeric = None
_u_deduplicate_rows = None
_u_impute_simple = None
_u_detect_pii_columns = None
_u_anonymize_columns = None
_u_encode_categoricals = None
_u_numeric_cols = None
try:
    from utils.prep_helpers import (  # type: ignore
        parse_dates as _parse_dates,
        normalize_missing as _normalize_missing,
        trim_whitespace as _trim_whitespace,
        standardize_categories as _standardize_categories,
        coerce_numeric as _coerce_numeric,
        deduplicate_rows as _deduplicate_rows,
        impute_simple as _impute_simple,
        detect_pii_columns as _detect_pii_columns,
        anonymize_columns as _anonymize_columns,
        encode_categoricals as _encode_categoricals,
        numeric_cols as _numeric_cols,
    )
    _PREP_HELPERS_SOURCE = "utils.prep_helpers + built-in fallback"
    _u_parse_dates = _parse_dates
    _u_normalize_missing = _normalize_missing
    _u_trim_whitespace = _trim_whitespace
    _u_standardize_categories = _standardize_categories
    _u_coerce_numeric = _coerce_numeric
    _u_deduplicate_rows = _deduplicate_rows
    _u_impute_simple = _impute_simple
    _u_detect_pii_columns = _detect_pii_columns
    _u_anonymize_columns = _anonymize_columns
    _u_encode_categoricals = _encode_categoricals
    _u_numeric_cols = _numeric_cols
except Exception:
    pass
# Always use the built-in category standardization on the Files page.
_u_standardize_categories = None
def parse_dates(df: pd.DataFrame) -> pd.DataFrame:
    fallback = globals().get("_fallback_parse_dates")
    return _apply_step_with_fallback(df, _u_parse_dates, fallback if callable(fallback) else None)
def normalize_missing(df: pd.DataFrame) -> pd.DataFrame:
    fallback = globals().get("_fallback_normalize_missing")
    return _apply_step_with_fallback(df, _u_normalize_missing, fallback if callable(fallback) else None)
def trim_whitespace(df: pd.DataFrame) -> pd.DataFrame:
    fallback = globals().get("_fallback_trim_whitespace")
    return _apply_step_with_fallback(df, _u_trim_whitespace, fallback if callable(fallback) else None)
def standardize_categories(df: pd.DataFrame) -> pd.DataFrame:
    fallback = globals().get("_fallback_standardize_categories")
    return _apply_step_with_fallback(df, _u_standardize_categories, fallback if callable(fallback) else None)
def coerce_numeric(df: pd.DataFrame) -> pd.DataFrame:
    fallback = globals().get("_fallback_coerce_numeric")
    return _apply_step_with_fallback(df, _u_coerce_numeric, fallback if callable(fallback) else None)
def deduplicate_rows(df: pd.DataFrame) -> pd.DataFrame:
    fallback = globals().get("_fallback_deduplicate_rows")
    return _apply_step_with_fallback(df, _u_deduplicate_rows, fallback if callable(fallback) else None)
def impute_simple(df: pd.DataFrame, exclude_cols: Optional[List[str]] = None) -> pd.DataFrame:
    if callable(_u_impute_simple):
        try:
            out = _u_impute_simple(df, exclude_cols=exclude_cols)  # type: ignore
            if isinstance(out, pd.DataFrame):
                return out
        except Exception:
            pass
    return _fallback_impute_simple(df, exclude_cols=exclude_cols)
def numeric_cols(df: pd.DataFrame) -> List[str]:
    if callable(_u_numeric_cols):
        try:
            out = _u_numeric_cols(df)  # type: ignore
            if isinstance(out, list):
                return out
        except Exception:
            pass
    return _fallback_numeric_cols(df)
def detect_pii_columns(df: pd.DataFrame) -> List[str]:
    cols: List[str] = []
    if callable(_u_detect_pii_columns):
        try:
            tmp = _u_detect_pii_columns(df)  # type: ignore
            if isinstance(tmp, list):
                cols = tmp
        except Exception:
            cols = []
    if not cols:
        cols = _fallback_detect_pii_columns(df)
    seen = set()
    out: List[str] = []
    for c in cols:
        sc = str(c)
        if sc not in seen:
            out.append(sc)
            seen.add(sc)
    return out
def anonymize_columns(df: pd.DataFrame, cols: List[str], salt: str = "") -> pd.DataFrame:
    if callable(_u_anonymize_columns):
        try:
            out = _u_anonymize_columns(df, cols, salt=salt)  # type: ignore
            if isinstance(out, pd.DataFrame):
                return out
        except Exception:
            pass
    return _fallback_anonymize_columns(df, cols, salt=salt)
def encode_categoricals(df: pd.DataFrame) -> Tuple[pd.DataFrame, List[str]]:
    if callable(_u_encode_categoricals):
        try:
            out_df, out_cols = _u_encode_categoricals(df)  # type: ignore
            if isinstance(out_df, pd.DataFrame):
                if not out_cols:
                    fb_df, fb_cols = _fallback_encode_categoricals(out_df)
                    return fb_df, fb_cols
                return out_df, list(map(str, out_cols))
        except Exception:
            pass
    return _fallback_encode_categoricals(df)
# ================================================================
# Zapier integration (no nested expanders)
# ================================================================
def _safe_post_json(url: str, payload: Dict[str, Any], timeout_s: int = 20):
    url = (url or "").strip()
    if not url:
        return False, "Missing Zapier hook URL."
    if not (url.startswith("https://") or url.startswith("http://")):
        return False, "Hook URL must start with https:// (recommended) or http://."
    try:
        import requests  # type: ignore
        r = requests.post(url, json=payload, timeout=timeout_s)
        if 200 <= int(r.status_code) < 300:
            return True, f"Sent to Zapier. Status: {r.status_code}"
        return False, f"Zapier returned status {r.status_code}: {str(r.text)[:300]}"
    except Exception:
        pass
    try:
        import urllib.request
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url=url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            code = int(getattr(resp, "status", 200))
            if 200 <= code < 300:
                return True, f"Sent to Zapier. Status: {code}"
            return False, f"Zapier returned status {code}."
    except Exception as e:
        return False, f"Failed to send to Zapier: {e}"
def _render_zapier_section_files(ss: Dict[str, Any]) -> None:
    """
    IMPORTANT: This function MUST NOT create an expander, because it is called
    inside an expander in app(). (Streamlit forbids nested expanders.)
    """
    st.markdown("### Zapier Integration")
    st.caption(
        "Send cleaned data into a Zapier workflow using Webhooks by Zapier (Catch Hook). "
        "You can route metadata, a JSON row sample, or a small base64 CSV."
    )
    c1, c2 = st.columns(2)
    with c1:
        if hasattr(st, "link_button"):
            st.link_button("Open Zapier", "https://zapier.com/")
        else:
            st.markdown("[Open Zapier](https://zapier.com/)")
    with c2:
        if hasattr(st, "link_button"):
            st.link_button("Zapier Webhooks (Catch Hook)", "https://zapier.com/apps/webhook/integrations")
        else:
            st.markdown("[Zapier Webhooks (Catch Hook)](https://zapier.com/apps/webhook/integrations)")
    st.markdown(
        """
**How it works**
1) In Zapier, create a Zap
2) Trigger: **Webhooks by Zapier → Catch Hook**
3) Paste the hook URL below
4) Click **Send cleaned data to Zapier**
"""
    )
    payload = _get_cleaned_payload_for_active_project(ss) or {}
    meta = _as_dict(payload.get("meta"))
    cleaned_csv = payload.get("csv_bytes")
    df_current = _get_active_df(ss)
    ss["prep_zapier_hook_url"] = st.text_input(
        "Zapier Catch Hook URL",
        value=str(ss.get("prep_zapier_hook_url") or ""),
        key="files_prep_zapier_hook_url",
    )
    mode_options = ["Metadata only", "Rows (JSON records)", "CSV file (base64; size-capped)"]
    current_mode = str(ss.get("prep_zapier_mode") or "Metadata only")
    if current_mode not in mode_options:
        current_mode = "Metadata only"
    mode = st.selectbox(
        "What to send",
        mode_options,
        index=mode_options.index(current_mode),
        key="files_prep_zapier_mode_select",
    )
    ss["prep_zapier_mode"] = mode
    if mode == "Rows (JSON records)":
        ss["prep_zapier_max_rows"] = int(
            st.number_input(
                "Max rows to send",
                min_value=1,
                max_value=1000,
                value=int(ss.get("prep_zapier_max_rows") or 200),
                step=25,
                key="files_prep_zapier_max_rows",
            )
        )
    if not isinstance(cleaned_csv, (bytes, bytearray)) or len(cleaned_csv) == 0:
        st.info("Run Cleaning to generate a cleaned dataset before sending to Zapier.")
        return
    ds_name = str(meta.get("dataset_name") or ss.get("active_dataset") or "dataset")
    st.caption(f"Ready to send: {ds_name} ({meta.get('rows', '—')} rows × {meta.get('cols', '—')} cols)")
    if st.button("Send cleaned data to Zapier", key="files_prep_send_to_zapier_btn"):
        hook_url = str(ss.get("prep_zapier_hook_url") or "").strip()
        zap_payload: Dict[str, Any] = {
            "event": "amstat.cleaned_data",
            "dataset_name": ds_name,
            "timestamp": meta.get("timestamp"),
            "rows": meta.get("rows"),
            "cols": meta.get("cols"),
            "csv_bytes": meta.get("csv_bytes"),
            "csv_sha256": meta.get("csv_sha256"),
            "mode": mode,
        }
        if mode == "Rows (JSON records)":
            n = int(ss.get("prep_zapier_max_rows") or 200)
            if isinstance(df_current, pd.DataFrame) and not df_current.empty:
                try:
                    zap_payload["records"] = df_current.head(n).to_dict(orient="records")
                    zap_payload["record_count_sent"] = int(min(n, len(df_current)))
                except Exception as e:
                    st.error(f"Failed to build JSON records payload: {e}")
                    return
            else:
                st.error("Cleaned dataframe is unavailable in memory. Re-run Cleaning.")
                return
        elif mode == "CSV file (base64; size-capped)":
            max_bytes = 1_000_000
            if int(len(bytes(cleaned_csv))) > max_bytes:
                st.error(
                    "CSV is too large for base64 webhook mode. "
                    "Use 'Metadata only' or 'Rows (JSON records)'."
                )
                return
            zap_payload["csv_base64"] = base64.b64encode(bytes(cleaned_csv)).decode("utf-8")
        ok, msg = _safe_post_json(hook_url, zap_payload)
        ss["prep_zapier_last_status"] = {"ok": bool(ok), "message": msg, "when": datetime.utcnow().isoformat() + "Z"}
        if ok:
            st.success(msg)
        else:
            st.error(msg)
    last = ss.get("prep_zapier_last_status")
    if isinstance(last, dict) and last.get("message"):
        st.caption(f"Last send: {last.get('when', '—')} • {last.get('message')}")
# ================================================================
# PAGE ENTRYPOINT
# ================================================================
def app() -> None:
    ss = st.session_state
    user = ss.get("current_user")
    ss.setdefault("df_ready", None)
    ss.setdefault("df", None)
    ss.setdefault("datasets", {})
    ss.setdefault("active_dataset", None)
    ss.setdefault("prep_cleaned_payloads", {})
    ss.setdefault("prep_last_clean_report_by_project", {})
    ss.setdefault("prep_cleaned_csv_bytes", None)
    ss.setdefault("prep_cleaned_xlsx_bytes", None)
    ss.setdefault("prep_cleaned_meta", None)
    ss.setdefault("prep_last_clean_report", None)
    ss.setdefault("prep_zapier_hook_url", "")
    ss.setdefault("prep_zapier_mode", "Metadata only")
    ss.setdefault("prep_zapier_max_rows", 200)
    ss.setdefault("prep_zapier_last_status", None)
    ss.setdefault("files_pending_upload_df", None)
    ss.setdefault("files_pending_upload_name", None)
    ss.setdefault("files_pending_upload_dataset_name", None)
    ss.setdefault("files_pending_upload_token", None)
    ss.setdefault("files_uploader_epoch", 0)
    ss.setdefault("files_pending_upload_source_label", None)
    ss.setdefault("files_source_system", _default_upload_source_label())
    ss.setdefault("files_connector_candidates", {})
    ss.setdefault("files_connector_candidate_names", [])
    ss.setdefault("files_connector_selected_name", None)
    ss.setdefault("files_connector_notes", [])
    ss.setdefault("files_connector_errors", [])
    ss.setdefault("files_connector_parse_token", None)
    ss.setdefault("shared_workspace_projects", [])
    ss.setdefault("active_project_owner", user)
    ss.setdefault("active_project_role", "Owner")
    ss.setdefault("active_project_is_shared", False)
    st.title("📁 Files")
    st.caption("Create and manage projects. Each project stores its own data, analyses, and dashboards.")
    st.caption(f"Cleaning helpers: {_PREP_HELPERS_SOURCE}")
    if not ss.get("login_complete") or not user:
        st.error("Please log in first.")
        return
    c_new, c_hint = st.columns([1, 3])
    if c_new.button("➕ New project", use_container_width=True, key="files_new_project_btn"):
        ss["files_show_new_project"] = True
    c_hint.info(
        "Tip: Create a project first, then upload data to that project. "
        "Everything you do afterward (analyses, dashboards, publications) stays inside that project."
    )
    if ss.get("files_show_new_project", False):
        with st.expander("Create a new project", expanded=True):
            name = st.text_input("Project name", value="", key="files_new_project_name")
            a, b = st.columns(2)
            if a.button("Create", use_container_width=True, key="files_create_project_confirm"):
                proj = create_project_for_user(user, name.strip() or "New Project")
                _reset_files_state_for_project_switch(ss)
                load_project_into_session(user, proj["project_id"], ss=ss)
                _set_loaded_project_context(
                    ss,
                    owner_username=user,
                    project_id=proj["project_id"],
                    project_name=str(proj.get("name") or "New Project"),
                    role="Owner",
                    is_shared=False,
                )
                ss["files_project_selectbox"] = _project_option_key(user, proj["project_id"])
                ss["files_show_new_project"] = False
                st.success(f"Created and opened: {proj['name']}")
                safe_rerun()
            if b.button("Cancel", use_container_width=True, key="files_create_project_cancel"):
                ss["files_show_new_project"] = False
                safe_rerun()
    st.markdown("---")
    projects = _combined_project_entries(ss, str(user))
    if not projects:
        st.warning("No projects are available yet. Create a new project or wait for a shared project to be added.")
        return
    project_keys = [str(p.get("key") or "") for p in projects if str(p.get("key") or "").strip()]
    labels = {str(p.get("key") or ""): str(p.get("label") or str(p.get("project_name") or p.get("project_id") or "Project")) for p in projects}
    current_owner = _active_project_owner_username(ss)
    current_pid = str(ss.get("active_project_id") or "").strip()
    current_key = _project_option_key(current_owner, current_pid) if current_pid else ""
    default_index = 0
    if current_key and current_key in project_keys:
        default_index = project_keys.index(current_key)
    else:
        shared_indices = [idx for idx, item in enumerate(projects) if bool(item.get("is_shared"))]
        if shared_indices:
            default_index = shared_indices[0]
    selected_key = st.selectbox(
        "Open project",
        project_keys,
        index=default_index,
        format_func=lambda key: labels.get(key, key),
        key="files_project_selectbox",
    )
    selected_entry = next((p for p in projects if str(p.get("key") or "") == str(selected_key)), None)
    if selected_entry and str(selected_key or "") != str(current_key or ""):
        try:
            if current_pid and _can_edit_active_project(ss):
                save_session_to_project(_active_project_save_user(ss), current_pid, ss=ss, save_df=True)
        except Exception:
            pass
        selected_owner = str(selected_entry.get("owner_username") or user).strip()
        selected_pid = str(selected_entry.get("project_id") or "").strip()
        selected_name = str(selected_entry.get("project_name") or selected_pid).strip()
        selected_role = _normalize_role_name(selected_entry.get("role") or ("Viewer" if selected_entry.get("is_shared") else "Owner"))
        selected_shared = bool(selected_entry.get("is_shared"))
        _reset_files_state_for_project_switch(ss)
        ok = load_project_into_session(selected_owner, selected_pid, ss=ss)
        if ok:
            _set_loaded_project_context(
                ss,
                owner_username=selected_owner,
                project_id=selected_pid,
                project_name=selected_name,
                role=selected_role,
                is_shared=selected_shared,
            )
            st.success("Project opened.")
            safe_rerun()
        else:
            st.error("Could not open project.")
            st.code(traceback.format_exc())
    st.markdown("---")
    active_project_name = str(ss.get('active_project_name') or 'Untitled')
    active_owner = _active_project_owner_username(ss)
    active_role = _active_project_role_name(ss)
    shared_active = _is_shared_project_session_local(ss)
    can_edit_active = _can_edit_active_project(ss)
    st.subheader(f"📌 Active project: {active_project_name}")
    if shared_active and active_owner:
        if can_edit_active:
            st.info(f"Shared project owner: **{active_owner}** · your role: **{active_role}** · edit access enabled")
        else:
            st.info(f"Shared project owner: **{active_owner}** · your role: **{active_role}** · read-only access")
    df_project = _get_active_df(ss)
    if isinstance(df_project, pd.DataFrame) and not df_project.empty:
        st.success(f"Dataset loaded: {df_project.shape[0]:,} rows × {df_project.shape[1]:,} columns")
    else:
        st.info("No dataset loaded for this project yet. Upload a CSV or Excel file below.")
    st.markdown("### Upload data to this project")
    st.caption(
        "Mobile tip: On iPhone/iPad, tap **Browse** and choose a file from the Files app "
        "(iCloud Drive / On My iPhone / Downloads)."
    )
    st.caption("For qualitative data (e.g., interviews), go to Analysis, then click Qualitative coding.")
    if not can_edit_active:
        st.warning(
            "This shared project is read-only for your role. You can open the project, view its files, dashboards, and publications, "
            "but you cannot upload new data or save changes."
        )
    source_label = _default_upload_source_label()
    ss["files_source_system"] = source_label
    st.caption(
        "Upload a local file or a downloaded export file from another system. "
        "If your data lives in Google Workspace, Salesforce, or another platform, "
        "download/export it there first, then upload the file here."
    )
    st.caption("Accepted upload types: CSV, TSV, TXT, Excel, JSON, or ZIP export files.")
    if not _CONNECTOR_UPLOADS_AVAILABLE:
        st.warning(
            "Connector helper module is unavailable. The Files page will still accept local CSV/TSV/TXT/Excel uploads, "
            f"but JSON/ZIP connector parsing is disabled. Import error: {_CONNECTOR_IMPORT_ERROR}"
        )
    pid = _active_project_id(ss) or "no_project"
    epoch = int(ss.get("files_uploader_epoch") or 0)
    uploader_key = f"files_uploader_{pid}_{epoch}"
    with st.expander("Need help uploading?", expanded=False):
        if st.button("Reset upload control", use_container_width=True, key=f"files_reset_uploader_{pid}"):
            ss["files_uploader_epoch"] = int(ss.get("files_uploader_epoch") or 0) + 1
            _clear_files_pending_upload(ss)
            _clear_connector_candidate_state(ss)
            safe_rerun()
        st.caption(
            "If a new project was just created/opened and the upload control is unresponsive, reset it here."
        )
        st.caption("If a file is very large, Streamlit may reject it based on the server's max upload size.")
        st.caption(
            "This page accepts local uploads and downloaded export files. It does not initiate direct imports from third-party platforms from this screen."
        )
    # NOTE: type=None is intentional. Some mobile browsers hide files when we strictly
    # filter by extension. We validate/parse the file after upload.
    up = None
    if can_edit_active:
        up = st.file_uploader(
            "Upload a dataset or downloaded export file (CSV / TSV / TXT / Excel / JSON / ZIP)",
            type=None,
            key=uploader_key,
        )
    if up is not None:
        raw_filename = str(getattr(up, "name", "") or "uploaded_file")
        raw_bytes = up.getvalue() or b""
        if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
            st.error("Uploaded file is empty or unreadable.")
            st.stop()
        sig = _quick_upload_signature(raw_filename, bytes(raw_bytes))
        parse_token = f"{source_label}|{sig}"
        if ss.get("files_connector_parse_token") != parse_token:
            _clear_connector_candidate_state(ss)
            candidates, notes, errors = _parse_upload_candidates_for_files_page(
                raw_filename,
                bytes(raw_bytes),
                source_label=source_label,
            )
            ss["files_connector_parse_token"] = parse_token
            ss["files_connector_candidates"] = candidates
            ss["files_connector_candidate_names"] = list(candidates.keys())
            ss["files_connector_selected_name"] = (
                list(candidates.keys())[0] if candidates else None
            )
            ss["files_connector_notes"] = notes
            ss["files_connector_errors"] = errors
            if not candidates:
                _clear_files_pending_upload(ss)
        errors = [str(x) for x in _as_list(ss.get("files_connector_errors")) if str(x).strip()]
        for err in errors:
            st.error(err)
        candidates = _as_dict(ss.get("files_connector_candidates"))
        candidate_names = [
            str(x) for x in _as_list(ss.get("files_connector_candidate_names")) if str(x).strip()
        ]
        notes = [str(x) for x in _as_list(ss.get("files_connector_notes")) if str(x).strip()]
        if candidate_names:
            default_candidate = str(ss.get("files_connector_selected_name") or "")
            default_index = candidate_names.index(default_candidate) if default_candidate in candidate_names else 0
            if len(candidate_names) > 1:
                selected_name = st.selectbox(
                    "Choose dataset from this upload",
                    candidate_names,
                    index=default_index,
                    key=f"{uploader_key}_dataset_select",
                )
                st.info("This upload contains multiple datasets. Choose one dataset to stage for cleaning.")
            else:
                selected_name = candidate_names[0]
                st.caption(f"Detected dataset: **{selected_name}**")
            ss["files_connector_selected_name"] = selected_name
            df_new = candidates.get(selected_name)
            if isinstance(df_new, pd.DataFrame):
                stage_token = f"{parse_token}|{selected_name}"
                _stage_pending_upload(
                    ss,
                    df=df_new,
                    raw_filename=raw_filename,
                    dataset_name=selected_name,
                    source_label=source_label,
                    token=stage_token,
                )
                if df_new.empty:
                    st.warning("Uploaded file loaded, but it contains no rows.")
                else:
                    st.success(
                        f"Ready: {selected_name} • {df_new.shape[0]:,} rows × {df_new.shape[1]:,} columns"
                    )
                st.caption("Upload source: local file / downloaded export")
            for note in notes[:12]:
                st.info(note)
            if len(notes) > 12:
                st.caption(f"Additional import notes not shown: {len(notes) - 12}")
            st.info(
                "Upload staged. Scroll down to **🧹 Prepare / Clean Data** and click "
                "**Run Cleaning + Save to project**."
            )
    st.markdown("---")
    st.subheader("🧹 Prepare / Clean Data (on Files page)")
    pending_df = ss.get("files_pending_upload_df")
    pending_name = ss.get("files_pending_upload_name")
    df_current = _get_active_df(ss)
    sources: List[str] = []
    if isinstance(pending_df, pd.DataFrame) and not pending_df.empty:
        sources.append("Uploaded file (pending)")
    if isinstance(df_current, pd.DataFrame) and not df_current.empty:
        sources.append("Current project dataset")
    if not sources:
        st.info("Upload a dataset above (or load one from the project) to enable cleaning here.")
    else:
        default_source = 0
        if "Uploaded file (pending)" in sources:
            default_source = sources.index("Uploaded file (pending)")
        source = st.radio(
            "Choose what to clean",
            sources,
            index=default_source,
            horizontal=True,
            key="files_prep_source_radio",
        )
        if source == "Uploaded file (pending)":
            df_raw = pending_df if isinstance(pending_df, pd.DataFrame) else None
            ds_name = str(ss.get("files_pending_upload_dataset_name") or (pending_name or "dataset").rsplit(".", 1)[0])
            original_filename = pending_name
        else:
            df_raw = df_current if isinstance(df_current, pd.DataFrame) else None
            ds_name = str(ss.get("active_dataset") or "dataset")
            original_filename = None
        if not isinstance(df_raw, pd.DataFrame) or df_raw.empty:
            st.warning("Selected source is empty or unavailable.")
        else:
            st.caption(f"Selected dataset: **{ds_name}** • {df_raw.shape[0]:,} rows × {df_raw.shape[1]:,} columns")
            with st.expander("Cleaning options", expanded=True):
                c1, c2 = st.columns(2)
                with c1:
                    do_dedupe = st.checkbox("Remove duplicates", True, key="files_prep_do_dedupe")
                    do_replace_missing = st.checkbox("Replace missing values", True, key="files_prep_do_impute")
                with c2:
                    block_demo = st.checkbox(
                        "Skip demographic variables when replacing missing values",
                        True,
                        key="files_prep_block_demo",
                        disabled=not do_replace_missing,
                    )
                st.caption(
                    "If your SEM workflow requires no missing values, keep **Replace missing values** checked. "
                    "If you plan to handle missing values later in SEM software, you can uncheck it."
                )
            if (not can_edit_active) and _is_shared_project_session_local(ss):
                st.info("Viewer access is read-only. Cleaning and saving are disabled for this shared project.")
            if can_edit_active and st.button("Run Cleaning + Save to project", use_container_width=True, key="files_prep_run_cleaning"):
                before = df_raw.copy()
                before_rows, before_cols = int(before.shape[0]), int(before.shape[1])
                prep = before.copy()
                if do_dedupe:
                    prep = deduplicate_rows(prep)
                if do_replace_missing:
                    exclude: List[str] = []
                    if block_demo:
                        exclude = [
                            c
                            for c in prep.columns
                            if str(c).lower() in {"age", "sex", "gender", "race", "ethnicity", "dob", "date_of_birth"}
                        ]
                    prep = impute_simple(prep, exclude_cols=exclude)
                missing_total = None
                missing_cols_count = None
                try:
                    miss = prep.isna()
                    missing_total = int(miss.sum().sum())
                    missing_cols_count = int(miss.any().sum())
                except Exception:
                    pass
                if isinstance(missing_total, int) and missing_total > 0:
                    st.warning(
                        f"Missing values remaining after cleaning: {missing_total:,}"
                        + (f" across {missing_cols_count:,} columns." if isinstance(missing_cols_count, int) else ".")
                    )
                    if not do_replace_missing:
                        st.info("Tip: Enable **Replace missing values** to remove missing values for export.")
                    elif block_demo:
                        st.info(
                            "Tip: You enabled **Skip demographic variables when replacing missing values** — "
                            "missing values may remain in those demographic columns."
                        )
                encoded_cols: List[str] = []
                new_outlier_cols: List[str] = []
                prep = ensure_native(prep.copy())
                ss["active_dataset"] = ds_name
                if not isinstance(ss.get("datasets"), dict):
                    ss["datasets"] = {}
                ss["datasets"][ds_name] = prep.copy()
                _set_df_ready(ss, prep, label="Active dataset (cleaned)")
                _store_cleaned_download_payload(ss, prep, dataset_name=ds_name)
                after_rows, after_cols = int(prep.shape[0]), int(prep.shape[1])
                before_fp = _df_fingerprint(before, n=200)
                after_fp = _df_fingerprint(prep, n=200)
                report = {
                    "when": datetime.utcnow().isoformat() + "Z",
                    "rows_before": before_rows,
                    "cols_before": before_cols,
                    "rows_after": after_rows,
                    "cols_after": after_cols,
                    "duplicates_removed": int(max(0, before_rows - after_rows)) if do_dedupe else 0,
                    "missing_total_after": missing_total,
                    "missing_columns_after": missing_cols_count,
                    "replace_missing_values_enabled": bool(do_replace_missing),
                    "skip_demographic_variables_when_replacing_missing_values": bool(block_demo),
                    "pii_cols": [],
                    "encoded_cols": encoded_cols,
                    "outlier_flag_cols": new_outlier_cols,
                    "sample_fingerprint_before": before_fp,
                    "sample_fingerprint_after": after_fp,
                    "helpers": _PREP_HELPERS_SOURCE,
                    "source": source,
                    "original_filename": original_filename,
                }
                _set_last_clean_report_for_active_project(ss, report)
                ok, msg = _persist_active_project(ss, original_filename=original_filename)
                if ok:
                    st.success(f"Cleaning complete + saved → {after_rows:,} rows × {after_cols:,} columns")
                    if source == "Uploaded file (pending)":
                        ss["files_pending_upload_df"] = None
                        ss["files_pending_upload_name"] = None
                        ss["files_pending_upload_dataset_name"] = None
                        ss["files_pending_upload_token"] = None
                else:
                    st.success(f"Cleaning complete → {after_rows:,} rows × {after_cols:,} columns")
                    st.warning(msg)
                if (before_fp is not None) and (after_fp is not None) and before_fp == after_fp:
                    st.info(
                        "Note: The first 200 rows appear identical before vs after cleaning. "
                        "If you expected changes, your selected steps may not apply to this dataset."
                    )
                with st.expander("Cleaning report", expanded=False):
                    st.write(_get_last_clean_report_for_active_project(ss) or {})
            _render_cleaned_download_buttons(ss, widget_prefix=_download_widget_prefix(ss, base="files_prep"))
            with st.expander("Zapier (optional)", expanded=False):
                _render_zapier_section_files(ss)
    st.markdown("---")
    st.markdown("### Go to")
    c1, c2, c3 = st.columns(3)
    if c1.button("Analysis", use_container_width=True, key="files_go_analysis"):
        ss["page"] = "analysis_menu"
        safe_rerun()
    if c2.button("Dashboard", use_container_width=True, key="files_go_dashboard"):
        ss["page"] = "dashboard"
        safe_rerun()
    if c3.button("Save/Export", use_container_width=True, key="files_go_save"):
        ss["page"] = "save"
        safe_rerun()
    st.markdown("---")
    st.markdown("## 📦 Publications in this project")
    pubs = _as_list(ss.get("dash_publications"))
    if not pubs:
        st.info("No publications yet. Publish from analysis pages or the Dashboard Builder.")
    else:
        st.write(f"Publications: **{len(pubs)}**")
        for p in pubs[:15]:
            if not isinstance(p, dict):
                continue
            st.markdown(
                f"- **{p.get('title','Publication')}** · {p.get('published_at','')} · source: `{p.get('source_page','')}`"
            )
    try:
        if ss.get("active_project_id") and _can_edit_active_project(ss):
            autosave_project_if_needed(_active_project_save_user(ss), ss["active_project_id"], ss=ss, min_interval_seconds=10)
    except Exception:
        pass
if __name__ == "__main__":
    app()
