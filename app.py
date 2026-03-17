from __future__ import annotations
# ================================================================
# AVERISYS — PRODUCTION APP SHELL
# ================================================================
import os
import sys
import ssl
import uuid
import smtplib
import importlib
import tempfile
import io
import hashlib
import secrets
import traceback
import shutil
import json
import zipfile
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr, formataddr
import pandas as pd
import streamlit as st
# ------------------------------------------------------------
# PATH FIRST (prevents "Failed to load page" due to utils collisions)
# ------------------------------------------------------------
def _safe_sys_path_insert(p: str) -> None:
    p = os.path.abspath(p)
    if p and os.path.isdir(p) and p not in sys.path:
        sys.path.insert(0, p)
def _purge_conflicting_utils(project_root: str) -> None:
    project_root = os.path.abspath(project_root)
    mod = sys.modules.get("utils")
    if not mod:
        return
    from_ours = False
    f = getattr(mod, "__file__", None)
    if isinstance(f, str) and f:
        try:
            if os.path.abspath(f).startswith(project_root):
                from_ours = True
        except Exception:
            pass
    if not from_ours:
        p = getattr(mod, "__path__", None)
        if p:
            try:
                for pp in list(p):
                    if os.path.abspath(str(pp)).startswith(project_root):
                        from_ours = True
                        break
            except Exception:
                pass
    if from_ours:
        return
    for name in list(sys.modules.keys()):
        if name == "utils" or name.startswith("utils."):
            try:
                del sys.modules[name]
            except Exception:
                pass
try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except Exception:
    HERE = os.getcwd()
ROOT = os.path.abspath(HERE)
UTILS_DIR = os.path.join(ROOT, "utils")
PAGES_DIR = os.path.join(ROOT, "pages_manual")
_safe_sys_path_insert(ROOT)
_safe_sys_path_insert(UTILS_DIR)
_purge_conflicting_utils(ROOT)
# ------------------------------------------------------------
# Safe imports (do NOT crash at import time)
# ------------------------------------------------------------
try:
    from utils.global_formatting import apply_global_chart_style  # type: ignore
except Exception:
    def apply_global_chart_style():  # type: ignore
        return
try:
    from utils.ai_client import ask_ai, ask_ai_stream  # type: ignore
except Exception:
    ask_ai = None
    ask_ai_stream = None
try:
    from utils.users import users_page as _users_page  # type: ignore
except Exception:
    _users_page = None
try:
    from utils.project_store import (
        autosave_project_if_needed,
        load_project_into_session,
        save_session_to_project,
        list_projects_for_user,
    )
except Exception:
    autosave_project_if_needed = None
    load_project_into_session = None
    save_session_to_project = None
    list_projects_for_user = None
def app():
    # ============================================================
    # BRAND
    # ============================================================
    APP_NAME = "Averisys"
    APP_SLUG = "averisys"
    APP_EDITION = APP_SLUG
    PAGES_PACKAGE = "pages_manual"
    st.set_page_config(page_title=APP_NAME, page_icon="📊", layout="wide")
    def _truthy(v) -> bool:
        s = str(v or "").strip().lower()
        return s in ("1", "true", "yes", "y", "on")
    DEBUG_UI = _truthy(os.getenv("AVERISYS_DEBUG_UI")) or _truthy(os.getenv("DEBUG_UI"))
    try:
        if "debug_ui" in st.secrets:
            DEBUG_UI = DEBUG_UI or bool(st.secrets["debug_ui"])
        if "app" in st.secrets and "debug_ui" in st.secrets["app"]:
            DEBUG_UI = DEBUG_UI or bool(st.secrets["app"]["debug_ui"])
    except Exception:
        pass
    st.markdown(
        """
    <style>
    [data-testid="stDecoration"] { display: none !important; }
    [data-testid="stAppDecoration"] { display: none !important; }
    [data-testid="stBalloonsAnimation"] { display: none !important; }
    [data-testid="stMainBlock"] { overflow-x: hidden !important; }
    [data-testid="stSnowAnimation"] { display: none !important; }
    </style>
    """,
        unsafe_allow_html=True,
    )
    # ============================================================
    # PATHS / CONSTANTS
    # ============================================================
    ROOT = os.path.dirname(os.path.abspath(__file__))
    PAGES_DIR = os.path.join(ROOT, PAGES_PACKAGE)
    for _p in (ROOT, os.path.join(ROOT, "utils")):
        try:
            if _p and os.path.isdir(_p) and _p not in sys.path:
                sys.path.insert(0, _p)
        except Exception:
            pass
    PREFERRED_PRIVATE_STORE_DIR = os.path.abspath(os.path.join(ROOT, "pages_manual", "_private_store"))
    def _dir_is_writable(path: str) -> bool:
        try:
            os.makedirs(path, exist_ok=True)
            test_path = os.path.join(path, ".write_test")
            with open(test_path, "w", encoding="utf-8") as f:
                f.write("ok")
            try:
                os.remove(test_path)
            except Exception:
                pass
            return True
        except Exception:
            return False
    def _pick_data_dir():
        candidates = []
        failures = []
        env_dir = str(os.getenv("AVERISYS_DATA_DIR") or "").strip()
        if env_dir:
            candidates.append(env_dir)
        webapp_storage_home = str(os.getenv("WEBAPP_STORAGE_HOME") or "").strip()
        if webapp_storage_home:
            candidates.append(os.path.join(webapp_storage_home, "averisys_data"))
            candidates.append(os.path.join(webapp_storage_home, "pages_manual", "_private_store"))
            candidates.append(os.path.join(webapp_storage_home, PAGES_PACKAGE, "_private_store"))
        candidates.extend(
            [
                "/home/averisys_data",
                "/home/site/wwwroot/pages_manual/_private_store",
                "/home/site/wwwroot/averisys_data",
                os.path.join(ROOT, "pages_manual", "_private_store"),
                os.path.join(ROOT, PAGES_PACKAGE, "_private_store"),
                os.path.join(tempfile.gettempdir(), "averisys_data"),
            ]
        )
        seen = set()
        ordered = []
        for c in candidates:
            c = os.path.abspath(str(c))
            if c not in seen:
                seen.add(c)
                ordered.append(c)
        for cand in ordered:
            try:
                if _dir_is_writable(cand):
                    return cand, failures
                failures.append(f"Not writable: {cand}")
            except Exception as e:
                failures.append(f"{cand} -> {type(e).__name__}: {e}")
        raise RuntimeError(
            "No writable storage directory was found. Checked: " + " | ".join(ordered)
        )
    DATA_DIR, DATA_DIR_FAILURES = _pick_data_dir()
    PRIVATE_STORE_DIR = DATA_DIR
    SIGNUP_CSV = os.path.join(DATA_DIR, "users.csv")
    USERS_XLSX = os.path.join(DATA_DIR, "users.xlsx")
    INVITES_CSV = os.path.join(DATA_DIR, "invites.csv")
    RESETS_CSV = os.path.join(DATA_DIR, "password_resets.csv")
    LEGACY_DIRS = [
        os.path.join(ROOT, PAGES_PACKAGE, "_private_store"),
        os.path.join(ROOT, "pages_manual_business", "_private_store"),
        os.path.join(ROOT, "pages_manual_research", "_private_store"),
        os.path.join(ROOT, "private_store", "business"),
        os.path.join(ROOT, "private_store", "research"),
        os.path.join(ROOT, "private_store", APP_EDITION),
        os.path.join(ROOT, "data"),
        os.path.join(tempfile.gettempdir(), "averisys"),
        tempfile.gettempdir(),
    ]
    def _migrate_legacy_file(old_path: str, new_path: str) -> None:
        if os.path.abspath(old_path) == os.path.abspath(new_path):
            return
        if os.path.exists(old_path) and (not os.path.exists(new_path)):
            os.makedirs(os.path.dirname(new_path), exist_ok=True)
            shutil.copy2(old_path, new_path)
    def _migrate_any_legacy_file(file_name: str, new_path: str) -> None:
        for d in LEGACY_DIRS:
            if not d:
                continue
            old_path = os.path.join(d, file_name)
            try:
                _migrate_legacy_file(old_path, new_path)
            except Exception:
                continue
    _migrate_any_legacy_file("users.csv", SIGNUP_CSV)
    _migrate_any_legacy_file("users.xlsx", USERS_XLSX)
    _migrate_any_legacy_file("invites.csv", INVITES_CSV)
    _migrate_any_legacy_file("password_resets.csv", RESETS_CSV)
    os.environ["AVERISYS_DATA_DIR"] = DATA_DIR
    st.session_state["APP_NAME"] = APP_NAME
    st.session_state["APP_EDITION"] = APP_EDITION
    st.session_state["PAGES_PACKAGE"] = PAGES_PACKAGE
    st.session_state["DATA_DIR"] = DATA_DIR
    st.session_state["PRIVATE_STORE_DIR"] = PRIVATE_STORE_DIR
    st.session_state["SIGNUP_CSV"] = SIGNUP_CSV
    st.session_state["USERS_XLSX"] = USERS_XLSX
    st.session_state["INVITES_CSV"] = INVITES_CSV
    st.session_state["RESETS_CSV"] = RESETS_CSV
    try:
        css_path = os.path.join(ROOT, ".streamlit", "override.css")
        if os.path.exists(css_path):
            st.markdown(
                "<style>" + open(css_path, encoding="utf-8").read() + "</style>",
                unsafe_allow_html=True,
            )
    except Exception:
        pass
    def apply_global_formatting_once():
        if (
            st.session_state.get("login_complete", False)
            and st.session_state.get("g_apply_trigger", False)
        ):
            try:
                apply_global_chart_style()
            except Exception:
                pass
            st.session_state["g_apply_trigger"] = False
    # ============================================================
    # SESSION INITIALIZATION
    # ============================================================
    def init_session():
        ss = st.session_state
        defaults = {
            "login_complete": False,
            "current_user": None,
            "page": "home",
            "df_ready": None,
            "datasets": {},
            "dataset_meta": {},
            "active_dataset": None,
            "email_history": [],
            "mail_log": [],
            "llm_messages_sidebar": [],
            "__smtp_cfg__": {},
            "g_apply_trigger": False,
            "sidebar_ai_file_name": None,
            "sidebar_ai_file_bytes": None,
            "sidebar_ai_file_note": None,
            "show_forgot_password": False,
            "outcome_type": None,
            "dash_title": "My Dashboard",
            "dash_items": [],
            "dash_last_error": None,
            "dash_last_added_id": None,
            "dash_publications": [],
            "active_project_id": None,
            "active_project_name": None,
            "active_project_path": None,
            "__project_autosave_last": 0.0,
            "__project_df_sig": None,
            "__project_dash_sig": None,
            "files_show_new_project": False,
            "pending_invite_token": "",
            "invite_context": None,
            "invite_success": None,
            "invite_error": None,
        }
        for k, v in defaults.items():
            ss.setdefault(k, v)
    init_session()
    # ================================================================
    # ENSURE LOCAL STORAGE EXISTS + SCHEMA NORMALIZATION (Azure-safe)
    # ================================================================
    TRIAL_DAYS = 14
    USER_COLUMNS = [
        "First Name", "Last Name", "Email", "Phone",
        "Username", "Password",
        "Created At", "Trial Ends At", "Plan", "Status",
    ]
    # Keep Password in the storage schema for the current login flow,
    # but exclude it from user-facing workbooks and tables.
    USER_EXPORT_COLUMNS = [c for c in USER_COLUMNS if c != "Password"]
    USER_INPUT_COLUMNS = ["First Name", "Last Name", "Email", "Phone", "Username"]
    INVITE_COLUMNS = [
        "dashboard",
        "email",
        "role",
        "inviter",
        "owner_username",
        "project_id",
        "project_name",
        "note",
        "token",
        "status",
        "invited_at",
    ]
    RESET_COLUMNS = [
        "username",
        "email",
        "code_hash",
        "expires_at",
        "status",
        "requested_at",
    ]
    def _normalize_key(s: str) -> str:
        return "".join(ch for ch in str(s).lower() if ch.isalnum())
    def _read_csv_str(path: str) -> pd.DataFrame:
        try:
            if not os.path.exists(path):
                return pd.DataFrame()
            return pd.read_csv(path, dtype=str, keep_default_na=False)
        except Exception:
            return pd.DataFrame()
    def _read_excel_str(path: str, sheet_name: str | None = None) -> pd.DataFrame:
        try:
            if not os.path.exists(path):
                return pd.DataFrame()
            df = pd.read_excel(path, sheet_name=sheet_name, dtype=str)
            if isinstance(df, dict):
                df = next(iter(df.values()), pd.DataFrame())
            return df.fillna("")
        except Exception:
            return pd.DataFrame()
    def _write_csv_str(df: pd.DataFrame, path: str) -> None:
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp_path = f"{path}.tmp"
            df.to_csv(tmp_path, index=False)
            os.replace(tmp_path, path)
        except Exception:
            pass
    def _write_users_excel(df: pd.DataFrame) -> None:
        try:
            user_df = _normalize_users_df(df)
            login_df = user_df[USER_INPUT_COLUMNS].copy()
            full_df = user_df[USER_EXPORT_COLUMNS].copy()
            os.makedirs(os.path.dirname(USERS_XLSX), exist_ok=True)
            tmp_path = f"{USERS_XLSX}.tmp"
            try:
                with pd.ExcelWriter(tmp_path, engine="openpyxl") as writer:
                    login_df.to_excel(writer, sheet_name="Login_Users", index=False)
                    full_df.to_excel(writer, sheet_name="Users_Full", index=False)
            except Exception:
                with pd.ExcelWriter(tmp_path) as writer:
                    login_df.to_excel(writer, sheet_name="Login_Users", index=False)
                    full_df.to_excel(writer, sheet_name="Users_Full", index=False)
            os.replace(tmp_path, USERS_XLSX)
        except Exception:
            pass
    def _coalesce_alias_into(df: pd.DataFrame, canonical: str, aliases: list[str]) -> pd.DataFrame:
        if df is None or df.empty:
            if canonical not in (df.columns if df is not None else []):
                try:
                    df[canonical] = ""
                except Exception:
                    pass
            return df
        cols_norm = {_normalize_key(c): c for c in df.columns}
        def _actual(cand: str) -> str | None:
            return cols_norm.get(_normalize_key(cand))
        canonical_actual = _actual(canonical) or (canonical if canonical in df.columns else None)
        found_aliases = []
        for a in aliases:
            ac = _actual(a)
            if ac and ac not in found_aliases and ac != canonical_actual:
                found_aliases.append(ac)
        if canonical not in df.columns:
            if canonical_actual and canonical_actual in df.columns and canonical_actual != canonical:
                df.rename(columns={canonical_actual: canonical}, inplace=True)
            elif found_aliases:
                df.rename(columns={found_aliases[0]: canonical}, inplace=True)
                found_aliases = found_aliases[1:]
        if canonical in df.columns and found_aliases:
            df[canonical] = df[canonical].astype(str)
            for a in found_aliases:
                try:
                    df[a] = df[a].astype(str)
                    blank = df[canonical].astype(str).str.strip().eq("")
                    if blank.any():
                        df.loc[blank, canonical] = df.loc[blank, a].astype(str)
                    df.drop(columns=[a], inplace=True)
                except Exception:
                    continue
        return df
    def _normalize_users_df(df: pd.DataFrame) -> pd.DataFrame:
        if df is None:
            return pd.DataFrame(columns=USER_COLUMNS)
        df = df.copy()
        try:
            df.columns = [str(c).strip() for c in df.columns]
        except Exception:
            pass
        df = _coalesce_alias_into(df, "First Name", ["first_name", "firstname", "givenname", "given_name", "first"])
        df = _coalesce_alias_into(df, "Last Name", ["last_name", "lastname", "surname", "familyname", "family_name", "last"])
        df = _coalesce_alias_into(df, "Email", ["email", "e-mail", "email_address", "emailaddress", "emailaddr"])
        df = _coalesce_alias_into(df, "Phone", ["phone", "phone_number", "phonenumber", "mobile", "cell"])
        df = _coalesce_alias_into(df, "Username", ["username", "user", "login", "user_id", "userid"])
        df = _coalesce_alias_into(df, "Password", ["password", "pwd", "pass"])
        # Trial / subscription metadata
        df = _coalesce_alias_into(
            df,
            "Created At",
            ["created_at", "createdat", "created", "created_on", "createdon", "signup_at", "signed_up_at"],
        )
        df = _coalesce_alias_into(
            df,
            "Trial Ends At",
            ["trial_ends_at", "trialendsat", "trial_end", "trial_end_at", "trial_end_date", "trialend", "trial_end_on"],
        )
        df = _coalesce_alias_into(df, "Plan", ["plan", "tier", "subscription", "subscription_plan"])
        df = _coalesce_alias_into(df, "Status", ["status", "account_status", "state", "account_state"])
        for col in USER_COLUMNS:
            if col not in df.columns:
                df[col] = ""
        try:
            df = df.fillna("")
            df["Email"] = df["Email"].astype(str).str.strip()
            df["Username"] = df["Username"].astype(str).str.strip()
            df["First Name"] = df["First Name"].astype(str).str.strip()
            df["Last Name"] = df["Last Name"].astype(str).str.strip()
            df["Phone"] = df["Phone"].astype(str).str.strip()
            df["Password"] = df["Password"].astype(str)
            df["Created At"] = df["Created At"].astype(str).str.strip()
            df["Trial Ends At"] = df["Trial Ends At"].astype(str).str.strip()
            df["Plan"] = df["Plan"].astype(str).str.strip()
            df["Status"] = df["Status"].astype(str).str.strip()
        except Exception:
            pass
        # Defaults + automatic trial window fill
        now_utc = datetime.utcnow()
        now_s = now_utc.isoformat(timespec="seconds")
        try:
            plan_blank = df["Plan"].astype(str).str.strip().eq("")
            if plan_blank.any():
                df.loc[plan_blank, "Plan"] = "trial"
        except Exception:
            pass
        try:
            status_blank = df["Status"].astype(str).str.strip().eq("")
            if status_blank.any():
                df.loc[status_blank, "Status"] = "active"
        except Exception:
            pass
        try:
            created_blank = df["Created At"].astype(str).str.strip().eq("")
            if created_blank.any():
                df.loc[created_blank, "Created At"] = now_s
        except Exception:
            pass
        def _calc_trial_end(created_s: str) -> str:
            try:
                dt = datetime.fromisoformat(str(created_s).strip())
            except Exception:
                dt = now_utc
            return (dt + timedelta(days=TRIAL_DAYS)).isoformat(timespec="seconds")
        try:
            end_blank = df["Trial Ends At"].astype(str).str.strip().eq("")
            is_trial = df["Plan"].astype(str).str.lower().str.strip().eq("trial")
            need = end_blank & is_trial
            if need.any():
                df.loc[need, "Trial Ends At"] = df.loc[need, "Created At"].apply(_calc_trial_end)
        except Exception:
            pass
        return df[USER_COLUMNS]
    def _read_users_store() -> pd.DataFrame:
        df = _read_csv_str(SIGNUP_CSV)
        if df is None or df.empty:
            df = _read_excel_str(USERS_XLSX, sheet_name="Users_Full")
            if df is None or df.empty:
                df = _read_excel_str(USERS_XLSX, sheet_name="Login_Users")
        return _normalize_users_df(df)
    def _normalize_invites_df(df: pd.DataFrame) -> pd.DataFrame:
        if df is None:
            return pd.DataFrame(columns=INVITE_COLUMNS)
        df = df.copy()
        try:
            df.columns = [str(c).strip() for c in df.columns]
        except Exception:
            pass
        for col in INVITE_COLUMNS:
            if col not in df.columns:
                df[col] = ""
        try:
            df = df.fillna("")
            df["email"] = df["email"].astype(str).str.strip()
            df["dashboard"] = df["dashboard"].astype(str).str.strip()
            df["status"] = df["status"].astype(str).str.strip()
            df["owner_username"] = df["owner_username"].astype(str).str.strip()
            df["project_id"] = df["project_id"].astype(str).str.strip()
            df["project_name"] = df["project_name"].astype(str).str.strip()
        except Exception:
            pass
        return df[INVITE_COLUMNS]
    def _normalize_resets_df(df: pd.DataFrame) -> pd.DataFrame:
        if df is None:
            return pd.DataFrame(columns=RESET_COLUMNS)
        df = df.copy()
        try:
            df.columns = [str(c).strip() for c in df.columns]
        except Exception:
            pass
        for col in RESET_COLUMNS:
            if col not in df.columns:
                df[col] = ""
        try:
            df = df.fillna("")
            df["username"] = df["username"].astype(str).str.strip()
            df["email"] = df["email"].astype(str).str.strip()
            df["status"] = df["status"].astype(str).str.strip()
        except Exception:
            pass
        return df[RESET_COLUMNS]
    st.session_state["PRIVATE_STORE_ERROR"] = ""
    st.session_state["DATA_DIR_FAILURES"] = DATA_DIR_FAILURES
    try:
        os.makedirs(os.path.dirname(SIGNUP_CSV), exist_ok=True)
        users_df = _read_users_store()
        if users_df is None or users_df.empty:
            users_df = pd.DataFrame(columns=USER_COLUMNS)
        _write_csv_str(users_df, SIGNUP_CSV)
        _write_users_excel(users_df)
        if not os.path.exists(INVITES_CSV):
            _write_csv_str(pd.DataFrame(columns=INVITE_COLUMNS), INVITES_CSV)
        else:
            _write_csv_str(_normalize_invites_df(_read_csv_str(INVITES_CSV)), INVITES_CSV)
        if not os.path.exists(RESETS_CSV):
            _write_csv_str(pd.DataFrame(columns=RESET_COLUMNS), RESETS_CSV)
        else:
            _write_csv_str(_normalize_resets_df(_read_csv_str(RESETS_CSV)), RESETS_CSV)
    except Exception as e:
        st.session_state["PRIVATE_STORE_ERROR"] = f"{type(e).__name__}: {e}"
    # ================================================================
    # SMTP HELPERS
    # ================================================================
    def _smtp_cfg():
        cfg, ss = {}, st.session_state
        if ss.get("__smtp_cfg__"):
            try:
                cfg.update(dict(ss["__smtp_cfg__"]))
            except Exception:
                pass
        try:
            if "smtp" in st.secrets:
                cfg.update(dict(st.secrets["smtp"]))
        except Exception:
            pass
        cfg.setdefault("port", 587)
        cfg.setdefault("tls", True)
        cfg.setdefault("ssl", False)
        cfg.setdefault("timeout", 20)
        return cfg
    def _build_email_attachments(include_sheet: bool = True, include_pdf: bool = False):
        atts = []
        df = st.session_state.get("df_ready")
        if include_sheet and isinstance(df, pd.DataFrame) and not df.empty:
            try:
                buf = io.BytesIO()
                with pd.ExcelWriter(buf, engine="openpyxl") as writer:
                    df.to_excel(writer, index=False, sheet_name="data")
                atts.append({
                    "filename": "dataset.xlsx",
                    "mime": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    "data": buf.getvalue(),
                })
            except Exception:
                pass
        if include_pdf:
            atts.append({
                "filename": "report.pdf",
                "mime": "application/pdf",
                "data": b"%PDF-1.4\n% AVERISYS Placeholder PDF\n",
            })
        return atts
    def _brand_sender_address(sender_value: str, brand_name: str) -> str:
        name, email_addr = parseaddr(str(sender_value or "").strip())
        brand_name = str(brand_name or APP_NAME).strip() or APP_NAME
        if email_addr:
            return formataddr((brand_name, email_addr))
        raw = str(sender_value or "").strip()
        return formataddr((brand_name, raw)) if raw else brand_name
    def _send_email_smtp(subject, body, recipients, attachments=None):
        cfg = _smtp_cfg()
        host = cfg.get("host")
        if not host:
            raise RuntimeError("SMTP host missing in configuration (st.secrets['smtp']['host']).")
        port = int(cfg.get("port", 587))
        user = cfg.get("user")
        pwd = cfg.get("password")
        sender = cfg.get("sender") or user
        if not sender:
            raise RuntimeError("SMTP sender missing. Set smtp.sender or smtp.user in secrets.")
        timeout = int(cfg.get("timeout", 20))
        use_ssl = bool(cfg.get("ssl", False)) or port == 465
        use_tls = bool(cfg.get("tls", True)) and (not use_ssl)
        msg = EmailMessage()
        msg["From"] = _brand_sender_address(sender, APP_NAME)
        msg["To"] = ", ".join([r for r in recipients if r])
        msg["Subject"] = subject
        msg.set_content(body or "")
        if attachments:
            for a in attachments:
                try:
                    maintype, subtype = str(a["mime"]).split("/", 1)
                    msg.add_attachment(
                        a["data"],
                        maintype=maintype,
                        subtype=subtype,
                        filename=str(a.get("filename", "attachment")),
                    )
                except Exception:
                    continue
        tls_ctx = ssl.create_default_context()
        if use_ssl:
            server = smtplib.SMTP_SSL(host, port, timeout=timeout, context=tls_ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=timeout)
        with server:
            if use_tls:
                server.starttls(context=tls_ctx)
            if user and pwd:
                server.login(user, pwd)
            server.send_message(msg)
    # ================================================================
    # INVITE MANAGEMENT
    # ================================================================
    def _invites_load():
        df = _read_csv_str(INVITES_CSV)
        df = _normalize_invites_df(df)
        return df
    def _invites_append(rows):
        df = _invites_load()
        try:
            df = pd.concat([df, pd.DataFrame(rows)], ignore_index=True)
            _write_csv_str(_normalize_invites_df(df), INVITES_CSV)
        except Exception:
            pass
    def _invites_revoke(dashboard, emails):
        df = _invites_load()
        if df.empty:
            return
        try:
            emails = [e.strip().lower() for e in (emails or []) if str(e).strip()]
            mask = (df["dashboard"].astype(str) == str(dashboard)) & (df["email"].astype(str).str.lower().isin(emails))
            df.loc[mask, "status"] = "revoked"
            _write_csv_str(_normalize_invites_df(df), INVITES_CSV)
        except Exception:
            pass
    def _invite_link(token):
        from urllib.parse import urlparse, urlunparse, urlencode, parse_qsl
        # Prefer explicit base URL configuration for emailed invite links.
        # You can set either:
        #   - env var AVERISYS_APP_BASE_URL (recommended for deployments)
        #   - secrets.toml:
        #       [app_base_url]
        #       url = "https://app.averisysanalytics.com"  (or your deployed URL)
        base = (os.getenv("AVERISYS_APP_BASE_URL") or os.getenv("APP_BASE_URL") or "").strip().rstrip("/")
        if not base:
            try:
                if "app_base_url" in st.secrets and "url" in st.secrets["app_base_url"]:
                    base = str(st.secrets["app_base_url"]["url"]).rstrip("/")
            except Exception:
                base = ""
        # Final fallback: your platform host.
        if not base:
            base = "https://app.averisysanalytics.com"
        u = urlparse(base)
        q = dict(parse_qsl(u.query))
        q["invite"] = token
        new_u = u._replace(query=urlencode(q))
        return urlunparse(new_u)
    # INVITE ACCEPTANCE (magic link)
    # ================================================================
    def _query_param_get(name: str) -> str:
        """Get a single query param value from the URL (supports new + old Streamlit APIs)."""
        name = str(name or "").strip()
        if not name:
            return ""
        # New API: st.query_params
        try:
            qp = getattr(st, "query_params", None)
            if qp is not None:
                v = qp.get(name)
                if isinstance(v, list):
                    return str(v[0]) if v else ""
                return "" if v is None else str(v)
        except Exception:
            pass
        # Old API: st.experimental_get_query_params
        try:
            qp2 = st.experimental_get_query_params()  # type: ignore[attr-defined]
            v2 = qp2.get(name, [])
            if isinstance(v2, list):
                return str(v2[0]) if v2 else ""
            return "" if v2 is None else str(v2)
        except Exception:
            return ""
    def _query_param_clear(name: str) -> None:
        """Remove a single query param from the URL (best-effort)."""
        name = str(name or "").strip()
        if not name:
            return
        try:
            qp = getattr(st, "query_params", None)
            if qp is not None:
                try:
                    qp.pop(name, None)
                except Exception:
                    pass
                return
        except Exception:
            pass
        try:
            qp2 = st.experimental_get_query_params()  # type: ignore[attr-defined]
            if name in qp2:
                del qp2[name]
            st.experimental_set_query_params(**qp2)  # type: ignore[attr-defined]
        except Exception:
            pass
    def _capture_invite_token_from_url() -> str:
        """Capture ?invite=<token> into session_state so it persists across reruns."""
        token = _query_param_get("invite").strip()
        if token:
            st.session_state["pending_invite_token"] = token
            # Security/UX: remove token from the visible URL once captured.
            _query_param_clear("invite")
        return str(st.session_state.get("pending_invite_token") or "").strip()
    def _normalize_email(s: str) -> str:
        return str(s or "").strip().lower()
    def _invite_by_token(token: str):
        """Return (df, idx, row_dict) for an invite token, or (None, None, None)."""
        token = str(token or "").strip()
        if not token:
            return None, None, None
        df = _invites_load()
        if df is None or df.empty:
            return None, None, None
        try:
            mask = df["token"].astype(str).str.strip() == token
            if not mask.any():
                return None, None, None
            idx = df[mask].index[0]
            row = df.loc[idx].to_dict()
            # Normalize common fields
            row["email"] = _normalize_email(row.get("email", ""))
            row["status"] = str(row.get("status", "")).strip().lower()
            row["dashboard"] = str(row.get("dashboard", "")).strip()
            row["role"] = str(row.get("role", "")).strip()
            row["inviter"] = str(row.get("inviter", "")).strip()
            return df, idx, row
        except Exception:
            return None, None, None
    def _latest_active_invite_for_email(email: str):
        email = _normalize_email(email)
        if not email:
            return None
        df = _invites_load()
        if df is None or df.empty:
            return None
        try:
            work = df.copy()
            work["email"] = work["email"].astype(str).str.strip().str.lower()
            work["status"] = work["status"].astype(str).str.strip().str.lower()
            work = work[
                (work["email"] == email)
                & (work["status"].isin(["accepted", "pending"]))
            ].copy()
            if work.empty:
                return None
            if "invited_at" in work.columns:
                work["__invited_sort"] = pd.to_datetime(work["invited_at"], errors="coerce")
                work = work.sort_values(["__invited_sort"], kind="mergesort", na_position="last")
            return work.iloc[-1].to_dict()
        except Exception:
            return None
    def _is_shared_project_session() -> bool:
        ctx = st.session_state.get("invite_context")
        if not isinstance(ctx, dict):
            return False
        owner_username = str(ctx.get("owner_username", "")).strip()
        project_id = str(ctx.get("project_id", "")).strip()
        current_user = str(st.session_state.get("current_user", "")).strip()
        return bool(owner_username and project_id and current_user and owner_username != current_user)
    def _load_shared_dashboard_into_session(invite_ctx: dict | None) -> tuple[bool, str]:
        ctx = invite_ctx if isinstance(invite_ctx, dict) else {}
        owner_username = str(ctx.get("owner_username", "")).strip()
        project_id = str(ctx.get("project_id", "")).strip()
        project_name = str(ctx.get("project_name", "")).strip() or str(ctx.get("dashboard", "")).strip()
        if project_name:
            st.session_state["dash_title"] = project_name
        if not owner_username or not project_id:
            return False, ""
        if load_project_into_session is None:
            return False, "Project loader is unavailable."
        try:
            load_project_into_session(owner_username, project_id, ss=st.session_state)
            st.session_state["active_project_id"] = project_id
            if project_name:
                st.session_state["active_project_name"] = project_name
            return True, ""
        except Exception as e:
            return False, f"Shared dashboard could not be loaded: {type(e).__name__}: {e}"
    def _apply_invite_context(invite_row: dict, *, set_page: bool = False) -> tuple[bool, str]:
        row = dict(invite_row or {})
        dash = str(row.get("dashboard", "")).strip()
        role = str(row.get("role", "")).strip() or "Viewer"
        inviter = str(row.get("inviter", "")).strip()
        owner_username = str(row.get("owner_username", "")).strip() or inviter
        project_id = str(row.get("project_id", "")).strip()
        project_name = str(row.get("project_name", "")).strip() or dash
        st.session_state["invite_context"] = {
            "token": str(row.get("token", "")),
            "email": _normalize_email(row.get("email", "")),
            "dashboard": dash,
            "role": role,
            "inviter": inviter,
            "owner_username": owner_username,
            "project_id": project_id,
            "project_name": project_name,
        }
        if dash:
            st.session_state["dash_title"] = dash
        loaded_ok, load_msg = _load_shared_dashboard_into_session(st.session_state.get("invite_context"))
        if set_page:
            st.session_state["page"] = "dashboard"
        return loaded_ok, load_msg
    def _accept_invite_token(
        token: str,
        *,
        accepter_username: str,
        accepter_email: str,
    ):
        """
        Mark invite as accepted (if pending) and store invite context in session.
        Returns: (ok: bool, message: str, invite_row: dict)
        """
        df, idx, row = _invite_by_token(token)
        if row is None:
            return False, "Invite link is invalid or expired.", {}
        status = str(row.get("status", "")).strip().lower()
        if status == "revoked":
            return False, "This invite has been revoked.", row
        invite_email = _normalize_email(row.get("email", ""))
        accepter_email = _normalize_email(accepter_email)
        accepter_username = str(accepter_username or "").strip()
        # Security: only the invited email can accept the link.
        if invite_email and accepter_email and invite_email != accepter_email:
            return (
                False,
                f"This invite was issued to {invite_email}, but you are logged in as {accepter_email}.",
                row,
            )
        # Update status (idempotent)
        try:
            if status != "accepted":
                df.loc[idx, "status"] = "accepted"
                # Append a small audit trail to the note field (keeps schema stable)
                stamp = datetime.now().isoformat(timespec="seconds")
                audit = f"Accepted by {accepter_username} ({accepter_email}) at {stamp}"
                try:
                    prev = str(df.loc[idx, "note"] or "").strip()
                except Exception:
                    prev = ""
                df.loc[idx, "note"] = (prev + "\n" + audit).strip() if prev else audit
                _write_csv_str(_normalize_invites_df(df), INVITES_CSV)
        except Exception:
            pass
        # Store invite context in session (for banners / routing)
        _apply_invite_context(
            {
                **row,
                "token": str(token),
                "email": invite_email,
            },
            set_page=False,
        )
        # Clear pending token once processed
        st.session_state["pending_invite_token"] = ""
        return True, "", row
    # ================================================================
    # LOGIN / SIGNUP + Forgot password
    # ================================================================
    def _load_users():
        return _read_users_store()
    def _save_users(df):
        try:
            df = _normalize_users_df(df)
            _write_csv_str(df, SIGNUP_CSV)
            _write_users_excel(df)
        except Exception:
            pass
    SUPPORT_EMAIL = "support@averisysanalytics.com"
    def _parse_dt_maybe(s: str) -> datetime | None:
        s = str(s or "").strip()
        if not s:
            return None
        try:
            return datetime.fromisoformat(s)
        except Exception:
            return None
    def _can_user_access(user_row: dict) -> tuple[bool, str]:
        status = str(user_row.get("Status", "active")).strip().lower()
        if status not in ("active", ""):
            return False, "Account is not active."
        plan = str(user_row.get("Plan", "trial")).strip().lower()
        if plan == "trial":
            trial_end_s = str(user_row.get("Trial Ends At", "")).strip()
            if not trial_end_s:
                return False, "Trial status could not be validated. Please contact support."
            trial_end = _parse_dt_maybe(trial_end_s)
            if trial_end is None:
                return False, "Trial status could not be validated. Please contact support."
            if datetime.utcnow() > trial_end:
                return False, "Your 14-day trial has ended. Please purchase an annual license to continue."
        return True, ""
    def _get_user_row_by_username(username: str) -> dict | None:
        username = str(username or "").strip()
        if not username:
            return None
        df = _load_users()
        uname_l = username.lower().strip()
        hit = df[df["Username"].astype(str).str.lower().str.strip() == uname_l]
        if hit.empty:
            return None
        return hit.iloc[0].to_dict()
    def _set_user_status(username: str, new_status: str) -> None:
        username = str(username or "").strip()
        if not username:
            return
        df = _load_users()
        uname_l = username.lower().strip()
        mask = df["Username"].astype(str).str.lower().str.strip() == uname_l
        if not mask.any():
            return
        if "Status" in df.columns:
            df.loc[mask, "Status"] = str(new_status or "").strip().lower()
        _save_users(df)
    def _maybe_expire_trial_user(user_row: dict) -> None:
        try:
            plan = str(user_row.get("Plan", "")).strip().lower()
            if plan != "trial":
                return
            username = str(user_row.get("Username", "")).strip()
            if not username:
                return
            trial_end = _parse_dt_maybe(str(user_row.get("Trial Ends At", "")).strip())
            if trial_end is None:
                return
            if datetime.utcnow() > trial_end:
                _set_user_status(username, "expired")
        except Exception:
            return
    def _sha256_hex(s: str) -> str:
        return hashlib.sha256(str(s).encode("utf-8")).hexdigest()
    def _resets_load():
        df = _read_csv_str(RESETS_CSV)
        df = _normalize_resets_df(df)
        return df
    def _resets_save(df: pd.DataFrame):
        try:
            df = _normalize_resets_df(df)
            _write_csv_str(df, RESETS_CSV)
        except Exception:
            pass
    def _find_user_by_username_or_email(ident: str):
        ident = (ident or "").strip()
        if not ident:
            return None
        df = _load_users()
        df = df[df["Username"].astype(str).str.strip() != ""]
        ident_l = ident.lower()
        if "@" in ident:
            hit = df[df["Email"].astype(str).str.lower().str.strip() == ident_l]
            if not hit.empty:
                return hit.iloc[0].to_dict()
        hit = df[df["Username"].astype(str).str.lower().str.strip() == ident_l]
        if not hit.empty:
            return hit.iloc[0].to_dict()
        return None
    def _request_password_reset(ident: str) -> str:
        user_row = _find_user_by_username_or_email(ident)
        if not user_row:
            return "No matching user found."
        username = str(user_row.get("Username", "")).strip()
        email = str(user_row.get("Email", "")).strip()
        if not email or "@" not in email:
            return "This account has no valid email on file."
        code = f"{secrets.randbelow(1_000_000):06d}"
        code_hash = _sha256_hex(code)
        now = datetime.now()
        expires_at = (now + timedelta(minutes=30)).isoformat(timespec="seconds")
        resets = _resets_load()
        resets.loc[len(resets)] = [
            username,
            email,
            code_hash,
            expires_at,
            "active",
            now.isoformat(timespec="seconds"),
        ]
        _resets_save(resets)
        body = (
            f"Reset code: {code}\n\n"
            "Enter this code on the login screen to set a new password.\n"
            "This code expires in 30 minutes."
        )
        try:
            _send_email_smtp(
                f"{APP_NAME} password reset code",
                body,
                [email],
                attachments=None,
            )
            return "Reset code sent. Check your email."
        except Exception as e:
            return f"Reset email failed: {e}"
    def _apply_password_reset(username: str, code: str, new_password: str) -> str:
        username = (username or "").strip()
        code = (code or "").strip()
        new_password = (new_password or "").strip()
        if not username or not code or not new_password:
            return "Enter username, code, and a new password."
        resets = _resets_load()
        if resets.empty:
            return "No reset request found."
        uname_l = username.lower()
        r = resets[
            (resets["username"].astype(str).str.lower().str.strip() == uname_l)
            & (resets["status"].astype(str) == "active")
        ]
        if r.empty:
            return "No active reset request found."
        latest_idx = r.index[-1]
        row = resets.loc[latest_idx].to_dict()
        try:
            exp = datetime.fromisoformat(str(row.get("expires_at", "")))
            if datetime.now() > exp:
                resets.loc[latest_idx, "status"] = "expired"
                _resets_save(resets)
                return "Reset code expired. Request a new code."
        except Exception:
            return "Reset request is invalid. Request a new code."
        if _sha256_hex(code) != str(row.get("code_hash", "")):
            return "Invalid reset code."
        users = _load_users()
        mask = users["Username"].astype(str).str.lower().str.strip() == uname_l
        if not mask.any():
            return "User not found."
        users.loc[mask, "Password"] = new_password
        _save_users(users)
        resets.loc[latest_idx, "status"] = "used"
        _resets_save(resets)
        return "Password updated. You can log in now."
    def ensure_auth():
        ss = st.session_state
        # Capture invite token from URL (works pre- and post-login)
        pending_token = _capture_invite_token_from_url()
        # If a logged-in user clicks an invite link, accept it immediately.
        if ss.get("login_complete"):
            if pending_token:
                try:
                    cur_ident = str(ss.get("current_user") or "").strip()
                    urow = _find_user_by_username_or_email(cur_ident) if cur_ident else None
                    cur_email = _normalize_email((urow or {}).get("Email", ""))
                    ok, msg, inv_row = _accept_invite_token(
                        pending_token,
                        accepter_username=cur_ident or "user",
                        accepter_email=cur_email,
                    )
                    if ok:
                        dash = str(inv_row.get("dashboard", "")).strip()
                        role = str(inv_row.get("role", "")).strip() or "Viewer"
                        shared_ok, shared_msg = _apply_invite_context({**inv_row, "token": pending_token}, set_page=True)
                        ss["invite_success"] = f"Invite accepted: {dash} ({role})."
                        if shared_msg:
                            ss["invite_error"] = shared_msg
                        st.rerun()
                    else:
                        ss["invite_error"] = msg or "Invite could not be accepted."
                except Exception as e:
                    ss["invite_error"] = f"Invite could not be accepted: {type(e).__name__}: {e}"
            return
        st.title(f"🔐 {APP_NAME} Login")
        if ss.get("PRIVATE_STORE_ERROR"):
            st.error(f"Private store initialization failed: {ss['PRIVATE_STORE_ERROR']}")
        if DEBUG_UI:
            with st.expander("Storage locations (debug)", expanded=False):
                st.code(
                    f"PRIVATE_STORE_DIR = {PRIVATE_STORE_DIR}\n"
                    f"SIGNUP_CSV       = {SIGNUP_CSV}\n"
                    f"USERS_XLSX       = {USERS_XLSX}\n"
                    f"INVITES_CSV      = {INVITES_CSV}\n"
                    f"RESETS_CSV       = {RESETS_CSV}\n"
                    f"PRIVATE_STORE_ERROR = {st.session_state.get('PRIVATE_STORE_ERROR', '')}\n"
                    f"DATA_DIR_FAILURES = {st.session_state.get('DATA_DIR_FAILURES', [])}\n"
                )
        # Flash any invite messages
        if ss.get("invite_error"):
            st.error(str(ss.get("invite_error")))
            ss["invite_error"] = None
        if ss.get("invite_success"):
            st.success(str(ss.get("invite_success")))
            ss["invite_success"] = None
        # If this session has a pending invite token, show context on the login screen
        invite_row = None
        if pending_token:
            _dfi, _idx, _row = _invite_by_token(pending_token)
            if _row is None:
                st.warning("Invite link is invalid or expired. You can still log in or sign up.")
            else:
                invite_row = _row
                if str(invite_row.get("status", "")).lower() == "revoked":
                    st.warning("This invite link has been revoked. You can still log in normally.")
                else:
                    dash = str(invite_row.get("dashboard", "")).strip() or "(dashboard)"
                    role = str(invite_row.get("role", "")).strip() or "Viewer"
                    email_to = str(invite_row.get("email", "")).strip()
                    st.info(
                        f"🔗 You were invited to **{dash}** as **{role}**. "
                        f"Sign up or log in using **{email_to}**."
                    )
                    # Prefill signup email once
                    if email_to and not str(ss.get("su_email") or "").strip():
                        ss["su_email"] = email_to
        mode = st.radio("Select Mode", ["Login", "Signup"], key="auth_mode")
        if mode == "Signup":
            first = st.text_input("First Name", key="su_first")
            last = st.text_input("Last Name", key="su_last")
            email_locked = bool(invite_row and str(invite_row.get("email", "")).strip())
            email = st.text_input("Business Email", key="su_email", disabled=email_locked)
            if email_locked:
                st.caption("This email is locked because it matches your invite link.")
            phone = st.text_input("Phone", key="su_phone")
            user = st.text_input("Username", key="su_user")
            pwd = st.text_input("Password", type="password", key="su_pwd")
            if st.button("Create Account", key="btn_create_account"):
                email_clean = (email or "").strip()
                # If the user arrived via an invite link, enforce the invited email.
                if invite_row and str(invite_row.get("status", "")).strip().lower() != "revoked":
                    invited_email = _normalize_email(invite_row.get("email", ""))
                    if invited_email and _normalize_email(email_clean) != invited_email:
                        st.error(
                            f"This invite was issued to {invited_email}. "
                            f"Please sign up using that email address."
                        )
                        st.stop()
                if (not email_clean) or ("@" not in email_clean):
                    st.error("A valid email is required (needed for password resets).")
                elif not str(user).strip():
                    st.error("Username is required.")
                else:
                    df = _load_users()
                    if (df["Username"].astype(str).str.lower().str.strip() == str(user).lower().strip()).any():
                        st.error("Username already exists.")
                    else:
                        now = datetime.utcnow()
                        created_at = now.isoformat(timespec="seconds")
                        trial_ends = (now + timedelta(days=TRIAL_DAYS)).isoformat(timespec="seconds")
                        df.loc[len(df)] = [
                            first, last, email_clean, phone,
                            user.strip(), pwd,
                            created_at, trial_ends, "trial", "active",
                        ]
                        _save_users(df)
                        # If this signup is tied to an invite, accept it and take the user to the shared dashboard.
                        if invite_row and pending_token and str(invite_row.get("status", "")).strip().lower() != "revoked":
                            ok2, msg2, inv_row2 = _accept_invite_token(
                                pending_token,
                                accepter_username=user.strip(),
                                accepter_email=_normalize_email(email_clean),
                            )
                            if ok2:
                                dash = str(inv_row2.get("dashboard", "")).strip()
                                role = str(inv_row2.get("role", "")).strip() or "Viewer"
                                ss["invite_success"] = f"Invite accepted: {dash} ({role})."
                                ss["login_complete"] = True
                                ss["current_user"] = user.strip()
                                _apply_invite_context({**inv_row2, "token": pending_token}, set_page=True)
                                st.rerun()
                            else:
                                ss["invite_error"] = msg2 or "Invite could not be accepted."
                                st.success(
                                    f"Account created. Your trial ends on {trial_ends}. Please log in."
                                )
                        else:
                            st.success(f"Account created. Your trial ends on {trial_ends}. Please log in.")
            st.stop()
        user = st.text_input("Username", key="li_user")
        pwd = st.text_input("Password", type="password", key="li_pwd")
        c1, c2 = st.columns([1, 1])
        login_clicked = c1.button("Login", key="btn_login")
        forgot_clicked = c2.button("Forgot password?", key="btn_forgot_password")
        if forgot_clicked:
            ss["show_forgot_password"] = True
        if login_clicked:
            df = _load_users()
            u_l = str(user).lower().strip()
            hit = df[
                (df["Username"].astype(str).str.lower().str.strip() == u_l)
                & (df["Password"].astype(str) == str(pwd))
            ]
            if hit.empty:
                st.error("Invalid username or password.")
            else:
                row = hit.iloc[0].to_dict()
                allowed, msg = _can_user_access(row)
                if not allowed:
                    _maybe_expire_trial_user(row)
                    st.error(msg)
                    st.info(f"Contact {SUPPORT_EMAIL} to purchase an annual license.")
                else:
                    ss["login_complete"] = True
                    ss["current_user"] = str(row.get("Username", user)).strip()
                    # If the user has a pending invite token, accept it now (no password sharing required).
                    if pending_token:
                        try:
                            uemail = _normalize_email(str(row.get("Email", "")).strip())
                            ok2, msg2, inv_row2 = _accept_invite_token(
                                pending_token,
                                accepter_username=ss["current_user"],
                                accepter_email=uemail,
                            )
                            if ok2:
                                dash = str(inv_row2.get("dashboard", "")).strip()
                                role = str(inv_row2.get("role", "")).strip() or "Viewer"
                                shared_ok, shared_msg = _apply_invite_context({**inv_row2, "token": pending_token}, set_page=True)
                                ss["invite_success"] = f"Invite accepted: {dash} ({role})."
                                if shared_msg:
                                    ss["invite_error"] = shared_msg
                            else:
                                ss["invite_error"] = msg2 or "Invite could not be accepted."
                                ss["page"] = "files"
                                # Clear token so we don't repeatedly fail on reruns.
                                ss["pending_invite_token"] = ""
                        except Exception as e:
                            ss["invite_error"] = f"Invite could not be accepted: {type(e).__name__}: {e}"
                            ss["page"] = "files"
                            ss["pending_invite_token"] = ""
                    else:
                        auto_invite = _latest_active_invite_for_email(_normalize_email(str(row.get("Email", "")).strip()))
                        if auto_invite:
                            _apply_invite_context(auto_invite, set_page=True)
                            dash = str(auto_invite.get("dashboard", "")).strip()
                            role = str(auto_invite.get("role", "")).strip() or "Viewer"
                            ss["invite_success"] = f"Linked to shared dashboard: {dash} ({role})."
                        else:
                            ss["page"] = "files"
                    st.rerun()
        if ss.get("show_forgot_password", False):
            with st.expander("Reset password", expanded=True):
                ident = st.text_input("Username or Email", key="fp_ident")
                if st.button("Send reset code", key="fp_send_code"):
                    msg = _request_password_reset(ident)
                    if msg.lower().startswith("reset code sent"):
                        st.success(msg)
                    else:
                        st.error(msg)
                        if "no valid email" in msg.lower():
                            st.info(
                                "Tip: Open the Users page after logging in to verify the email saved for this user, "
                                "or edit users.xlsx (or users.csv) in the _private_store folder to add the Email value."
                            )
                st.markdown("---")
                fp_user = st.text_input("Username", key="fp_user")
                fp_code = st.text_input("Reset code", key="fp_code")
                fp_new1 = st.text_input("New password", type="password", key="fp_new1")
                fp_new2 = st.text_input("Confirm new password", type="password", key="fp_new2")
                if st.button("Update password", key="fp_update_password"):
                    if fp_new1 != fp_new2:
                        st.error("Passwords do not match.")
                    else:
                        msg = _apply_password_reset(fp_user, fp_code, fp_new1)
                        if msg.lower().startswith("password updated"):
                            st.success(msg)
                            ss["show_forgot_password"] = False
                        else:
                            st.error(msg)
                if st.button("Close", key="fp_close"):
                    ss["show_forgot_password"] = False
                    st.rerun()
        st.stop()
    def _enforce_logged_in_user_access() -> None:
        ss = st.session_state
        if not ss.get("login_complete"):
            return
        username = str(ss.get("current_user", "")).strip()
        if not username:
            ss["login_complete"] = False
            ss["current_user"] = None
            ss["page"] = "home"
            st.error("Session is invalid. Please log in again.")
            st.stop()
        row = _get_user_row_by_username(username)
        if not row:
            ss["login_complete"] = False
            ss["current_user"] = None
            ss["page"] = "home"
            st.error("User account not found. Please log in again.")
            st.stop()
        allowed, msg = _can_user_access(row)
        if allowed:
            return
        _maybe_expire_trial_user(row)
        ss["login_complete"] = False
        ss["current_user"] = None
        ss["page"] = "home"
        st.error(msg)
        st.info(f"Contact {SUPPORT_EMAIL} to purchase an annual license.")
        st.stop()
    # ================================================================
    # SIDEBAR: EMAIL / INVITES
    # ================================================================
    def render_email_export_sidebar():
        with st.sidebar.expander("Send / Export", expanded=False):
            st.caption("Email your active dataset or send invites.")
            to = st.text_input("Recipients (comma-separated)", key="smtp_to")
            note = st.text_area("Message", height=90, key="smtp_note")
            attach_sheet = st.checkbox("Attach Spreadsheet", True, key="smtp_attach_sheet")
            c1, c2 = st.columns(2)
            if c1.button("Send Email", key="smtp_send_btn"):
                rcpts = [r.strip() for r in (to or "").split(",") if r.strip()]
                if not rcpts:
                    st.error("Enter at least one recipient.")
                else:
                    try:
                        atts = _build_email_attachments(include_sheet=attach_sheet, include_pdf=False)
                        _send_email_smtp(f"{APP_NAME} Data Export", note, rcpts, atts)
                        st.success("Email sent successfully.")
                    except Exception as e:
                        st.error(f"Email failed: {e}")
            if c2.button("Test SMTP", key="smtp_test_btn"):
                try:
                    cfg = _smtp_cfg()
                    fallback_to = (cfg.get("user") or "")
                    sender = (cfg.get("sender") or fallback_to or "")
                    if "<" in sender and ">" in sender:
                        sender_email = sender.split("<", 1)[1].split(">", 1)[0].strip()
                    else:
                        sender_email = sender.strip()
                    if not sender_email:
                        raise RuntimeError("Set smtp.user or smtp.sender in secrets.toml.")
                    _send_email_smtp(
                        f"{APP_NAME} SMTP Test",
                        f"This is a test message from {APP_NAME}.",
                        [sender_email],
                        attachments=None,
                    )
                    st.success(f"SMTP test succeeded (sent to {sender_email}).")
                except Exception as e:
                    st.error(f"SMTP test failed: {e}")
    # ================================================================
    # SIDEBAR AI ASSISTANT
    # ================================================================
    def _truncate(s: str, n: int = 6000) -> str:
        if not s:
            return ""
        s = str(s)
        return s if len(s) <= n else (s[:n] + "\n…(truncated)")
    def _df_preview_text(df: pd.DataFrame, name: str = "DataFrame") -> str:
        try:
            head = df.head(12)
            cols = list(df.columns)
            return _truncate(
                f"{name}: {df.shape[0]} rows × {df.shape[1]} cols\n"
                f"Columns: {cols[:60]}\n\n"
                f"Head:\n{head.to_string(index=False)}",
                6000,
            )
        except Exception:
            return _truncate(f"{name}: <preview unavailable>", 1000)
    def _read_csv_with_fallbacks(raw: bytes, *, nrows: int | None = None) -> pd.DataFrame:
        encodings = [
            "utf-8",
            "utf-8-sig",
            "cp1252",
            "latin-1",
            "mac_roman",
        ]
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
                        pd.read_csv(
                            io.BytesIO(raw),
                            encoding=enc,
                            **read_kwargs,
                        )
                    )
                except Exception as e:
                    last_err = e
        raise ValueError(
            f"Could not parse as CSV/TSV after trying multiple encodings. Last error: {last_err}"
        )
    def _parse_attachment(file_name: str, file_bytes: bytes) -> str:
        if not file_name or not file_bytes:
            return ""
        ext = file_name.lower().split(".")[-1].strip()
        max_rows = 2000
        try:
            if ext == "csv":
                df = _read_csv_with_fallbacks(file_bytes, nrows=max_rows)
                return _df_preview_text(df, name=f"Attachment ({file_name})")
            if ext in ("xlsx", "xls"):
                df = pd.read_excel(io.BytesIO(file_bytes), nrows=max_rows)
                return _df_preview_text(df, name=f"Attachment ({file_name})")
            if ext == "docx":
                try:
                    import docx  # type: ignore
                except Exception:
                    return f"Attachment ({file_name}): python-docx not available."
                doc = docx.Document(io.BytesIO(file_bytes))
                text = "\n".join(p.text for p in doc.paragraphs if p.text)
                return _truncate(f"Attachment ({file_name}) text:\n{text}", 8000)
            if ext in ("txt", "md"):
                try:
                    text = file_bytes.decode("utf-8", errors="ignore")
                except Exception:
                    text = str(file_bytes[:2000])
                return _truncate(f"Attachment ({file_name}) text:\n{text}", 8000)
            return f"Attachment ({file_name}): unsupported type '{ext}'."
        except Exception as e:
            return f"Attachment ({file_name}) parse error: {type(e).__name__}: {e}"
    def _build_sidebar_ai_prompt(messages, context_text: str) -> str:
        tail = messages[-12:] if isinstance(messages, list) else []
        convo_lines = []
        for m in tail:
            role = str(m.get("role", "user")).upper()
            content = str(m.get("content", "")).strip()
            if content:
                convo_lines.append(f"{role}: {content}")
        convo = "\n".join(convo_lines).strip()
        return f"""
You are {APP_NAME}, a statistical intelligence assistant.
Use the provided context when relevant. Be precise and practical.
CONTEXT:
{context_text}
CONVERSATION:
{convo}
ASSISTANT:
""".strip()
    def _llm_chat_stream(messages, placeholder, context_text: str) -> str:
        if ask_ai is None and ask_ai_stream is None:
            placeholder.error("AI client is not available. Check utils/ai_client.py.")
            return "AI client is not available."
        prompt = _build_sidebar_ai_prompt(messages, context_text=context_text)
        system_msg = f"You are {APP_NAME}, a statistical intelligence system."
        full = ""
        try:
            if ask_ai_stream is not None:
                for chunk in ask_ai_stream(prompt, system_message=system_msg):
                    full += chunk
                    placeholder.markdown(full)
                full = (full or "").strip()
            if not full and ask_ai is not None:
                full = (ask_ai(prompt, system_message=system_msg) or "").strip()
                placeholder.markdown(full)
            return full or ""
        except Exception as e:
            placeholder.error(f"AI request failed: {type(e).__name__}: {e}")
            return f"AI request failed: {type(e).__name__}: {e}"
    def render_ai_assistant_sidebar():
        ss = st.session_state
        ss.setdefault("llm_messages_sidebar", [])
        if len(ss["llm_messages_sidebar"]) > 50:
            ss["llm_messages_sidebar"] = ss["llm_messages_sidebar"][-50:]
        with st.expander("AI Assistant", expanded=False):
            st.caption(f"Ask {APP_NAME} a question and optionally attach a file.")
            uploaded = st.file_uploader(
                "Attach Excel / CSV / Word / Text",
                type=["xlsx", "xls", "csv", "docx", "txt", "md"],
                key="sidebar_ai_uploader",
            )
            if uploaded is not None:
                try:
                    b = uploaded.getvalue()
                    if len(b) > 15 * 1024 * 1024:
                        st.warning("Attachment is too large for in-memory AI context (limit: 15 MB).")
                    else:
                        ss["sidebar_ai_file_name"] = uploaded.name
                        ss["sidebar_ai_file_bytes"] = b
                        ss["sidebar_ai_file_note"] = _parse_attachment(uploaded.name, b)
                except Exception as e:
                    st.warning(f"Could not cache attachment: {type(e).__name__}: {e}")
            if ss.get("sidebar_ai_file_name") and ss.get("sidebar_ai_file_bytes"):
                st.caption(f"Attached: {ss['sidebar_ai_file_name']} ({len(ss['sidebar_ai_file_bytes']):,} bytes)")
                if st.button("Remove attachment", key="sidebar_ai_remove_attachment"):
                    ss["sidebar_ai_file_name"] = None
                    ss["sidebar_ai_file_bytes"] = None
                    ss["sidebar_ai_file_note"] = None
                    st.rerun()
            with st.form("sidebar_ai_form", clear_on_submit=True):
                q = st.text_input(
                    "What can I help you with? You can ask me questions or describe a task you want to do. "
                    "(For example: analyses, results breakdown, data upload and cleaning.)",
                    key="sidebar_ai_question",
                )
                send = st.form_submit_button("Send", use_container_width=True)
            c1, c2 = st.columns(2)
            if c1.button("Clear Chat", key="sidebar_ai_clear_chat"):
                ss["llm_messages_sidebar"] = []
                st.rerun()
            show_ctx = c2.checkbox("Show context", value=False, key="sidebar_ai_show_ctx")
            if send and q:
                df = ss.get("df_ready")
                ctx_parts = []
                ctx_parts.append(f"Current page: {ss.get('page', 'unknown')}")
                if isinstance(df, pd.DataFrame) and not df.empty:
                    ctx_parts.append(_df_preview_text(df, name="Active dataset"))
                ai_context = ss.get("ai_context")
                if isinstance(ai_context, dict) and ai_context:
                    ctx_parts.append(_truncate(f"Page AI context:\n{ai_context}", 4000))
                ai_input = ss.get("ai_input")
                if isinstance(ai_input, str) and ai_input.strip():
                    ctx_parts.append(_truncate(f"Page AI input:\n{ai_input}", 4000))
                if ss.get("sidebar_ai_file_note"):
                    ctx_parts.append(ss["sidebar_ai_file_note"])
                context_text = "\n\n---\n\n".join([p for p in ctx_parts if p]).strip()
                ss["llm_messages_sidebar"].append({"role": "user", "content": q})
                placeholder = st.empty()
                reply = _llm_chat_stream(
                    ss["llm_messages_sidebar"],
                    placeholder,
                    context_text=context_text,
                )
                ss["llm_messages_sidebar"].append({"role": "assistant", "content": reply})
                st.rerun()
            if show_ctx:
                st.markdown("Context snapshot")
                st.code(_truncate(str(ss.get("ai_context", "")), 4000))
            st.markdown("---")
            for msg in ss["llm_messages_sidebar"][-8:]:
                icon = "🧠" if msg.get("role") == "assistant" else "🙋"
                st.markdown(f"{icon} {msg.get('content','')}")
    # ================================================================
    # FILES / CONNECTOR UPLOADS
    # ================================================================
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
            "help": "Import Slack exports, including ZIP workspace exports and JSON files. Slack ZIP exports are combined into a unified messages dataset when possible.",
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
    def _dataset_name_from_filename(file_name: str) -> str:
        try:
            base = os.path.splitext(os.path.basename(str(file_name or "dataset")))[0]
        except Exception:
            base = "dataset"
        base = str(base).strip() or "dataset"
        return base.replace("/", "_").replace("\\", "_")
    def _dedupe_headers(headers) -> list[str]:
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
    def _unique_dataset_name(base_name: str) -> str:
        ss = st.session_state
        ss.setdefault("datasets", {})
        existing = set(ss["datasets"].keys())
        base_name = str(base_name or "dataset").strip() or "dataset"
        name = base_name
        i = 2
        while name in existing:
            name = f"{base_name} ({i})"
            i += 1
        return name
    def _store_imported_dataset(
        df: pd.DataFrame,
        *,
        preferred_name: str,
        source_label: str,
        original_name: str,
        notes: str = "",
    ) -> str:
        ss = st.session_state
        ss.setdefault("datasets", {})
        ss.setdefault("dataset_meta", {})
        clean = _normalize_import_df(df)
        if clean is None or (clean.empty and len(clean.columns) == 0):
            raise ValueError("Imported data did not contain any readable rows or columns.")
        dataset_name = _unique_dataset_name(preferred_name)
        loaded_at = datetime.now().isoformat(timespec="seconds")
        ss["datasets"][dataset_name] = clean
        ss["dataset_meta"][dataset_name] = {
            "source": str(source_label or "Upload").strip(),
            "original_name": str(original_name or "").strip(),
            "loaded_at": loaded_at,
            "rows": int(clean.shape[0]),
            "columns": int(clean.shape[1]),
            "notes": str(notes or "").strip(),
        }
        ss["active_dataset"] = dataset_name
        ss["df_ready"] = clean
        return dataset_name
    def _df_from_csv_bytes(raw: bytes) -> pd.DataFrame:
        return _read_csv_with_fallbacks(raw)
    def _json_payload_to_datasets(payload, base_name: str) -> dict[str, pd.DataFrame]:
        datasets: dict[str, pd.DataFrame] = {}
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
    def _datasets_from_excel_bytes(raw: bytes, base_name: str) -> dict[str, pd.DataFrame]:
        sheets = pd.read_excel(io.BytesIO(raw), sheet_name=None)
        datasets: dict[str, pd.DataFrame] = {}
        for sheet_name, df in (sheets or {}).items():
            clean = _normalize_import_df(df)
            if clean is None or (clean.empty and len(clean.columns) == 0):
                continue
            ds_name = base_name if len(sheets) == 1 else f"{base_name}__{sheet_name}"
            datasets[ds_name] = clean
        if not datasets:
            raise ValueError("Excel workbook did not contain any readable sheets.")
        return datasets
    def _looks_like_slack_export(member_names: list[str]) -> bool:
        basenames = {os.path.basename(m).lower() for m in member_names}
        slack_meta = {"channels.json", "users.json", "groups.json", "dms.json", "mpims.json"}
        has_slack_meta = bool(basenames.intersection(slack_meta))
        has_channel_json = any(
            "/" in str(m) and str(m).lower().endswith(".json") and os.path.basename(str(m)).lower() not in slack_meta
            for m in member_names
        )
        return has_slack_meta and has_channel_json
    def _datasets_from_slack_zip(zf: zipfile.ZipFile, base_name: str) -> dict[str, pd.DataFrame]:
        datasets: dict[str, pd.DataFrame] = {}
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
            is_daily_channel_dump = "/" in member and base_member not in {"channels.json", "users.json", "groups.json", "dms.json", "mpims.json"}
            if is_daily_channel_dump and isinstance(payload, list):
                channel = member.split("/", 1)[0]
                export_day = os.path.splitext(os.path.basename(member))[0]
                for row in payload:
                    if isinstance(row, dict):
                        rec = dict(row)
                    else:
                        rec = {"value": row}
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
    def _datasets_from_zip_bytes(raw: bytes, base_name: str, source_label: str) -> tuple[dict[str, pd.DataFrame], list[str]]:
        datasets: dict[str, pd.DataFrame] = {}
        notes: list[str] = []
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
        base_name_override: str | None = None,
        allow_zip: bool = True,
    ) -> tuple[dict[str, pd.DataFrame], list[str]]:
        _XLS_OLE_MAGIC = b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"
        _ZIP_MAGIC = b"PK\x03\x04"
        _PDF_MAGIC = b"%PDF-"
        file_name = str(file_name or "dataset")
        base_name = str(base_name_override or _dataset_name_from_filename(file_name)).strip() or "dataset"
        ext = os.path.splitext(file_name)[1].lower()
        notes: list[str] = []
        raw_b = bytes(raw) if isinstance(raw, (bytes, bytearray)) else b""

        # FIX 1: Reject actual PDF binaries with a clear, actionable message.
        if raw_b[:5] == _PDF_MAGIC:
            raise ValueError(
                "This file appears to be a PDF document and cannot be imported directly. "
                "Please export your data as CSV or Excel from the original application "
                "and re-upload the exported file."
            )

        # Known extensions
        if ext == ".csv":
            return {base_name: _df_from_csv_bytes(raw)}, notes

        # FIX 2: .txt and .tsv support
        if ext == ".tsv":
            import io as _io
            df = _normalize_import_df(pd.read_csv(_io.BytesIO(raw_b), sep="\t", encoding="utf-8-sig", engine="python"))
            return {base_name: df}, notes
        if ext == ".txt":
            return {base_name: _df_from_csv_bytes(raw)}, notes

        if ext in (".xlsx", ".xls"):
            return _datasets_from_excel_bytes(raw, base_name), notes
        if ext == ".json":
            payload = json.loads(raw_b.decode("utf-8-sig", errors="ignore"))
            return _json_payload_to_datasets(payload, base_name), notes
        if ext == ".zip" and allow_zip:
            return _datasets_from_zip_bytes(raw, base_name, source_label)

        # FIX 3: Magic byte detection for unknown/wrong extensions
        if raw_b[:8] == _XLS_OLE_MAGIC:
            notes.append(f"Detected as legacy Excel (.xls) by content signature (extension was \'{ext}\'): {file_name}")
            return _datasets_from_excel_bytes(raw, base_name), notes

        if raw_b[:4] == _ZIP_MAGIC:
            try:
                result = _datasets_from_excel_bytes(raw, base_name)
                notes.append(f"Detected as Excel (.xlsx) by content signature (extension was \'{ext}\'): {file_name}")
                return result, notes
            except Exception:
                if allow_zip:
                    return _datasets_from_zip_bytes(raw, base_name, source_label)
                raise

        # FIX 4: CSV fallback for truly unknown/stripped extensions (mobile upload fallback)
        try:
            df = _df_from_csv_bytes(raw)
            notes.append(f"Parsed as CSV despite unrecognized extension \'{ext}\' (mobile upload fallback): {file_name}")
            return {base_name: df}, notes
        except Exception as csv_err:
            raise ValueError(
                f"Unsupported file type (extension: \'{ext}\'). "
                "Use CSV, Excel, JSON, or ZIP exports for this import flow. "
                f"CSV parse attempt also failed: {type(csv_err).__name__}: {csv_err}"
            ) from csv_err

    def _import_uploaded_files(uploaded_files, *, source_label: str, prefix: str = ""):
        imported = []
        notes = []
        errors = []
        prefix = str(prefix or "").strip()
        for uploaded in uploaded_files or []:
            try:
                raw = uploaded.getvalue()
                data_sets, ds_notes = _datasets_from_uploaded_bytes(
                    raw,
                    uploaded.name,
                    source_label=source_label,
                )
                for ds_name, df in data_sets.items():
                    preferred_name = f"{prefix}__{ds_name}" if prefix else ds_name
                    final_name = _store_imported_dataset(
                        df,
                        preferred_name=preferred_name,
                        source_label=source_label,
                        original_name=uploaded.name,
                        notes=" | ".join(ds_notes),
                    )
                    imported.append(
                        {
                            "dataset": final_name,
                            "rows": int(df.shape[0]),
                            "columns": int(df.shape[1]),
                        }
                    )
                notes.extend(ds_notes)
            except Exception as e:
                errors.append(f"{uploaded.name}: {type(e).__name__}: {e}")
        return imported, notes, errors
    def _dataset_inventory_df() -> pd.DataFrame:
        ss = st.session_state
        rows = []
        for name, df in (ss.get("datasets") or {}).items():
            meta = (ss.get("dataset_meta") or {}).get(name, {})
            rows.append(
                {
                    "Dataset": name,
                    "Source": meta.get("source", "Upload"),
                    "Original File": meta.get("original_name", ""),
                    "Rows": int(getattr(df, "shape", [0, 0])[0]) if isinstance(df, pd.DataFrame) else 0,
                    "Columns": int(getattr(df, "shape", [0, 0])[1]) if isinstance(df, pd.DataFrame) else 0,
                    "Loaded At": meta.get("loaded_at", ""),
                }
            )
        return pd.DataFrame(rows)
    def _set_active_dataset(dataset_name: str) -> None:
        ss = st.session_state
        df = (ss.get("datasets") or {}).get(dataset_name)
        if isinstance(df, pd.DataFrame):
            ss["active_dataset"] = dataset_name
            ss["df_ready"] = df
    def _remove_dataset(dataset_name: str) -> None:
        ss = st.session_state
        ss.setdefault("datasets", {})
        ss.setdefault("dataset_meta", {})
        ss["datasets"].pop(dataset_name, None)
        ss["dataset_meta"].pop(dataset_name, None)
        if ss.get("active_dataset") == dataset_name:
            remaining_names = list(ss["datasets"].keys())
            if remaining_names:
                next_name = remaining_names[-1]
                ss["active_dataset"] = next_name
                ss["df_ready"] = ss["datasets"][next_name]
            else:
                ss["active_dataset"] = None
                ss["df_ready"] = None
    def _clear_all_datasets() -> None:
        st.session_state["datasets"] = {}
        st.session_state["dataset_meta"] = {}
        st.session_state["active_dataset"] = None
        st.session_state["df_ready"] = None
    def _active_dataset_downloads(dataset_name: str, df: pd.DataFrame):
        csv_bytes = df.to_csv(index=False).encode("utf-8-sig")
        xlsx_buf = io.BytesIO()
        with pd.ExcelWriter(xlsx_buf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="data")
        c1, c2 = st.columns(2)
        c1.download_button(
            "Download CSV",
            data=csv_bytes,
            file_name=f"{dataset_name}.csv",
            mime="text/csv",
            key=f"download_csv_{dataset_name}",
            use_container_width=True,
        )
        c2.download_button(
            "Download Excel",
            data=xlsx_buf.getvalue(),
            file_name=f"{dataset_name}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key=f"download_xlsx_{dataset_name}",
            use_container_width=True,
        )
    def _all_datasets_zip_bytes() -> bytes:
        ss = st.session_state
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, df in (ss.get("datasets") or {}).items():
                if not isinstance(df, pd.DataFrame):
                    continue
                safe_name = str(name).replace("/", "_").replace("\\", "_")
                zf.writestr(f"{safe_name}.csv", df.to_csv(index=False).encode("utf-8-sig"))
        return zip_buf.getvalue()
    def _render_files_page():
        st.title("📂 Files")
        st.write(
            "Upload data directly into the session, including exported files from Microsoft 365, "
            "Google Workspace, Salesforce, Slack, HubSpot, and DocuSign."
        )
        st.info(
            "This implementation supports uploaded export files (CSV, Excel, JSON, and ZIP). "
            "Live OAuth/API sync is not configured in this app shell."
        )
        upload_tab, inventory_tab, prep_tab = st.tabs(["Upload", "Session Datasets", "Preparation Tips"])
        with upload_tab:
            source_options = list(CONNECTOR_UPLOAD_CONFIG.keys())
            source_label = st.selectbox(
                "Source system",
                source_options,
                index=0,
                key="files_source_system",
            )
            cfg = CONNECTOR_UPLOAD_CONFIG[source_label]
            st.caption(cfg["help"])
            st.caption(f"Typical inputs: {cfg['examples']}")
            prefix_default = "" if source_label == "General / Local File" else cfg["key"]
            prefix = st.text_input(
                "Optional dataset name prefix",
                value=prefix_default,
                key=f"files_prefix_{cfg['key']}",
                help="Use a prefix when you want imported datasets grouped by source or business unit.",
            )
            uploaded_files = st.file_uploader(
                "Choose files to import",
                type=cfg["accept"],
                accept_multiple_files=True,
                key=f"files_uploader_{cfg['key']}",
            )
            if st.button("Import selected files", key=f"files_import_btn_{cfg['key']}", use_container_width=True):
                if not uploaded_files:
                    st.error("Select at least one file to import.")
                else:
                    imported, notes, errors = _import_uploaded_files(
                        uploaded_files,
                        source_label=source_label,
                        prefix=prefix,
                    )
                    if imported:
                        imported_df = pd.DataFrame(imported)
                        st.success(
                            f"Imported {len(imported_df)} dataset(s) from {len(uploaded_files)} file(s)."
                        )
                        try:
                            st.dataframe(imported_df, use_container_width=True, hide_index=True)
                        except TypeError:
                            st.dataframe(imported_df, use_container_width=True)
                    for note in notes[:12]:
                        st.info(note)
                    if len(notes) > 12:
                        st.caption(f"Additional import notes not shown: {len(notes) - 12}")
                    for err in errors:
                        st.error(err)
        with inventory_tab:
            ss = st.session_state
            datasets = ss.get("datasets") or {}
            if not datasets:
                st.info("No datasets have been uploaded in this session yet.")
            else:
                inventory_df = _dataset_inventory_df()
                try:
                    st.dataframe(inventory_df, use_container_width=True, hide_index=True)
                except TypeError:
                    st.dataframe(inventory_df, use_container_width=True)
                dataset_names = list(datasets.keys())
                default_idx = 0
                active_dataset = ss.get("active_dataset")
                if active_dataset in dataset_names:
                    default_idx = dataset_names.index(active_dataset)
                selected_dataset = st.selectbox(
                    "Dataset",
                    dataset_names,
                    index=default_idx,
                    key="files_dataset_picker",
                )
                c1, c2, c3 = st.columns(3)
                if c1.button("Set active dataset", key="files_set_active", use_container_width=True):
                    _set_active_dataset(selected_dataset)
                    st.success(f"Active dataset set to {selected_dataset}.")
                    st.rerun()
                if c2.button("Remove dataset", key="files_remove_dataset", use_container_width=True):
                    _remove_dataset(selected_dataset)
                    st.success(f"Removed {selected_dataset}.")
                    st.rerun()
                if c3.button("Clear all datasets", key="files_clear_all", use_container_width=True):
                    _clear_all_datasets()
                    st.success("All session datasets were cleared.")
                    st.rerun()
                meta = (ss.get("dataset_meta") or {}).get(selected_dataset, {})
                if meta:
                    st.caption(
                        f"Source: {meta.get('source', 'Upload')} | "
                        f"Original file: {meta.get('original_name', '') or 'n/a'} | "
                        f"Loaded: {meta.get('loaded_at', '') or 'n/a'}"
                    )
                    if meta.get("notes"):
                        st.caption(f"Notes: {meta.get('notes')}")
                selected_df = datasets.get(selected_dataset)
                if isinstance(selected_df, pd.DataFrame):
                    _active_dataset_downloads(selected_dataset, selected_df)
                    st.markdown("### Preview")
                    st.dataframe(selected_df.head(200), use_container_width=True)
        with prep_tab:
            st.markdown("### Supported import flow")
            st.write(
                "For each supported platform, users can export data from the source system and then upload that export here. "
                "CSV, Excel, JSON, and ZIP bundles are supported in this shell."
            )
            prep_rows = []
            for name, cfg in CONNECTOR_UPLOAD_CONFIG.items():
                if name == "General / Local File":
                    continue
                prep_rows.append(
                    {
                        "Source": name,
                        "Accepted Types": ", ".join(cfg["accept"]).upper(),
                        "Notes": cfg["examples"],
                    }
                )
            prep_df = pd.DataFrame(prep_rows)
            try:
                st.dataframe(prep_df, use_container_width=True, hide_index=True)
            except TypeError:
                st.dataframe(prep_df, use_container_width=True)
            st.caption(
                "Slack ZIP exports are flattened into a combined message dataset when the archive matches the standard Slack export structure."
            )
    def _render_save_export_page():
        st.title("💾 Save / Export")
        ss = st.session_state
        datasets = ss.get("datasets") or {}
        active_name = ss.get("active_dataset")
        active_df = ss.get("df_ready")
        if not isinstance(active_df, pd.DataFrame):
            st.info("No active dataset is loaded yet. Go to Files to upload or select one.")
            return
        st.caption(f"Active dataset: {active_name or 'dataset'}")
        _active_dataset_downloads(active_name or "dataset", active_df)
        if datasets:
            st.markdown("---")
            st.download_button(
                "Download all session datasets as ZIP",
                data=_all_datasets_zip_bytes(),
                file_name="averisys_session_datasets.zip",
                mime="application/zip",
                key="download_all_datasets_zip",
                use_container_width=True,
            )
    # ================================================================
    # USERS PAGE (FIX)
    # ================================================================
    def _read_binary_file_safe(path: str) -> bytes:
        with open(path, "rb") as f:
            return f.read()
    def _build_users_workbook_bytes(df: pd.DataFrame) -> bytes:
        user_df = _normalize_users_df(df)
        login_df = user_df[USER_INPUT_COLUMNS].copy()
        full_df = user_df[USER_EXPORT_COLUMNS].copy()
        buf = io.BytesIO()
        try:
            with pd.ExcelWriter(buf, engine="openpyxl") as writer:
                login_df.to_excel(writer, sheet_name="Login_Users", index=False)
                full_df.to_excel(writer, sheet_name="Users_Full", index=False)
        except Exception:
            with pd.ExcelWriter(buf) as writer:
                login_df.to_excel(writer, sheet_name="Login_Users", index=False)
                full_df.to_excel(writer, sheet_name="Users_Full", index=False)
        return buf.getvalue()
    def _admin_download_buttons() -> None:
        users_df = _load_users()
        invites_df = _normalize_invites_df(_invites_load())
        users_xlsx_bytes = _build_users_workbook_bytes(users_df)
        invites_csv_bytes = invites_df.to_csv(index=False).encode("utf-8-sig")
        c1, c2 = st.columns(2)
        c1.download_button(
            "Download users.xlsx",
            data=users_xlsx_bytes,
            file_name="users.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="admin_download_users_xlsx",
            use_container_width=True,
        )
        c2.download_button(
            "Download invites.csv",
            data=invites_csv_bytes,
            file_name="invites.csv",
            mime="text/csv",
            key="admin_download_invites_csv",
            use_container_width=True,
        )
        st.caption(
            f"Registered users in export: {len(users_df.index)} | Invite rows in export: {len(invites_df.index)}"
        )
        st.caption("Security: password values are excluded from exported user workbooks. Invite records do not include passwords.")
        st.caption(f"User store: {SIGNUP_CSV}")
        st.caption(f"Excel mirror: {USERS_XLSX}")
        st.caption(f"Invite store: {INVITES_CSV}")
    def _users_page_fallback():
        dfu = _load_users()
        if dfu.empty:
            st.info("No users yet (create one via Signup).")
        else:
            dshow = dfu.copy()
            if "Password" in dshow.columns:
                dshow = dshow.drop(columns=["Password"])
            try:
                st.dataframe(dshow, use_container_width=True, hide_index=True)
            except TypeError:
                st.dataframe(dshow, use_container_width=True)
            st.caption("Security: password values are excluded from this view and from exported user workbooks.")
        st.markdown("---")
        st.subheader("Add user (admin)")
        c1, c2, c3 = st.columns(3)
        first = c1.text_input("First Name", key="adm_first")
        last = c2.text_input("Last Name", key="adm_last")
        email = c3.text_input("Email", key="adm_email")
        c4, c5, c6 = st.columns(3)
        phone = c4.text_input("Phone", key="adm_phone")
        user = c5.text_input("Username", key="adm_user")
        pwd = c6.text_input("Password", type="password", key="adm_pwd")
        c7, c8 = st.columns(2)
        plan = c7.selectbox("Plan", ["trial", "paid"], index=0, key="adm_plan")
        status = c8.selectbox("Status", ["active", "disabled"], index=0, key="adm_status")
        if st.button("Create user", key="adm_create_user"):
            email_clean = (email or "").strip()
            if not str(user).strip():
                st.error("Username is required.")
            elif (not email_clean) or ("@" not in email_clean):
                st.error("A valid email is required (needed for password resets).")
            else:
                df = _load_users()
                if (df["Username"].astype(str).str.lower().str.strip() == str(user).lower().strip()).any():
                    st.error("Username already exists.")
                else:
                    now = datetime.utcnow()
                    created_at = now.isoformat(timespec="seconds")
                    plan_v = str(plan or "trial").strip().lower()
                    status_v = str(status or "active").strip().lower()
                    trial_ends = ""
                    if plan_v == "trial":
                        trial_ends = (now + timedelta(days=TRIAL_DAYS)).isoformat(timespec="seconds")
                    df.loc[len(df)] = [
                        first, last, email_clean, phone,
                        user.strip(), pwd,
                        created_at, trial_ends, plan_v, status_v,
                    ]
                    _save_users(df)
                    st.success("User created.")
                    st.rerun()
        st.markdown("---")
        st.subheader("Delete user")
        df = _load_users()
        options = sorted([u for u in df["Username"].astype(str).tolist() if u.strip()])
        if not options:
            st.caption("No users to delete.")
        else:
            del_user = st.selectbox("Select user", options, key="adm_del_user")
            if st.button("Delete selected user", key="adm_delete_btn"):
                df2 = df[df["Username"].astype(str) != str(del_user)].copy()
                _save_users(df2)
                st.success("User deleted.")
                st.rerun()
    def _render_current_user_page():
        st.header("👤 User")
        username = str(st.session_state.get("current_user", "")).strip()
        row = _get_user_row_by_username(username)
        if not row:
            st.error("Current user record could not be loaded.")
            return
        details = pd.DataFrame(
            [
                {"Field": "Username", "Value": str(row.get("Username", "")).strip()},
                {"Field": "First Name", "Value": str(row.get("First Name", "")).strip()},
                {"Field": "Last Name", "Value": str(row.get("Last Name", "")).strip()},
                {"Field": "Email", "Value": str(row.get("Email", "")).strip()},
                {"Field": "Phone", "Value": str(row.get("Phone", "")).strip()},
                {"Field": "Plan", "Value": str(row.get("Plan", "trial")).strip() or "trial"},
                {"Field": "Status", "Value": str(row.get("Status", "active")).strip() or "active"},
                {"Field": "Created At", "Value": str(row.get("Created At", "")).strip()},
                {"Field": "Trial Ends At", "Value": str(row.get("Trial Ends At", "")).strip()},
            ]
        )
        try:
            st.dataframe(details, use_container_width=True, hide_index=True)
        except TypeError:
            st.dataframe(details, use_container_width=True)
        trial_ends = str(row.get("Trial Ends At", "")).strip()
        if trial_ends:
            st.caption(f"Trial ends: {trial_ends}")
        st.info("Your account page is available here. User administration remains restricted to admin users.")
    def _render_users_page():
        st.header("👥 Users")
        _admin_download_buttons()
        st.markdown("---")
        if callable(_users_page):
            try:
                try:
                    _users_page(
                        app_name=APP_NAME,
                        signup_csv=SIGNUP_CSV,
                        invites_csv=INVITES_CSV,
                        resets_csv=RESETS_CSV,
                    )
                    return
                except TypeError:
                    _users_page()
                    return
            except Exception as e:
                st.error("Users page failed to load. Falling back to built-in Users Manager.")
                st.exception(e)
                st.code(traceback.format_exc())
                _users_page_fallback()
                return
        _users_page_fallback()
    # ================================================================
    # SIDEBAR NAVIGATION
    # ================================================================
    def set_page(p):
        st.session_state["page"] = p
        st.rerun()
    def _configured_admin_usernames() -> set[str]:
        admins: set[str] = set()
        raw_values = [
            os.getenv("AVERISYS_ADMIN_USERS"),
            os.getenv("ADMIN_USERS"),
            os.getenv("AVERISYS_ADMIN_USER"),
            os.getenv("ADMIN_USER"),
        ]
        for raw_env in raw_values:
            raw_env = str(raw_env or "").strip()
            if raw_env:
                admins.update({x.strip() for x in raw_env.split(",") if x.strip()})
        try:
            secret_candidates = []
            if "admin_users" in st.secrets:
                secret_candidates.append(st.secrets["admin_users"])
            if "admin_user" in st.secrets:
                secret_candidates.append(st.secrets["admin_user"])
            if "app" in st.secrets:
                if "admin_users" in st.secrets["app"]:
                    secret_candidates.append(st.secrets["app"]["admin_users"])
                if "admin_user" in st.secrets["app"]:
                    secret_candidates.append(st.secrets["app"]["admin_user"])
            for secret_value in secret_candidates:
                if isinstance(secret_value, str):
                    admins.update({x.strip() for x in secret_value.split(",") if x.strip()})
                elif isinstance(secret_value, (list, tuple, set)):
                    admins.update({str(x).strip() for x in secret_value if str(x).strip()})
        except Exception:
            pass
        return {x.lower() for x in admins if x and str(x).strip().lower() != "your_username"}
    def _fallback_admin_usernames_from_store() -> set[str]:
        """
        If no explicit admin username is configured, promote a sensible fallback so
        the original owner/admin account can still reach the Users page:
          1) exact usernames admin / administrator / owner
          2) otherwise the earliest created account
        """
        try:
            if _configured_admin_usernames():
                return set()
            df = _load_users()
            if df is None or df.empty or "Username" not in df.columns:
                return set()
            df = df.copy()
            df["Username"] = df["Username"].astype(str).str.strip()
            df = df[df["Username"] != ""].copy()
            if df.empty:
                return set()
            lower_usernames = df["Username"].astype(str).str.lower().str.strip()
            explicit_mask = lower_usernames.isin({"admin", "administrator", "owner"})
            if explicit_mask.any():
                return set(lower_usernames[explicit_mask].tolist())
            if "Created At" in df.columns:
                df["__created_sort"] = pd.to_datetime(df["Created At"], errors="coerce")
                df["__row_order"] = range(len(df))
                df = df.sort_values(["__created_sort", "__row_order"], na_position="last")
            first_user = str(df.iloc[0].get("Username", "")).strip().lower()
            return {first_user} if first_user else set()
        except Exception:
            return set()
    def _admin_usernames() -> set[str]:
        admins = _configured_admin_usernames()
        if admins:
            return admins
        return _fallback_admin_usernames_from_store()
    def is_admin_user() -> bool:
        current_user = str(st.session_state.get("current_user", "")).strip().lower()
        return bool(current_user) and current_user in _admin_usernames()
    def render_sidebar():
        ss = st.session_state
        ss.setdefault("analysis_menu_open", False)
        def toggle_analysis():
            ss["analysis_menu_open"] = not ss.get("analysis_menu_open", False)
        with st.sidebar:
            st.title(APP_NAME)
            current_user = str(ss.get("current_user", "")).strip()
            if current_user:
                st.caption(f"Welcome, {current_user}")
            else:
                st.caption("Welcome")
            if is_admin_user() and DEBUG_UI:
                with st.expander("Storage paths (debug)", expanded=False):
                    st.code(
                        f"PRIVATE_STORE_DIR = {PRIVATE_STORE_DIR}\n"
                        f"SIGNUP_CSV       = {SIGNUP_CSV}\n"
                        f"USERS_XLSX       = {USERS_XLSX}\n"
                        f"INVITES_CSV      = {INVITES_CSV}\n"
                        f"RESETS_CSV       = {RESETS_CSV}\n"
                        f"PRIVATE_STORE_ERROR = {st.session_state.get('PRIVATE_STORE_ERROR', '')}\n"
                        f"DATA_DIR_FAILURES = {st.session_state.get('DATA_DIR_FAILURES', [])}\n"
                    )
            active_name = ss.get("active_project_name")
            if active_name:
                st.caption(f"Active project: {active_name}")
            else:
                st.caption("Active project: (none)")
            st.button("Home", on_click=lambda: set_page("home"), use_container_width=True, key="nav_home")
            st.button("Files", on_click=lambda: set_page("files"), use_container_width=True, key="nav_files")
            st.button("Dashboard", on_click=lambda: set_page("dashboard"), use_container_width=True, key="nav_dashboard")
            st.button("Save/Export", on_click=lambda: set_page("save"), use_container_width=True, key="nav_save_export")
            st.button("Analysis", on_click=toggle_analysis, use_container_width=True, key="nav_analysis")
            if ss.get("analysis_menu_open", False):
                st.markdown("---")
                st.markdown("Describe")
                st.button(
                    "Descriptive statistics: Report mean, median, and %.",
                    on_click=lambda: set_page("descriptives"),
                    use_container_width=True,
                    key="nav_descriptives",
                )
                st.markdown("Compare numeric outcomes")
                st.button("T-test & Mixed ANOVA: Compare two or more groups or times.", on_click=lambda: set_page("t_tests"), use_container_width=True, key="nav_ttest")
                st.button("ANOVA/MANOVA: Compare three or more groups in one or multiple outcomes.", on_click=lambda: set_page("manova"), use_container_width=True, key="nav_manova")
                st.markdown("Relate")
                st.button("Crosstab: Test if grouping variables are related.", on_click=lambda: set_page("chi_square"), use_container_width=True, key="nav_chi_square")
                st.button("Path analysis: Model paths (X → M → Y).", on_click=lambda: set_page("sem"), use_container_width=True, key="nav_sem")
                st.markdown("Predict")
                st.button("Time series: Model trend over time.", on_click=lambda: set_page("time_series"), use_container_width=True, key="nav_time_series")
                st.button("Regression & Machine learning: Build predictive models.", on_click=lambda: set_page("machine_learning_predictive_analytics"), use_container_width=True,    
                key="nav_ml")
                st.markdown("Time-to-event")
                st.button("Survival analysis: Model time to an event.", on_click=lambda: set_page("cox"), use_container_width=True, key="nav_survival")
                st.markdown("Analyze text")
                st.button("Qualitative analysis: Summarize themes.", on_click=lambda: set_page("qualitative_thematic_analysis"), use_container_width=True, key="nav_qual")
                st.markdown("---")
            st.button("Support", on_click=lambda: set_page("ai_console"), use_container_width=True, key="nav_support")
            user_nav_label = "Users" if is_admin_user() else "User"
            st.button(user_nav_label, on_click=lambda: set_page("users"), use_container_width=True, key="nav_users")
            render_ai_assistant_sidebar()
            render_email_export_sidebar()
            try:
                from utils.global_formatting import global_formatting_sidebar  # type: ignore
                global_formatting_sidebar()
            except Exception:
                pass
            if st.button("Logout", use_container_width=True, key="btn_logout"):
                try:
                    if (
                        save_session_to_project is not None
                        and ss.get("login_complete")
                        and ss.get("current_user")
                        and ss.get("active_project_id")
                        and (not _is_shared_project_session())
                    ):
                        save_session_to_project(
                            ss["current_user"],
                            ss["active_project_id"],
                            ss=ss,
                            save_df=True,
                        )
                except Exception:
                    pass
                for k in list(st.session_state.keys()):
                    if k not in ("__cached__",):
                        del st.session_state[k]
                st.success("Logged out.")
                st.rerun()
    # ================================================================
    # PAGE ROUTER
    # ================================================================
    def route_page():
        ss = st.session_state
        page = ss.get("page", "home")
        if ss.get("invite_error"):
            st.error(str(ss.get("invite_error")))
            ss["invite_error"] = None
        if ss.get("invite_success"):
            st.success(str(ss.get("invite_success")))
            ss["invite_success"] = None
        if page == "home":
            st.title(f"📊 {APP_NAME} Dashboard")
            st.write("Use the sidebar to navigate.")
            df = ss.get("df_ready")
            if isinstance(df, pd.DataFrame):
                st.subheader("Active Dataset")
                st.dataframe(df.head(), use_container_width=True)
            else:
                st.info("No dataset loaded.")
            return
        if page == "users":
            if is_admin_user():
                _render_users_page()
            else:
                _render_current_user_page()
            return
        # Do not intercept "files" here.
        # Let pages_manual/files.py own the Files page.
        # Do not intercept "save" when a dedicated Save/Export page exists.
        # This restores pages_manual/save.py so publications appear again.
        if page == "save":
            manual_save_path = os.path.join(PAGES_DIR, "save.py")
            if not os.path.exists(manual_save_path):
                _render_save_export_page()
                return
        if page == "dashboard":
            ctx = ss.get("invite_context")
            if isinstance(ctx, dict) and str(ctx.get("dashboard", "")).strip():
                dash = str(ctx.get("dashboard", "")).strip()
                role = str(ctx.get("role", "")).strip() or "Viewer"
                inviter = str(ctx.get("inviter", "")).strip()
                project_name = str(ctx.get("project_name", "")).strip()
                inviter_txt = f" — invited by {inviter}" if inviter else ""
                project_txt = f" | project: **{project_name}**" if project_name else ""
                st.info(f"🔗 Shared access: **{dash}** (role: **{role}**){project_txt}{inviter_txt}")
            try:
                from utils.dashboard import dashboard_page  # type: ignore
                dashboard_page()
            except Exception as e:
                st.error("Dashboard failed to load. The underlying exception is shown below.")
                st.exception(e)
                st.code(traceback.format_exc())
            return
        expected_path = os.path.join(PAGES_DIR, f"{page}.py")
        if not os.path.exists(expected_path):
            st.error(f"Page '{page}' not found.")
            st.caption(f"Expected file: {expected_path}")
            return
        module_name = f"{PAGES_PACKAGE}.{page}"
        try:
            if module_name in sys.modules:
                module = importlib.reload(sys.modules[module_name])
            else:
                module = importlib.import_module(module_name)
            if hasattr(module, "app"):
                module.app()
            else:
                st.error(f"Page '{page}' has no app() function.")
        except Exception as e:
            st.error(f"Failed to load page '{page}'. The underlying exception is shown below.")
            st.exception(e)
            st.code(traceback.format_exc())
    # ================================================================
    # MAIN ENTRYPOINT
    # ================================================================
    def main():
        ensure_auth()
        if st.session_state.get("login_complete"):
            _enforce_logged_in_user_access()
            try:
                from utils.global_formatting import init_global_formatting  # type: ignore
                init_global_formatting()
            except Exception:
                pass
            invite_ctx = st.session_state.get("invite_context")
            if isinstance(invite_ctx, dict) and invite_ctx:
                shared_ok, shared_msg = _load_shared_dashboard_into_session(invite_ctx)
                if shared_msg:
                    st.session_state["invite_error"] = shared_msg
            apply_global_formatting_once()
            render_sidebar()
            route_page()
            try:
                if (
                    autosave_project_if_needed is not None
                    and st.session_state.get("current_user")
                    and st.session_state.get("active_project_id")
                    and (not _is_shared_project_session())
                ):
                    autosave_project_if_needed(
                        st.session_state["current_user"],
                        st.session_state["active_project_id"],
                        ss=st.session_state,
                        min_interval_seconds=15,
                    )
            except Exception:
                pass
    main()
if __name__ == "__main__":
    app()