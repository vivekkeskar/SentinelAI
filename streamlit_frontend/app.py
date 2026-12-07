import json
import re
from pathlib import Path
from datetime import datetime, timedelta, timezone
from collections import Counter
from html import escape

import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
import extra_streamlit_components as stx

from pdf_report import generate_pdf

API_URL = "https://sentinelai-dfg0.onrender.com"

st.set_page_config(
    page_title="SentinelAI",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="expanded"
)

st.html(
    "<style>"
    + Path(__file__).with_name("style.css").read_text()
    + "</style>"
)

DEFAULTS = {
    "token": None,
    "user": None,
    "page": "Overview",
    "records": None,
    "result": None,
    "detail": None
}

for key, value in DEFAULTS.items():
    if key not in st.session_state:
        st.session_state[key] = value


# ================= SESSION PERSISTENCE =================

COOKIE_NAME = "sentinelai_session"

PAGE_MAP = {
    "overview": "Overview",
    "analyzer": "Log Analyzer",
    "investigations": "Investigations"
}

cookie_manager = stx.CookieManager(
    key="sentinelai_cookie_manager"
)

requested_page = st.query_params.get("page", "overview")

st.session_state.page = PAGE_MAP.get(
    requested_page, "Overview"
)

if not st.session_state.get("session_initialized"):
    saved_token = st.context.cookies.get(COOKIE_NAME)

    print(
        "AUTH DEBUG: Context cookie present:",
        bool(saved_token),
        flush=True
    )
    print(
        "AUTH DEBUG: Component cookie present:",
        bool(cookie_manager.get(COOKIE_NAME)),
        flush=True
    )

    if not saved_token:
        browser_cookies = cookie_manager.get_all(
            key="sentinelai_restore_cookies"
        )

        if isinstance(browser_cookies, dict):
            saved_token = browser_cookies.get(COOKIE_NAME)

    if saved_token and isinstance(saved_token, str):
        st.session_state.token = saved_token
        st.session_state.user = None
        st.session_state.session_initialized = True
        st.session_state.pop("restore_attempts", None)

    else:
        attempts = st.session_state.get("restore_attempts", 0)

        if attempts < 4:
            import time

            st.session_state.restore_attempts = attempts + 1
            st.caption("Restoring your workspace...")
            time.sleep(0.5)
            st.rerun()

        st.session_state.session_initialized = True
        st.session_state.pop("restore_attempts", None)

if st.session_state.get("persist_login"):
    cookie_manager.set(
        COOKIE_NAME,
        st.session_state.token,
        key="sentinelai_save_session",
        max_age=3600,
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=60),
        secure=True,
        same_site="lax"
    )

    st.session_state.persist_login = False


# ================= API CLIENT =================

def logout():
    cookie_manager.delete(
        COOKIE_NAME,
        key="sentinelai_delete_session"
    )

    st.session_state.clear()
    st.session_state.update(DEFAULTS)
    st.session_state.session_initialized = True
    st.query_params.clear()
    st.stop()


def navigate(page):
    st.session_state.page = page

    for slug, name in PAGE_MAP.items():
        if name == page:
            st.query_params["page"] = slug
            break


def api(method, endpoint, payload=None, auth=True):
    headers = {"Accept": "application/json"}

    if auth and st.session_state.token:
        headers["Authorization"] = (
            f"Bearer {st.session_state.token}"
        )

    try:
        response = requests.request(
            method,
            API_URL + endpoint,
            json=payload,
            headers=headers,
            timeout=(20, 300 if endpoint == "/analyze" else 60)
        )

        if auth and response.status_code == 401:
            logout()

        return response

    except requests.exceptions.Timeout:
        st.error(
            "The request timed out. Check investigation "
            "history before submitting again."
        )

    except requests.exceptions.RequestException:
        st.error(
            "Unable to connect to SentinelAI. "
            "Please try again."
        )

    return None


def show_error(response):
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
        502: "Service temporarily unavailable.",
        503: "Service temporarily unavailable.",
        504: "Investigation request timed out."
    }

    st.error(
        messages.get(
            response.status_code,
            f"Request failed ({response.status_code})."
        )
    )


def get_records(refresh=False):
    if refresh or st.session_state.records is None:
        response = api("GET", "/incidents")

        if response is None:
            return None

        if response.status_code != 200:
            show_error(response)
            return None

        st.session_state.records = (
            response.json().get("incidents", [])
        )

    return st.session_state.records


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
    return re.sub(
        r"<br\s*/?>",
        "\n",
        str(value or "Not available"),
        flags=re.IGNORECASE
    )


def date_label(value):
    try:
        dt = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )
        return dt.strftime("%d %b %Y, %H:%M")
    except (ValueError, TypeError):
        return str(value or "Not available")


# ================= UI COMPONENTS =================

def brand():
    st.html("""
    <div class="brand">
        <div class="brand-logo">S</div>
        <div>
            <div class="brand-name">SentinelAI<span>.</span></div>
            <div class="brand-caption">INCIDENT INTELLIGENCE</div>
        </div>
    </div>
    """)


def header(label, title, description):
    st.html(f"""
    <div class="page-header">
        <div class="eyebrow">{escape(label)}</div>
        <div class="page-title">{escape(title)}</div>
        <div class="page-description">
            {escape(description)}
        </div>
    </div>
    """)


def metric(label, value, description, symbol, color):
    st.html(f"""
    <div class="metric-card">
        <div class="metric-top">
            <span>{escape(label)}</span>
            <span class="metric-icon {color}">{symbol}</span>
        </div>
        <div class="metric-value">{escape(str(value))}</div>
        <div class="muted">{escape(description)}</div>
    </div>
    """)


# ================= AUTHENTICATION =================

def auth_page():
    st.html("""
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
    """)

    _, center, _ = st.columns([1, 1.2, 1])

    with center:
        st.html("""
        <div class="auth-brand">
            <div class="auth-logo">S</div>
            <div class="auth-title">SentinelAI.</div>
            <div class="muted">
                Intelligent incident investigation
            </div>
        </div>
        """)

        with st.container(border=True, key="auth_card"):
            login_tab, register_tab = st.tabs(
                ["Sign in", "Create account"]
            )

            with login_tab:
                st.markdown("### Welcome back")
                st.caption("Sign in to your investigation workspace.")

                def handle_login():
                    email = st.session_state.get("login_email", "").strip()
                    password = st.session_state.get("login_password", "")

                    st.session_state.login_error = None

                    if not email or not password:
                        st.session_state.login_error = "Enter your email and password."
                        return

                    try:
                        response = requests.post(
                            API_URL + "/auth/login",
                            json={
                                "email": email,
                                "password": password
                            },
                            timeout=(20, 60)
                        )

                        print("LOGIN HTTP STATUS:", response.status_code, flush=True)

                        if response.status_code == 200:
                            data = response.json()

                            if not data.get("access_token") or not data.get("user"):
                                st.session_state.login_error = "Invalid authentication response."
                                return

                            st.session_state.update({
                                "token": data["access_token"],
                                "user": data["user"],
                                "records": None,
                                "page": "Overview",
                                "result": None,
                                "detail": None,
                                "login_password": ""
                            })

                            st.session_state.persist_login = True
                            st.query_params["page"] = "overview"

                            print("LOGIN SESSION CREATED", flush=True)

                        elif response.status_code == 401:
                            st.session_state.login_error = "Invalid email or password."

                        elif response.status_code == 429:
                            st.session_state.login_error = "Too many attempts. Please wait."

                        else:
                            st.session_state.login_error = f"Login failed (HTTP {response.status_code})."

                    except requests.exceptions.Timeout:
                        st.session_state.login_error = "Login request timed out."

                    except requests.exceptions.RequestException as exc:
                        print("LOGIN CONNECTION ERROR:", type(exc).__name__, flush=True)
                        st.session_state.login_error = "Unable to connect to SentinelAI."

                    except (ValueError, KeyError, TypeError) as exc:
                        print("LOGIN RESPONSE ERROR:", type(exc).__name__, flush=True)
                        st.session_state.login_error = "Invalid server response."

                with st.form("sentinel_login", border=False):
                    st.text_input(
                        "Email address",
                        placeholder="you@company.com",
                        key="login_email"
                    )

                    st.text_input(
                        "Password",
                        type="password",
                        key="login_password"
                    )

                    st.form_submit_button(
                        "Sign in",
                        type="primary",
                        width="stretch",
                        on_click=handle_login
                    )

                if st.session_state.get("login_error"):
                    st.error(st.session_state.login_error)

            with register_tab:
                st.markdown("### Create your workspace")
                st.caption("Start investigating incidents with AI.")

                with st.form("register", border=False):
                    name = st.text_input("Full name")

                    email = st.text_input(
                        "Email address",
                        key="register_email"
                    )

                    password = st.text_input(
                        "Password",
                        type="password",
                        key="register_password"
                    )

                    confirm = st.text_input(
                        "Confirm password",
                        type="password"
                    )

                    submit = st.form_submit_button(
                        "Create account",
                        type="primary",
                        width="stretch"
                    )

                if submit:
                    if len(name.strip()) < 2 or not email.strip():
                        st.warning("Enter a valid name and email.")

                    elif len(password) < 8:
                        st.warning(
                            "Password must contain at least 8 characters."
                        )

                    elif password != confirm:
                        st.warning("Passwords do not match.")

                    else:
                        response = api(
                            "POST",
                            "/auth/register",
                            {
                                "name": name.strip(),
                                "email": email.strip(),
                                "password": password
                            },
                            auth=False
                        )

                        if response is not None:
                            if response.status_code == 201:
                                st.success(
                                    "Account created. You can now sign in."
                                )
                            else:
                                show_error(response)

        st.html("""
        <div class="auth-footer">
            Secure authentication · Private workspace
            <br><br>© SentinelAI
        </div>
        """)


# ================= SIDEBAR =================

def sidebar():
    with st.sidebar:
        brand()

        st.html('<div class="nav-label">WORKSPACE</div>')

        pages = [
            ("Overview", ":material/dashboard:"),
            ("Log Analyzer", ":material/terminal:"),
            ("Investigations", ":material/history:")
        ]

        for page, symbol in pages:
            st.button(
                page,
                icon=symbol,
                key=f"nav_{page}",
                type=(
                    "primary"
                    if st.session_state.page == page
                    else "secondary"
                ),
                width="stretch",
                on_click=navigate,
                args=(page,)
            )


        user = st.session_state.user or {}
        name = escape(str(user.get("name", "User")))
        email = escape(str(user.get("email", "")))

        st.html(f"""
        <div class="profile">
            <div class="avatar">{name[:1].upper()}</div>
            <div class="profile-info">
                <b>{name}</b>
                <small>{email}</small>
            </div>
        </div>
        """)

        if st.button(
            "Sign out",
            icon=":material/logout:",
            width="stretch"
        ):
            logout()

        st.html("""
        <div class="sidebar-footer">
            SENTINELAI / WORKSPACE
        </div>
        """)


# ================= DASHBOARD =================

def dashboard():
    left, right = st.columns([3, 1])

    with left:
        header(
            "WORKSPACE / OVERVIEW",
            "Incident intelligence",
            "Your production investigation workspace."
        )

    with right:
        st.button(
            "New investigation",
            icon=":material/add:",
            type="primary",
            width="stretch",
            on_click=navigate,
            args=("Log Analyzer",)
        )

        refresh = st.button(
            "Refresh data",
            icon=":material/refresh:",
            width="stretch"
        )

    records = get_records(refresh=refresh)
    loaded = records is not None
    records = records or []

    today = datetime.now(timezone.utc).date()

    dates = [
        today - timedelta(days=i)
        for i in range(6, -1, -1)
    ]

    counts = Counter()

    for item in records:
        try:
            dt = datetime.fromisoformat(
                str(item.get("created_at")).replace("Z", "+00:00")
            )

            if dt.tzinfo:
                dt = dt.astimezone(timezone.utc)

            counts[dt.date()] += 1

        except (ValueError, TypeError):
            pass

    weekly = sum(counts[d] for d in dates)

    st.html("""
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
    """)

    metrics = [
        (
            "Total investigations",
            len(records) if loaded else "—",
            "All saved reports",
            "▤",
            "blue"
        ),
        (
            "Last 7 days",
            weekly if loaded else "—",
            "Weekly activity",
            "↗",
            "purple"
        ),
        (
            "Today",
            counts[today] if loaded else "—",
            "Investigations today",
            "◷",
            "green"
        ),
        (
            "Workflow stages",
            "04",
            "Configured analysis pipeline",
            "◇",
            "orange"
        )
    ]

    for col, item in zip(st.columns(4), metrics):
        with col:
            metric(*item)

    chart_col, summary_col = st.columns([2.2, 1])

    with chart_col:
        with st.container(border=True):
            st.markdown("#### Investigation activity")
            st.caption("Last seven days · UTC")

            if loaded:
                fig = go.Figure(
                    go.Bar(
                        x=[d.strftime("%a %d") for d in dates],
                        y=[counts[d] for d in dates],
                        marker_color="#4F8CFF",
                        width=0.48,
                        hovertemplate=(
                            "%{x}<br>%{y} investigations"
                            "<extra></extra>"
                        )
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
                        zeroline=False
                    )
                )

                st.plotly_chart(
                    fig,
                    width="stretch",
                    config={"displayModeBar": False}
                )

            else:
                st.info("Activity data is unavailable.")

    with summary_col:
        with st.container(border=True):
            st.markdown("#### Workspace capabilities")
            st.caption("Intelligent incident management")

            st.html("""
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
            """)

    with st.container(border=True):
        left, right = st.columns([3, 1])

        with left:
            st.markdown("#### Recent investigations")
            st.caption("Latest activity in your workspace")

        with right:
            st.button(
                "View all",
                icon=":material/arrow_forward:",
                width="stretch",
                on_click=navigate,
                args=("Investigations",)
            )

        if records:
            latest = sorted(
                records,
                key=lambda x: str(x.get("created_at", "")),
                reverse=True
            )[:5]

            rows = [
                {
                    "Incident": f"INC-{item.get('id')}",
                    "Production logs": " ".join(
                        str(item.get("logs", "")).split()
                    )[:110],
                    "Created": date_label(item.get("created_at")),
                    "Status": "Saved"
                }
                for item in latest
            ]

            st.dataframe(
                pd.DataFrame(rows),
                hide_index=True,
                width="stretch"
            )

        elif loaded:
            st.info("Start your first investigation.")

        else:
            st.info("Investigation history is unavailable.")


# ================= REPORT VIEW =================

def display_report(report, prefix):
    incident_id = report.get(
        "incident_id",
        report.get("id", "N/A")
    )

    sources = get_sources(report.get("rag_sources"))

    st.html(f"""
    <div class="report-header">
        <div class="eyebrow">INVESTIGATION REPORT</div>
        <div class="report-title">
            Incident #{escape(str(incident_id))}
        </div>
        <div class="report-status">
            ✓ Investigation completed
        </div>
    </div>
    """)

    left, right = st.columns([2, 1])

    with left:
        st.caption(
            "AI-generated findings · Human review recommended"
        )

    with right:
        try:
            pdf = generate_pdf(report)

            st.download_button(
                "Download PDF report",
                data=pdf,
                file_name=f"SentinelAI_INC_{incident_id}.pdf",
                mime="application/pdf",
                icon=":material/download:",
                type="primary",
                key=f"{prefix}_pdf_{incident_id}",
                on_click="ignore",
                width="stretch"
            )

        except Exception as exc:
            st.error(
                f"PDF generation failed: {type(exc).__name__}"
            )

    tabs = st.tabs([
        "Log analysis",
        "Root cause",
        "Recommendations",
        "References"
    ])

    fields = [
        ("Log analysis", "log_analysis"),
        ("Potential root causes", "root_cause"),
        ("Recommended actions", "solution")
    ]

    for tab, field in zip(tabs[:3], fields):
        title, key = field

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
        st.code(
            str(report.get("logs") or ""),
            language="text"
        )


# ================= LOG ANALYZER =================

def analyzer():
    header(
        "WORKSPACE / ANALYZER",
        "New investigation",
        "Transform production logs into actionable insights."
    )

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
        )
    }

    with st.container(border=True):
        st.markdown("#### Production log editor")
        st.caption("Provide logs or select a sample incident.")

        sample = st.selectbox(
            "Log source",
            ["Custom logs"] + list(samples.keys())
        )

        logs = st.text_area(
            "Production logs",
            value=samples.get(sample, ""),
            height=300,
            placeholder=(
                "Paste application, server or infrastructure logs..."
            ),
            key=f"logs_{sample}"
        )

        lines = [
            line for line in logs.splitlines()
            if line.strip()
        ]

        errors = sum(
            bool(re.search(
                r"\b(ERROR|FATAL|CRITICAL)\b",
                line,
                re.IGNORECASE
            ))
            for line in lines
        )

        warnings = sum(
            bool(re.search(
                r"\b(WARN|WARNING)\b",
                line,
                re.IGNORECASE
            ))
            for line in lines
        )

        st.html(f"""
        <div class="log-stats">
            <span>LINES <b>{len(lines)}</b></span>
            <span>ERRORS <b class="error-count">{errors}</b></span>
            <span>WARNINGS <b class="warning-count">{warnings}</b></span>
        </div>
        """)

        st.caption(
            "Remove passwords, API keys and sensitive "
            "customer information before submitting logs."
        )

        submit = st.button(
            "Run investigation",
            icon=":material/bolt:",
            type="primary",
            width="stretch"
        )

    if submit:
        if not logs.strip():
            st.warning("Enter production logs to continue.")

        else:
            st.session_state.result = None

            # Silent processing: no spinner or status box.
            response = api(
                "POST",
                "/analyze",
                {"logs": logs.strip()}
            )

            if response is not None:
                if response.status_code == 200:
                    report = response.json()

                    report.setdefault("logs", logs.strip())

                    st.session_state.result = report
                    st.session_state.records = None

                else:
                    show_error(response)

    if st.session_state.result:
        st.divider()
        display_report(st.session_state.result, "new")


# ================= HISTORY =================

def history():
    header(
        "WORKSPACE / INVESTIGATIONS",
        "Investigation history",
        "Search, review and export saved incident reports."
    )

    refresh = st.button(
        "Refresh history",
        icon=":material/refresh:"
    )

    records = get_records(refresh=refresh)

    if records is None:
        return

    left, right = st.columns([3, 1])

    with left:
        search = st.text_input(
            "Search",
            placeholder="Search incident ID or production logs..."
        ).strip().lower()

    with right:
        order = st.selectbox(
            "Sort by",
            ["Newest first", "Oldest first"]
        )

    records = sorted(
        records,
        key=lambda x: str(x.get("created_at", "")),
        reverse=(order == "Newest first")
    )

    filtered = [
        item for item in records
        if search in str(item.get("id", ""))
        or search in str(item.get("logs", "")).lower()
    ]

    st.caption(
        f"{len(filtered)} of {len(records)} investigations"
    )

    if not filtered:
        st.info("No matching investigations.")

    for item in filtered:
        incident_id = item.get("id")

        if incident_id is None:
            continue

        logs = " ".join(
            str(item.get("logs", "")).split()
        )

        with st.container(border=True):
            left, right = st.columns([4, 1])

            with left:
                st.html(f"""
                <div class="history-title">
                    INC-{escape(str(incident_id))}
                </div>
                <div class="history-description">
                    {escape(logs[:180])}
                </div>
                <div class="muted">
                    {escape(date_label(item.get("created_at")))}
                </div>
                """)

            with right:
                if st.button(
                    "View report",
                    key=f"view_{incident_id}",
                    icon=":material/arrow_forward:",
                    width="stretch"
                ):
                    st.session_state.detail = None

                    response = api(
                        "GET",
                        f"/incidents/{incident_id}"
                    )

                    if response is not None:
                        if response.status_code == 200:
                            st.session_state.detail = response.json()
                        else:
                            show_error(response)

    if st.session_state.detail:
        st.divider()

        if st.button(
            "Close report",
            icon=":material/close:"
        ):
            st.session_state.detail = None
            st.rerun()

        display_report(
            st.session_state.detail,
            "history"
        )


# ================= APPLICATION =================

if not st.session_state.token:
    auth_page()

else:
    if not st.session_state.user:
        response = api("GET", "/auth/me")

        if response is None:
            st.stop()

        if response.status_code != 200:
            show_error(response)
            st.stop()

        st.session_state.user = response.json()

    sidebar()

    page = st.session_state.page

    if page == "Log Analyzer":
        analyzer()

    elif page == "Investigations":
        history()

    else:
        dashboard()

    st.html("""
    <div class="app-footer">
        SentinelAI · Incident Intelligence Platform
    </div>
    """)
