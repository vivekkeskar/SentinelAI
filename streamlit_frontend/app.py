import hashlib
import http.cookiejar
import json
import re
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

import extra_streamlit_components as stx
import pandas as pd
import plotly.graph_objects as go
import requests
from requests.adapters import HTTPAdapter
import streamlit as st
from urllib3.util.retry import Retry

from pdf_report import generate_pdf

API_URL = "https://sentinelai-dfg0.onrender.com"
COOKIE_NAME = "sentinelai_session"
STYLE_PATH = Path(__file__).with_name("style.css")

PAGE_MAP = {
    "overview": "Overview",
    "analyzer": "Log Analyzer",
    "investigations": "Investigations",
}

PAGE_SLUGS = {name: slug for slug, name in PAGE_MAP.items()}

ERROR_PATTERN = re.compile(r"\b(ERROR|FATAL|CRITICAL)\b", re.IGNORECASE)
WARN_PATTERN = re.compile(r"\b(WARN|WARNING)\b", re.IGNORECASE)
BR_PATTERN = re.compile(r"<br\s*/?>", re.IGNORECASE)

WARMUP_INTERVAL_SECONDS = 90
COOKIE_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
MAX_INCIDENT_CACHE = 30
MAX_PDF_CACHE = 20

SESSION_USER_KEYS = (
    "token",
    "user",
    "records",
    "result",
    "detail",
    "incident_cache",
    "pdf_cache",
    "dashboard_cache",
    "selected_incident_id",
    "login_error",
    "persist_login",
    "analyze_in_flight",
)

DEFAULTS = {
    "token": None,
    "user": None,
    "page": "Overview",
    "records": None,
    "records_version": 0,
    "result": None,
    "detail": None,
    "incident_cache": {},
    "pdf_cache": {},
    "dashboard_cache": None,
    "selected_incident_id": None,
    "session_initialized": False,
    "persist_login": False,
    "pending_logout": False,
    "session_expired": False,
    "analyze_in_flight": False,
    "cookie_op_seq": 0,
    "login_error": None,
}

st.set_page_config(
    page_title="SentinelAI",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded",
)


# ================= CACHED STATIC RESOURCES =================


@st.cache_data(show_spinner=False)
def load_stylesheet(path_str: str, mtime: float) -> str:
    return "<style>" + Path(path_str).read_text(encoding="utf-8") + "</style>"


class _BlockAllCookies(http.cookiejar.CookiePolicy):
    """Ensure the shared HTTP connection pool never stores or leaks cookies."""

    netscape = True
    rfc2965 = False
    hide_cookie2 = False

    def set_ok(self, cookie, request):
        return False

    def return_ok(self, cookie, request):
        return False

    def domain_return_ok(self, domain, request):
        return False

    def path_return_ok(self, path, request):
        return False


_http_local = threading.local()


def _create_http_session() -> requests.Session:
    session = requests.Session()
    session.cookies.set_policy(_BlockAllCookies())

    # Retry ONLY idempotent GET/HEAD requests on transient errors.
    # POST endpoints (/auth/login, /auth/register, /analyze) are never retried,
    # including on connection failures.
    retry = Retry(
        connect=0,
        read=1,
        status=1,
        redirect=False,
        other=0,
        backoff_factor=0.4,
        status_forcelist=[502, 503, 504],
        allowed_methods=frozenset(["GET", "HEAD"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(
        pool_connections=10,
        pool_maxsize=10,
        max_retries=retry,
    )
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


def get_http_session() -> requests.Session:
    """Return a thread-local requests.Session for safe concurrent connection reuse."""
    session = getattr(_http_local, "session", None)
    if session is None:
        session = _create_http_session()
        _http_local.session = session
    return session


class _WarmupState:
    def __init__(self):
        self.lock = threading.Lock()
        self.last_attempt = 0.0
        self.in_flight = False


@st.cache_resource(show_spinner=False)
def get_warmup_state() -> _WarmupState:
    return _WarmupState()


def _ping_backend_health():
    state = get_warmup_state()
    try:
        get_http_session().get(
            API_URL + "/health",
            headers={"Accept": "application/json"},
            timeout=(5, 45),
        )
    except requests.RequestException:
        pass
    finally:
        with state.lock:
            state.in_flight = False


def trigger_backend_warmup():
    """Wake Render backend asynchronously without blocking Streamlit renders."""
    state = get_warmup_state()
    now = time.monotonic()

    with state.lock:
        if state.in_flight or (now - state.last_attempt) < WARMUP_INTERVAL_SECONDS:
            return
        state.in_flight = True
        state.last_attempt = now

    thread = threading.Thread(target=_ping_backend_health, daemon=True)
    thread.start()


def get_css_html() -> str:
    mtime = STYLE_PATH.stat().st_mtime
    return load_stylesheet(str(STYLE_PATH), mtime)


st.html(get_css_html())

for _key, _value in DEFAULTS.items():
    if _key not in st.session_state:
        st.session_state[_key] = (
            _value.copy() if isinstance(_value, dict) else _value
        )


# ================= SESSION COOKIE BRIDGE =================


class SessionCookieManager(stx.CookieManager):
    """Lightweight cookie bridge that avoids duplicate style injection and KeyErrors."""

    def __init__(self):
        from extra_streamlit_components.CookieManager import _component_func

        self.cookie_manager = _component_func
        self.cookies = {}
        self.ready = False

    def load_all(self, key="sentinelai_cookie_manager"):
        response = self.cookie_manager(
            method="getAll",
            key=key,
            default=None,
        )
        self.ready = isinstance(response, dict)
        self.cookies = response if self.ready else {}
        return self.cookies

    def write_cookie(
        self,
        cookie: str,
        value: str,
        *,
        key: str,
        max_age: int,
        expires_at: datetime,
    ) -> bool:
        options = {
            "path": "/",
            "expires": expires_at.isoformat(),
            "maxAge": max_age,
            "secure": True,
            "sameSite": "lax",
        }
        result = self.cookie_manager(
            method="set",
            cookie=cookie,
            value=value,
            options=options,
            key=key,
            default=False,
        )
        return bool(result)

    def clear_cookie(self, cookie: str, *, key: str) -> bool:
        # Expire with matching attributes (path="/", sameSite="lax", secure=True)
        # instead of extra_streamlit_components' delete(), which hardcodes
        # samesite="strict" and raises KeyError when the key is absent.
        return self.write_cookie(
            cookie,
            "",
            key=key,
            max_age=0,
            expires_at=COOKIE_EPOCH,
        )


cookie_bridge = SessionCookieManager()


# ================= SESSION & NAVIGATION HELPERS =================


def reset_user_session_data():
    """Clear all user-scoped state so data never leaks across sessions/accounts."""
    for key in SESSION_USER_KEYS:
        if key in ("incident_cache", "pdf_cache"):
            st.session_state[key] = {}
        elif key in ("persist_login", "analyze_in_flight"):
            st.session_state[key] = False
        else:
            st.session_state[key] = None
    st.session_state.records_version = st.session_state.get("records_version", 0) + 1


def cache_incident_detail(incident_id, detail: dict):
    """Store incident detail in a bounded per-session cache."""
    cache = st.session_state.incident_cache
    if incident_id not in cache and len(cache) >= MAX_INCIDENT_CACHE:
        oldest_key = next(iter(cache))
        cache.pop(oldest_key, None)
    cache[incident_id] = detail


def initiate_logout(rerun=True, expired=False):
    reset_user_session_data()
    st.session_state.session_initialized = True
    st.session_state.pending_logout = True
    st.session_state.session_expired = bool(expired)
    st.session_state.cookie_op_seq = st.session_state.get("cookie_op_seq", 0) + 1
    st.session_state.page = "Overview"

    if st.query_params:
        st.query_params.clear()

    if rerun:
        st.rerun()


def sync_query_page(slug: str):
    if st.query_params.get("page") != slug:
        st.query_params["page"] = slug


def navigate(page: str):
    st.session_state.page = page
    slug = PAGE_SLUGS.get(page, "overview")
    sync_query_page(slug)


def select_incident(incident_id):
    st.session_state.selected_incident_id = incident_id
    cached = st.session_state.incident_cache.get(incident_id)
    st.session_state.detail = cached


def clear_selected_incident():
    st.session_state.selected_incident_id = None
    st.session_state.detail = None


# ================= THREAD-SAFE API CLIENT =================


def _request_timeout(endpoint: str):
    if endpoint == "/health":
        return (5, 10)
    if endpoint == "/analyze":
        return (10, 180)
    if endpoint in ("/auth/login", "/auth/register"):
        return (10, 65)
    return (10, 45)


def api_request(method: str, endpoint: str, payload=None, token=None):
    """Pure, thread-safe HTTP call using shared connection pool.

    Never reads or mutates st.session_state and never caches user responses.
    Returns a dict: {"response": Response|None, "error": str|None, "unauthorized": bool}.
    """
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        response = get_http_session().request(
            method,
            API_URL + endpoint,
            json=payload,
            headers=headers,
            timeout=_request_timeout(endpoint),
            allow_redirects=False,
        )
        return {
            "response": response,
            "error": None,
            "unauthorized": bool(token) and response.status_code == 401,
        }
    except requests.exceptions.Timeout:
        if endpoint == "/analyze":
            return {
                "response": None,
                "error": (
                    "The request timed out. Check investigation "
                    "history before submitting again."
                ),
                "unauthorized": False,
            }
        return {
            "response": None,
            "error": (
                "The backend service took too long to respond. "
                "It may be waking up after inactivity—please try again."
            ),
            "unauthorized": False,
        }
    except requests.exceptions.RequestException:
        return {
            "response": None,
            "error": (
                "Unable to connect to SentinelAI. "
                "The backend service may be starting up—please try again shortly."
            ),
            "unauthorized": False,
        }


def api(method: str, endpoint: str, payload=None, auth=True, error_slot=None):
    token = st.session_state.token if auth else None
    outcome = api_request(method, endpoint, payload=payload, token=token)

    if auth and outcome["unauthorized"]:
        initiate_logout(rerun=True, expired=True)
        return None

    if outcome["error"]:
        target = error_slot if error_slot is not None else st
        target.error(outcome["error"])
        return None

    return outcome["response"]


def show_error(response, target=None):
    if response is None:
        return

    messages = {
        400: "Invalid request.",
        401: "Invalid email or password.",
        403: "Access denied.",
        404: "Investigation not found.",
        409: "An account with this email already exists.",
        422: "Please check your input.",
        429: "Request limit reached. Try again shortly.",
        500: "Investigation service encountered an error.",
        502: "Service is starting up or temporarily unavailable. Please try again.",
        503: "Service is starting up or temporarily unavailable. Please try again.",
        504: "Investigation request timed out. Please try again.",
    }

    dest = target if target is not None else st
    dest.error(
        messages.get(
            response.status_code,
            f"Request failed ({response.status_code}).",
        )
    )


def get_sources(value):
    if not value:
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return [value]
    return value if isinstance(value, list) else [value]


def clean_text(value):
    return BR_PATTERN.sub("\n", str(value or "Not available"))


def date_label(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.strftime("%d %b %Y, %H:%M")
    except (ValueError, TypeError):
        return str(value or "Not available")


def get_cached_pdf(report: dict) -> bytes:
    incident_id = report.get("incident_id", report.get("id", "N/A"))
    fingerprint = hashlib.sha256(
        json.dumps(
            {
                "id": incident_id,
                "logs": report.get("logs", ""),
                "log_analysis": report.get("log_analysis", ""),
                "root_cause": report.get("root_cause", ""),
                "solution": report.get("solution", ""),
                "rag_sources": report.get("rag_sources", []),
            },
            sort_keys=True,
            default=str,
        ).encode("utf-8")
    ).hexdigest()

    cache_key = f"{incident_id}:{fingerprint}"
    cached = st.session_state.pdf_cache.get(cache_key)
    if cached is not None:
        return cached

    pdf_bytes = generate_pdf(report)
    # Keep per-session PDF cache bounded.
    if len(st.session_state.pdf_cache) >= MAX_PDF_CACHE:
        st.session_state.pdf_cache.clear()
    st.session_state.pdf_cache[cache_key] = pdf_bytes
    return pdf_bytes


# ================= LOCALIZED LOADING & SKELETON COMPONENTS =================


def inline_loader_html(message: str, detail: str = "") -> str:
    sub = f"<small>{escape(detail)}</small>" if detail else ""
    return (
        '<div class="inline-loader">'
        '<span class="inline-loader-spinner"></span>'
        f"<div>{escape(message)}{sub}</div>"
        "</div>"
    )


def render_kpi_skeletons(slot):
    with slot.container():
        for col in st.columns(4):
            with col:
                st.html(
                    '<div class="skeleton-card">'
                    '<div class="skeleton-block skeleton-line-sm"></div>'
                    '<div class="skeleton-block skeleton-line-lg"></div>'
                    '<div class="skeleton-block skeleton-line-xs"></div>'
                    "</div>"
                )


def render_chart_skeleton(slot):
    with slot.container():
        st.html('<div class="skeleton-block skeleton-chart"></div>')


def render_rows_skeleton(slot, count: int = 4):
    rows = "".join('<div class="skeleton-block skeleton-row"></div>' for _ in range(count))
    slot.html(rows)


def render_report_skeleton(slot):
    slot.html(
        '<div class="skeleton-report">'
        '<div class="skeleton-block skeleton-line-sm"></div>'
        '<div class="skeleton-block skeleton-line-lg"></div>'
        '<div class="skeleton-block skeleton-row"></div>'
        '<div class="skeleton-block skeleton-row"></div>'
        "</div>"
    )


# ================= UI COMPONENTS =================


def brand():
    st.html(
        """
    <div class="brand">
        <div class="brand-logo">S</div>
        <div>
            <div class="brand-name">SentinelAI<span>.</span></div>
            <div class="brand-caption">INCIDENT INTELLIGENCE</div>
        </div>
    </div>
    """
    )


def header(label, title, description):
    st.html(
        f"""
    <div class="page-header">
        <div class="eyebrow">{escape(label)}</div>
        <div class="page-title">{escape(title)}</div>
        <div class="page-description">
            {escape(description)}
        </div>
    </div>
    """
    )


def metric(label, value, description, symbol, color):
    st.html(
        f"""
    <div class="metric-card">
        <div class="metric-top">
            <span>{escape(label)}</span>
            <span class="metric-icon {color}">{symbol}</span>
        </div>
        <div class="metric-value">{escape(str(value))}</div>
        <div class="muted">{escape(description)}</div>
    </div>
    """
    )


def render_profile_html(user):
    user = user or {}
    name = escape(str(user.get("name", "User")))
    email = escape(str(user.get("email", "")))
    return f"""
    <div class="profile">
        <div class="avatar">{name[:1].upper()}</div>
        <div class="profile-info">
            <b>{name}</b>
            <small>{email}</small>
        </div>
    </div>
    """


# ================= AUTHENTICATION =================


def auth_page():
    # Start waking the Render backend in the background while user enters credentials.
    trigger_backend_warmup()

    st.html(
        """
    <style>
    [data-testid="stSidebar"],
    [data-testid="stSidebarCollapsedControl"] {
        display:none !important;
    }
    .stApp {
        background:radial-gradient(
            ellipse at 50% 5%,
            #162B4D 0%,
            #080D17 55%
        ) !important;
    }
    </style>
    """
    )

    _, center, _ = st.columns([1, 1.2, 1])

    with center:
        st.html(
            """
        <div class="auth-brand">
            <div class="auth-logo">S</div>
            <div class="auth-title">SentinelAI.</div>
            <div class="muted">
                Intelligent incident investigation
            </div>
        </div>
        """
        )

        with st.container(border=True, key="auth_card"):
            login_tab, register_tab = st.tabs(["Sign in", "Create account"])

            with login_tab:
                st.markdown("### Welcome back")
                st.caption("Sign in to your investigation workspace.")

                with st.form("sentinel_login", border=False):
                    login_email = st.text_input(
                        "Email address",
                        placeholder="you@company.com",
                        key="login_email",
                    )
                    login_password = st.text_input(
                        "Password",
                        type="password",
                    )
                    login_submitted = st.form_submit_button(
                        "Sign in",
                        type="primary",
                        width="stretch",
                    )

                login_status = st.empty()

                if st.session_state.get("session_expired") and not login_submitted:
                    login_status.warning("Your session has expired. Please sign in again.")

                if login_submitted:
                    email = login_email.strip()
                    password = login_password
                    st.session_state.login_error = None
                    st.session_state.session_expired = False

                    if not email or not password:
                        st.session_state.login_error = "Enter your email and password."
                    else:
                        login_status.html(
                            inline_loader_html(
                                "Signing in to SentinelAI...",
                                "If the backend was asleep, the first request may take up to 60 seconds.",
                            )
                        )
                        outcome = api_request(
                            "POST",
                            "/auth/login",
                            payload={"email": email, "password": password},
                            token=None,
                        )
                        login_status.empty()

                        if outcome["error"]:
                            st.session_state.login_error = outcome["error"]
                        else:
                            response = outcome["response"]
                            if response.status_code == 200:
                                try:
                                    data = response.json()
                                except ValueError:
                                    data = {}

                                if not data.get("access_token") or not data.get("user"):
                                    st.session_state.login_error = (
                                        "Invalid authentication response."
                                    )
                                else:
                                    reset_user_session_data()
                                    st.session_state.update(
                                        {
                                            "token": data["access_token"],
                                            "user": data["user"],
                                            "page": "Overview",
                                            "persist_login": True,
                                            "pending_logout": False,
                                            "session_initialized": True,
                                            "cookie_op_seq": (
                                                st.session_state.get("cookie_op_seq", 0) + 1
                                            ),
                                        }
                                    )
                                    sync_query_page("overview")
                                    st.rerun()

                            elif response.status_code == 401:
                                st.session_state.login_error = (
                                    "Invalid email or password."
                                )
                            elif response.status_code == 429:
                                st.session_state.login_error = (
                                    "Too many attempts. Please wait."
                                )
                            elif response.status_code in (502, 503, 504):
                                st.session_state.login_error = (
                                    "Backend service is starting up. Please try again in a moment."
                                )
                            else:
                                st.session_state.login_error = (
                                    f"Login failed (HTTP {response.status_code})."
                                )

                if st.session_state.get("login_error"):
                    login_status.error(st.session_state.login_error)

            with register_tab:
                st.markdown("### Create your workspace")
                st.caption("Start investigating incidents with AI.")

                with st.form("register", border=False):
                    name = st.text_input("Full name", key="register_name")
                    email = st.text_input("Email address", key="register_email")
                    password = st.text_input(
                        "Password",
                        type="password",
                        key="register_password",
                    )
                    confirm = st.text_input(
                        "Confirm password",
                        type="password",
                        key="register_confirm",
                    )
                    submit = st.form_submit_button(
                        "Create account",
                        type="primary",
                        width="stretch",
                    )

                register_status = st.empty()

                if submit:
                    if len(name.strip()) < 2 or not email.strip():
                        register_status.warning("Enter a valid name and email.")
                    elif len(password) < 8:
                        register_status.warning(
                            "Password must contain at least 8 characters."
                        )
                    elif password != confirm:
                        register_status.warning("Passwords do not match.")
                    else:
                        register_status.html(
                            inline_loader_html(
                                "Creating your account...",
                                "If the backend was asleep, the first request may take up to 60 seconds.",
                            )
                        )
                        response = api(
                            "POST",
                            "/auth/register",
                            {
                                "name": name.strip(),
                                "email": email.strip(),
                                "password": password,
                            },
                            auth=False,
                            error_slot=register_status,
                        )

                        if response is not None:
                            if response.status_code == 201:
                                register_status.success(
                                    "Account created. You can now sign in."
                                )
                            else:
                                show_error(response, target=register_status)

        st.html(
            """
        <div class="auth-footer">
            Secure authentication · Private workspace
            <br><br>© SentinelAI
        </div>
        """
        )


# ================= SIDEBAR =================


def sidebar():
    with st.sidebar:
        brand()

        st.html('<div class="nav-label">WORKSPACE</div>')

        pages = [
            ("Overview", ":material/dashboard:"),
            ("Log Analyzer", ":material/terminal:"),
            ("Investigations", ":material/history:"),
        ]

        for page, symbol in pages:
            st.button(
                page,
                icon=symbol,
                key=f"nav_{page}",
                type="primary" if st.session_state.page == page else "secondary",
                width="stretch",
                on_click=navigate,
                args=(page,),
            )

        profile_slot = st.empty()
        if st.session_state.user:
            profile_slot.html(render_profile_html(st.session_state.user))
        else:
            profile_slot.html('<div class="skeleton-block skeleton-profile"></div>')

        if st.button(
            "Sign out",
            icon=":material/logout:",
            key="sidebar_sign_out",
            width="stretch",
        ):
            initiate_logout(rerun=True)

        st.html(
            """
        <div class="sidebar-footer">
            SENTINELAI / WORKSPACE
        </div>
        """
        )

    return profile_slot


# ================= DATA LOADING (PARALLEL ON SESSION RESTORE) =================


def fetch_missing_session_data(need_user: bool, need_records: bool):
    """Fetch /auth/me and /incidents concurrently when restoring a session."""
    token = st.session_state.token
    if not token or (not need_user and not need_records):
        return {}, None

    tasks = {}
    with ThreadPoolExecutor(max_workers=2) as executor:
        if need_user:
            tasks["user"] = executor.submit(api_request, "GET", "/auth/me", None, token)
        if need_records:
            tasks["records"] = executor.submit(
                api_request, "GET", "/incidents", None, token
            )
        results = {name: future.result() for name, future in tasks.items()}

    # If any authenticated call returned 401, clear session immediately.
    if any(outcome["unauthorized"] for outcome in results.values()):
        initiate_logout(rerun=True, expired=True)
        return {}, None

    first_error = None

    if "user" in results:
        user_outcome = results["user"]
        if user_outcome["error"]:
            first_error = user_outcome["error"]
        elif user_outcome["response"].status_code == 200:
            st.session_state.user = user_outcome["response"].json()
        else:
            first_error = user_outcome["response"]

    if "records" in results:
        rec_outcome = results["records"]
        if rec_outcome["error"]:
            first_error = first_error or rec_outcome["error"]
        elif rec_outcome["response"].status_code == 200:
            st.session_state.records = rec_outcome["response"].json().get(
                "incidents", []
            )
            st.session_state.records_version = (
                st.session_state.get("records_version", 0) + 1
            )
        else:
            first_error = first_error or rec_outcome["response"]

    return results, first_error


def ensure_user_loaded(profile_slot, error_slot):
    if st.session_state.user:
        return True

    _, err = fetch_missing_session_data(need_user=True, need_records=False)
    if st.session_state.user:
        profile_slot.html(render_profile_html(st.session_state.user))
        return True

    if isinstance(err, str):
        error_slot.error(err)
    elif err is not None:
        show_error(err, target=error_slot)
    return False


# ================= DASHBOARD =================


def _build_dashboard_view_model(records):
    today = datetime.now(timezone.utc).date()
    newest = records[0] if records else {}
    cache_key = (
        st.session_state.get("records_version", 0),
        len(records),
        newest.get("id"),
        str(newest.get("created_at", "")),
        today.isoformat(),
    )

    cached = st.session_state.get("dashboard_cache")
    if cached and cached.get("key") == cache_key:
        return cached

    dates = [today - timedelta(days=i) for i in range(6, -1, -1)]
    counts = Counter()

    for item in records:
        try:
            dt = datetime.fromisoformat(str(item.get("created_at")).replace("Z", "+00:00"))
            if dt.tzinfo:
                dt = dt.astimezone(timezone.utc)
            counts[dt.date()] += 1
        except (ValueError, TypeError):
            pass

    weekly = sum(counts[d] for d in dates)

    fig = go.Figure(
        go.Bar(
            x=[d.strftime("%a %d") for d in dates],
            y=[counts[d] for d in dates],
            marker_color="#4F8CFF",
            width=0.48,
            hovertemplate="%{x}<br>%{y} investigations<extra></extra>",
        )
    )
    fig.update_layout(
        height=280,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#94A3B8", size=12),
        margin=dict(l=10, r=10, t=20, b=10),
        showlegend=False,
        xaxis=dict(showgrid=False),
        yaxis=dict(
            gridcolor="#243247",
            rangemode="tozero",
            dtick=1,
            zeroline=False,
        ),
    )

    latest = sorted(
        records,
        key=lambda x: str(x.get("created_at", "")),
        reverse=True,
    )[:5]

    rows = [
        {
            "Incident": f"INC-{item.get('id')}",
            "Production logs": " ".join(str(item.get("logs", "")).split())[:110],
            "Created": date_label(item.get("created_at")),
            "Status": "Saved",
        }
        for item in latest
    ]

    view_model = {
        "key": cache_key,
        "total": len(records),
        "weekly": weekly,
        "today_count": counts[today],
        "figure": fig,
        "recent_df": pd.DataFrame(rows) if rows else None,
    }
    st.session_state.dashboard_cache = view_model
    return view_model


def _populate_dashboard_slots(kpi_slot, chart_slot, recent_slot, error_slot, records, loaded, err):
    if err:
        if isinstance(err, str):
            error_slot.error(err)
        else:
            show_error(err, target=error_slot)

    records = records or []
    vm = _build_dashboard_view_model(records) if loaded else None

    metrics = [
        (
            "Total investigations",
            vm["total"] if loaded else "—",
            "All saved reports",
            "▤",
            "blue",
        ),
        (
            "Last 7 days",
            vm["weekly"] if loaded else "—",
            "Weekly activity",
            "↗",
            "purple",
        ),
        (
            "Today",
            vm["today_count"] if loaded else "—",
            "Investigations today",
            "◷",
            "green",
        ),
        (
            "Workflow stages",
            "04",
            "Configured analysis pipeline",
            "◇",
            "orange",
        ),
    ]

    with kpi_slot.container():
        for col, item in zip(st.columns(4), metrics):
            with col:
                metric(*item)

    if loaded:
        with chart_slot.container():
            st.plotly_chart(
                vm["figure"],
                width="stretch",
                key="overview_activity_chart",
                config={"displayModeBar": False},
            )
    else:
        chart_slot.info("Activity data is unavailable.")

    if loaded and vm["recent_df"] is not None:
        with recent_slot.container():
            st.dataframe(
                vm["recent_df"],
                hide_index=True,
                width="stretch",
            )
    elif loaded:
        recent_slot.info("Start your first investigation.")
    else:
        recent_slot.info("Investigation history is unavailable.")


def dashboard(profile_slot):
    left, right = st.columns([3, 1])

    with left:
        header(
            "WORKSPACE / OVERVIEW",
            "Incident intelligence",
            "Your production investigation workspace.",
        )

    with right:
        st.button(
            "New investigation",
            icon=":material/add:",
            type="primary",
            key="overview_new_inv",
            width="stretch",
            on_click=navigate,
            args=("Log Analyzer",),
        )
        refresh = st.button(
            "Refresh data",
            icon=":material/refresh:",
            key="overview_refresh",
            width="stretch",
        )

    error_slot = st.empty()

    st.html(
        """
    <div class="hero">
        <div class="hero-content">
            <div class="eyebrow">SENTINEL INTELLIGENCE</div>
            <div class="hero-title">
                Understand incidents.<br>
                Resolve with confidence.
            </div>
            <div class="page-description">
                Context-aware investigation and actionable
                production insights in one workspace.
            </div>
        </div>
        <div class="hero-orbit">
            <div class="hero-logo">S</div>
        </div>
    </div>
    """
    )

    kpi_slot = st.empty()

    chart_col, summary_col = st.columns([2.2, 1])

    with chart_col:
        with st.container(border=True):
            st.markdown("#### Investigation activity")
            st.caption("Last seven days · UTC")
            chart_slot = st.empty()

    with summary_col:
        with st.container(border=True):
            st.markdown("#### Workspace capabilities")
            st.caption("Intelligent incident management")

            st.html(
                """
            <div class="capability">
                <div class="metric-icon blue">▤</div>
                <div>
                    <b>Log intelligence</b>
                    <small>Understand production failures</small>
                </div>
            </div>

            <div class="capability">
                <div class="metric-icon purple">◇</div>
                <div>
                    <b>Root cause analysis</b>
                    <small>Identify potential causes</small>
                </div>
            </div>

            <div class="capability">
                <div class="metric-icon green">✓</div>
                <div>
                    <b>Resolution guidance</b>
                    <small>Actionable recommendations</small>
                </div>
            </div>

            <div class="capability">
                <div class="metric-icon orange">↓</div>
                <div>
                    <b>Incident reports</b>
                    <small>Professional PDF exports</small>
                </div>
            </div>
            """
            )

    with st.container(border=True):
        left, right = st.columns([3, 1])

        with left:
            st.markdown("#### Recent investigations")
            st.caption("Latest activity in your workspace")

        with right:
            st.button(
                "View all",
                icon=":material/arrow_forward:",
                key="overview_view_all",
                width="stretch",
                on_click=navigate,
                args=("Investigations",),
            )

        recent_slot = st.empty()

    need_user = st.session_state.user is None
    need_records = refresh or st.session_state.records is None
    fetch_error = None

    if need_user or need_records:
        if need_records:
            render_kpi_skeletons(kpi_slot)
            render_chart_skeleton(chart_slot)
            render_rows_skeleton(recent_slot, count=4)

        _, fetch_error = fetch_missing_session_data(
            need_user=need_user,
            need_records=need_records,
        )

        if st.session_state.user:
            profile_slot.html(render_profile_html(st.session_state.user))

    loaded = st.session_state.records is not None
    _populate_dashboard_slots(
        kpi_slot,
        chart_slot,
        recent_slot,
        error_slot,
        st.session_state.records,
        loaded,
        fetch_error,
    )


# ================= REPORT VIEW =================


def display_report(report, prefix):
    incident_id = report.get("incident_id", report.get("id", "N/A"))
    sources = get_sources(report.get("rag_sources"))

    st.html(
        f"""
    <div class="report-header">
        <div class="eyebrow">INVESTIGATION REPORT</div>
        <div class="report-title">
            Incident #{escape(str(incident_id))}
        </div>
        <div class="report-status">
            ✓ Investigation completed
        </div>
    </div>
    """
    )

    left, right = st.columns([2, 1])

    with left:
        st.caption("AI-generated findings · Human review recommended")

    with right:
        try:
            pdf = get_cached_pdf(report)
            st.download_button(
                "Download PDF report",
                data=pdf,
                file_name=f"SentinelAI_INC_{incident_id}.pdf",
                mime="application/pdf",
                icon=":material/download:",
                type="primary",
                key=f"{prefix}_pdf_{incident_id}",
                on_click="ignore",
                width="stretch",
            )
        except Exception as exc:
            st.error(f"PDF generation failed: {type(exc).__name__}")

    tabs = st.tabs([
        "Log analysis",
        "Root cause",
        "Recommendations",
        "References",
    ])

    fields = [
        ("Log analysis", "log_analysis"),
        ("Potential root causes", "root_cause"),
        ("Recommended actions", "solution"),
    ]

    for tab, (title, key) in zip(tabs[:3], fields):
        with tab:
            with st.container(border=True):
                st.markdown(f"#### {title}")
                st.markdown(clean_text(report.get(key)))

    with tabs[3]:
        with st.container(border=True):
            st.markdown("#### Supporting references")
            if sources:
                for source in sources:
                    st.markdown(f"- {str(source)}")
            else:
                st.caption("No supporting references returned.")

    with st.expander("Original production logs"):
        st.code(str(report.get("logs") or ""), language="text")


# ================= LOG ANALYZER =================


def analyzer(profile_slot):
    header(
        "WORKSPACE / ANALYZER",
        "New investigation",
        "Transform production logs into actionable insights.",
    )

    error_slot = st.empty()

    samples = {
        "Database failure": (
            "ERROR Database connection timeout.\n"
            "WARN Database connection pool exhausted.\n"
            "ERROR API /orders returned HTTP 500."
        ),
        "Payment gateway timeout": (
            "ERROR Payment gateway request timed out.\n"
            "WARN Payment service exceeded timeout limit.\n"
            "ERROR Payment transaction failed."
        ),
        "API gateway failure": (
            "ERROR API Gateway returned HTTP 504.\n"
            "WARNING Upstream service response timed out."
        ),
    }

    with st.container(border=True):
        st.markdown("#### Production log editor")
        st.caption("Provide logs or select a sample incident.")

        sample = st.selectbox(
            "Log source",
            ["Custom logs"] + list(samples.keys()),
            key="analyzer_log_source",
        )

        logs = st.text_area(
            "Production logs",
            value=samples.get(sample, ""),
            height=300,
            placeholder="Paste application, server or infrastructure logs...",
            key=f"logs_{sample}",
        )

        lines = [line for line in logs.splitlines() if line.strip()]
        errors = sum(bool(ERROR_PATTERN.search(line)) for line in lines)
        warnings = sum(bool(WARN_PATTERN.search(line)) for line in lines)

        st.html(
            f"""
        <div class="log-stats">
            <span>LINES <b>{len(lines)}</b></span>
            <span>ERRORS <b class="error-count">{errors}</b></span>
            <span>WARNINGS <b class="warning-count">{warnings}</b></span>
        </div>
        """
        )

        st.caption(
            "Remove passwords, API keys and sensitive "
            "customer information before submitting logs."
        )

        submit = st.button(
            "Run investigation",
            icon=":material/bolt:",
            type="primary",
            key="analyzer_submit",
            width="stretch",
        )

    status_slot = st.empty()
    report_slot = st.empty()

    if st.session_state.user is None:
        ensure_user_loaded(profile_slot, error_slot)

    if submit:
        if not logs.strip():
            status_slot.warning("Enter production logs to continue.")
        elif st.session_state.get("analyze_in_flight"):
            status_slot.info("An investigation is already running.")
        else:
            st.session_state.analyze_in_flight = True
            st.session_state.result = None
            report_slot.empty()
            status_slot.html(
                inline_loader_html(
                    "Running multi-agent investigation...",
                    "Analyzing logs, retrieving documentation, and generating recommendations.",
                )
            )

            try:
                response = api(
                    "POST",
                    "/analyze",
                    {"logs": logs.strip()},
                    error_slot=status_slot,
                )

                if response is not None:
                    if response.status_code == 200:
                        status_slot.empty()
                        report = response.json()
                        report.setdefault("logs", logs.strip())
                        incident_id = report.get("incident_id", report.get("id"))
                        if incident_id is not None:
                            cache_incident_detail(incident_id, report)
                        st.session_state.result = report
                        st.session_state.records = None
                        st.session_state.records_version = (
                            st.session_state.get("records_version", 0) + 1
                        )
                    else:
                        show_error(response, target=status_slot)
            finally:
                st.session_state.analyze_in_flight = False

    if st.session_state.result:
        with report_slot.container():
            st.divider()
            display_report(st.session_state.result, "new")


# ================= HISTORY =================


def history(profile_slot):
    header(
        "WORKSPACE / INVESTIGATIONS",
        "Investigation history",
        "Search, review and export saved incident reports.",
    )

    refresh = st.button(
        "Refresh history",
        icon=":material/refresh:",
        key="history_refresh",
    )

    error_slot = st.empty()
    controls_slot = st.container()

    with controls_slot:
        left, right = st.columns([3, 1])
        with left:
            search = (
                st.text_input(
                    "Search",
                    placeholder="Search incident ID or production logs...",
                    key="history_search",
                )
                .strip()
                .lower()
            )
        with right:
            order = st.selectbox(
                "Sort by",
                ["Newest first", "Oldest first"],
                key="history_sort",
            )

    list_slot = st.empty()
    detail_slot = st.empty()

    need_user = st.session_state.user is None
    need_records = refresh or st.session_state.records is None

    if need_user or need_records:
        if need_records:
            render_rows_skeleton(list_slot, count=4)

        _, err = fetch_missing_session_data(
            need_user=need_user,
            need_records=need_records,
        )

        if st.session_state.user:
            profile_slot.html(render_profile_html(st.session_state.user))

        if err:
            if isinstance(err, str):
                error_slot.error(err)
            else:
                show_error(err, target=error_slot)

        if refresh and err is None:
            st.session_state.incident_cache = {}
            if st.session_state.selected_incident_id is not None:
                st.session_state.detail = None

    records = st.session_state.records
    if records is None:
        list_slot.info("Investigation history is unavailable.")
        return

    sorted_records = sorted(
        records,
        key=lambda x: str(x.get("created_at", "")),
        reverse=(order == "Newest first"),
    )

    filtered = [
        item
        for item in sorted_records
        if search in str(item.get("id", ""))
        or search in str(item.get("logs", "")).lower()
    ]

    with list_slot.container():
        st.caption(f"{len(filtered)} of {len(records)} investigations")

        if not filtered:
            st.info("No matching investigations.")

        for item in filtered:
            incident_id = item.get("id")
            if incident_id is None:
                continue

            logs = " ".join(str(item.get("logs", "")).split())

            with st.container(border=True):
                left, right = st.columns([4, 1])

                with left:
                    st.html(
                        f"""
                    <div class="history-title">
                        INC-{escape(str(incident_id))}
                    </div>
                    <div class="history-description">
                        {escape(logs[:180])}
                    </div>
                    <div class="muted">
                        {escape(date_label(item.get("created_at")))}
                    </div>
                    """
                    )

                with right:
                    st.button(
                        "View report",
                        key=f"view_{incident_id}",
                        icon=":material/arrow_forward:",
                        width="stretch",
                        on_click=select_incident,
                        args=(incident_id,),
                    )

    selected_id = st.session_state.get("selected_incident_id")
    if selected_id is not None:
        cached_detail = st.session_state.incident_cache.get(selected_id)

        if cached_detail is None:
            render_report_skeleton(detail_slot)
            response = api(
                "GET",
                f"/incidents/{selected_id}",
                error_slot=detail_slot,
            )
            if response is not None:
                if response.status_code == 200:
                    cached_detail = response.json()
                    cache_incident_detail(selected_id, cached_detail)
                    st.session_state.detail = cached_detail
                else:
                    show_error(response, target=detail_slot)

        if cached_detail is not None:
            with detail_slot.container():
                st.divider()
                st.button(
                    "Close report",
                    icon=":material/close:",
                    key="history_close_report",
                    on_click=clear_selected_incident,
                )
                display_report(cached_detail, "history")


# ================= APPLICATION (FIXED TOP-LEVEL SLOTS) =================

# Slot 1: Dedicated page root using a keyed container per view so switching
# pages atomically unmounts the prior DOM subtree instead of leaving ghosts.
page_root = st.container()

# Slot 2: Footer slot kept in a fixed position.
footer_slot = st.empty()

# Slot 3: Cookie bridge ALWAYS pinned at the very bottom so mounting/unmounting
# cookie iframes never shifts element indices of the page content above it.
cookie_slot = st.container()

# Resolve initial page from query parameters before rendering.
requested_page = st.query_params.get("page", "overview")
resolved_page = PAGE_MAP.get(requested_page, "Overview")
if st.session_state.page != resolved_page:
    st.session_state.page = resolved_page

# Fast-path session restoration from HTTP cookie header (zero iframe wait).
if not st.session_state.session_initialized:
    header_token = st.context.cookies.get(COOKIE_NAME)
    if isinstance(header_token, str) and header_token:
        st.session_state.token = header_token
        st.session_state.user = None
        st.session_state.session_initialized = True
    elif st.session_state.token:
        st.session_state.session_initialized = True

with cookie_slot:
    if not st.session_state.session_initialized:
        cookies = cookie_bridge.load_all(key="sentinelai_cookie_manager")
        saved_token = cookies.get(COOKIE_NAME)
        if isinstance(saved_token, str) and saved_token:
            st.session_state.token = saved_token
            st.session_state.user = None
            st.session_state.session_initialized = True
        elif cookie_bridge.ready:
            st.session_state.session_initialized = True

    elif st.session_state.get("persist_login") and st.session_state.token:
        saved = cookie_bridge.write_cookie(
            COOKIE_NAME,
            st.session_state.token,
            key=f"sentinelai_save_session_{st.session_state.cookie_op_seq}",
            max_age=3600,
            expires_at=datetime.now(timezone.utc) + timedelta(minutes=60),
        )
        if saved:
            st.session_state.persist_login = False

    elif st.session_state.get("pending_logout"):
        cleared = cookie_bridge.clear_cookie(
            COOKIE_NAME,
            key=f"sentinelai_delete_session_{st.session_state.cookie_op_seq}",
        )
        if cleared:
            st.session_state.pending_logout = False

with page_root:
    if not st.session_state.session_initialized:
        with st.container(key="view_session_check"):
            st.html(
                '<div class="session-check">'
                '<div class="auth-logo">S</div>'
                '<div class="brand-name">SentinelAI<span>.</span></div>'
                + inline_loader_html("Restoring your workspace...")
                + "</div>"
            )
    elif not st.session_state.token:
        with st.container(key="view_auth"):
            auth_page()
    else:
        profile_slot = sidebar()
        active_page = st.session_state.page
        active_slug = PAGE_SLUGS.get(active_page, "overview")

        with st.container(key=f"view_{active_slug}"):
            if active_page == "Log Analyzer":
                analyzer(profile_slot)
            elif active_page == "Investigations":
                history(profile_slot)
            else:
                dashboard(profile_slot)

if st.session_state.session_initialized and st.session_state.token:
    footer_slot.html(
        """
    <div class="app-footer">
        SentinelAI · Incident Intelligence Platform
    </div>
    """
    )
else:
    footer_slot.empty()
