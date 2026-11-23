import os
import time
from urllib.parse import quote

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
from sklearn.linear_model import LinearRegression
from streamlit_autorefresh import st_autorefresh

import auth
import common

# ==========================================
# КОНФІГУРАЦІЯ ДАШБОРДУ
# ==========================================
CONFIG_FILE = os.environ.get("SYSMONITOR_DASH_CONFIG") or os.path.join(common.app_dir(), "dashboard_config.json")
DEFAULT_API_URL = "http://127.0.0.1:8000/api"
AUTH_ERROR = "Сервер відхилив токен. Введіть правильний admin_token."


def load_dashboard_config():
    cfg = {"api_url": DEFAULT_API_URL, "api_token": "", "verify_tls": True, "offline_threshold_sec": 30}
    loaded = common.load_json(CONFIG_FILE, None)
    if isinstance(loaded, dict):
        cfg.update(loaded)
    cfg["api_url"] = str(cfg["api_url"]).rstrip("/")
    return cfg


CFG = load_dashboard_config()
API_URL = CFG["api_url"]
try:
    OFFLINE_THRESHOLD_SEC = float(CFG.get("offline_threshold_sec", 30))
except (TypeError, ValueError):
    OFFLINE_THRESHOLD_SEC = 30.0

# =========================
# НАЛАШТУВАННЯ СТОРІНКИ
# =========================
st.set_page_config(page_title="SysMonitor Enterprise", page_icon="⚡", layout="wide", initial_sidebar_state="expanded")

st.markdown("""
<style>
    .stApp { background-color: #0e1117; }
    h1, h2, h3, p, label { color: #cdd6f4 !important; }
    div[data-testid="stMetricValue"] { color: #89b4fa; font-size: 24px; font-weight: bold; }
    [data-testid="stSidebar"] { background-color: #11111b; border-right: 1px solid #313244; }
    .stDataFrame { border: 1px solid #313244; border-radius: 10px; }
    button[kind="primary"] { background-color: #f38ba8 !important; border: none !important; }
    div[data-testid="stMetric"] { padding-bottom: 0px; }
    button[data-baseweb="tab"] { background-color: transparent !important; color: #a6adc8 !important; }
    button[aria-selected="true"] { color: #cdd6f4 !important; border-bottom-color: #89b4fa !important; }
</style>
""", unsafe_allow_html=True)

# =========================
# АВТЕНТИФІКАЦІЯ
# =========================
try:
    SESSION_MAX_HOURS = float(CFG.get("session_max_hours", 12))
except (TypeError, ValueError):
    SESSION_MAX_HOURS = 12.0


def log_event(action, detail="", actor=""):
    """Записує подію (вхід, зміна користувачів) у журнал сервера. Помилки ігноруються."""
    if not CFG.get("api_token"):
        return
    try:
        requests.post(f"{API_URL}/audit", json={"action": action, "detail": str(detail)[:200]},
                      headers={"Authorization": f"Bearer {CFG['api_token']}", "X-Actor": actor},
                      timeout=2, verify=CFG.get("verify_tls", True))
    except requests.RequestException:
        pass


def render_login():
    st.title("⚡ SysMonitor — вхід")
    if not auth.load_users():
        st.error("Немає жодного користувача. Створіть адміністратора командою: python manage_users.py add admin --role admin")
        return
    _, middle, _ = st.columns([1, 1, 1])
    with middle:
        with st.form("login_form"):
            username = st.text_input("Логін")
            password = st.text_input("Пароль", type="password")
            submitted = st.form_submit_button("Увійти", use_container_width=True)
        if not CFG.get("ssl_certfile"):
            st.caption("⚠️ З'єднання не зашифроване (HTTP). Для захисту паролів увімкніть HTTPS.")
    if submitted:
        role, err = auth.authenticate(username, password)
        if role:
            st.session_state.auth = {"user": username.strip(), "login_ts": time.time()}
            log_event("login", f"role={role}", username.strip())
            st.rerun()
        else:
            log_event("login_failed", f"user={username.strip()[:32]!r}")
            with middle:
                st.error(err)


def require_login():
    """Повертає (логін, роль) або показує форму входу й зупиняє виконання сторінки."""
    info = st.session_state.get("auth")
    if info:
        record = auth.load_users().get(info["user"])
        if record and time.time() - info["login_ts"] <= SESSION_MAX_HOURS * 3600:
            return info["user"], record.get("role", "viewer")
        st.session_state.pop("auth", None)
        st.session_state.nav_state = "overview"
        st.warning("Сесію завершено. Увійдіть знову.")
    render_login()
    st.stop()


CURRENT_USER, ROLE = require_login()

if ROLE == "admin":
    if "127.0.0.1" in API_URL or "localhost" in API_URL:
        st.sidebar.caption(f"🔧 API: Локальне ({API_URL})")
    else:
        st.sidebar.caption(f"🌐 API: Віддалене ({API_URL})")

# =========================
# API ФУНКЦІЇ
# =========================
SESSION = requests.Session()
if CFG.get("api_token"):
    SESSION.headers["Authorization"] = f"Bearer {CFG['api_token']}"


def api(method, path, params=None, json_body=None, timeout=4):
    """Повертає (дані, помилка). Рівно одне з двох значень не None."""
    if method != "GET" and ROLE != "admin":
        return None, "Недостатньо прав: потрібна роль admin"
    try:
        r = SESSION.request(method, f"{API_URL}{path}", params=params, json=json_body,
                            timeout=timeout, verify=CFG.get("verify_tls", True),
                            headers={"X-Actor": CURRENT_USER})
    except requests.RequestException as e:
        return None, f"API недоступне ({e.__class__.__name__})"
    if r.status_code in (401, 403):
        return None, AUTH_ERROR
    if r.status_code == 404:
        return None, "Не знайдено (можливо, хост ще не надсилав метрик)"
    if not r.ok:
        return None, f"Помилка API: HTTP {r.status_code}"
    try:
        return r.json(), None
    except ValueError:
        return None, "API повернуло некоректну відповідь"


def fetch_data(hostname=None, limit=30, since_minutes=None):
    params = {"limit": limit}
    if hostname:
        params["hostname"] = hostname
    if since_minutes and hostname:
        params["since_minutes"] = since_minutes
    data, err = api("GET", "/metrics", params=params)
    return (data if isinstance(data, list) else []), err


def fetch_settings():
    data, _ = api("GET", "/settings", timeout=3)
    return data if isinstance(data, dict) else {}


def fetch_audit(limit=50):
    if ROLE != "admin":
        return []
    data, _ = api("GET", "/audit", params={"limit": limit}, timeout=3)
    return data if isinstance(data, list) else []


def render_connection_form(error=None):
    if ROLE != "admin":
        st.title("🔐 Підключення до сервера")
        st.error("Підключення до сервера не налаштоване або токен недійсний. Зверніться до адміністратора.")
        return
    st.title("🔐 Підключення до сервера")
    if error:
        st.error(error)
    st.caption(f"Токен (admin_token) лежить у файлі server_config.json на сервері. Конфіг дашборду: {CONFIG_FILE}")
    with st.form("connection_form"):
        url = st.text_input("Адреса сервера", value=API_URL)
        token = st.text_input("Admin token", type="password")
        submitted = st.form_submit_button("Зберегти й підключитись")
    if submitted:
        try:
            new_url = common.normalize_url(url, "/api")
        except ValueError:
            st.error("Некоректна адреса сервера")
            return
        if not token.strip() and not CFG.get("api_token"):
            st.error("Введіть токен")
            return
        cfg = common.load_json(CONFIG_FILE, {}) or {}
        cfg["api_url"] = new_url
        if token.strip():
            cfg["api_token"] = token.strip()
        cfg.setdefault("verify_tls", True)
        cfg.setdefault("offline_threshold_sec", 30)
        try:
            common.save_json(CONFIG_FILE, cfg, private=True)
        except OSError as e:
            st.error(f"Не вдалося зберегти конфіг: {e}")
            return
        st.session_state.nav_state = "overview"
        st.rerun()


# =========================
# ДОПОМІЖНІ ФУНКЦІЇ
# =========================
def get_status_color(value):
    if value >= 85:
        return "#f38ba8"
    elif value >= 60:
        return "#f9e2af"
    return "#a6e3a1"


def is_offline(row):
    """Офлайн, якщо останній запис старший за поріг. Вік рахує сервер (age_seconds) — часові пояси не заважають."""
    try:
        age = row.get("age_seconds")
        return age is None or pd.isna(age) or float(age) > OFFLINE_THRESHOLD_SEC
    except (AttributeError, TypeError, ValueError):
        return True


def gap_threshold(ts):
    """Пауза між точками, більша за яку вважається розривом у даних (агент був вимкнений)."""
    step = ts.diff().dt.total_seconds().median()
    if pd.isna(step) or step <= 0:
        return 60.0
    return max(4 * step, 60.0)


def last_continuous_segment(s):
    """Частина ряду після останнього розриву в даних (для прогнозу)."""
    if len(s) < 3:
        return s
    dt = s["ts"].diff().dt.total_seconds()
    gaps = dt[dt > gap_threshold(s["ts"])]
    return s.loc[gaps.index[-1]:] if len(gaps) else s


def with_gaps(df):
    """Додає порожні рядки в місцях розривів, щоб графік не тягнув лінію через години без даних."""
    if len(df) < 3:
        return df
    d = df.sort_values("ts").reset_index(drop=True)
    dt = d["ts"].diff().dt.total_seconds()
    idx = dt[dt > gap_threshold(d["ts"])].index
    if len(idx) == 0:
        return d
    step = float(dt.median())
    fillers = pd.DataFrame({"ts": [d.loc[i - 1, "ts"] + pd.Timedelta(seconds=step) for i in idx]})
    return pd.concat([d, fillers], ignore_index=True).sort_values("ts").reset_index(drop=True)


def forecast(df, column, steps=10, window=60):
    """Лінійний тренд за останніми `window` вимірюваннями, екстраполяція на `steps` кроків уперед."""
    s = last_continuous_segment(df[["ts", column]].dropna()).tail(window)
    if len(s) < 8:
        return None
    t = (s["ts"] - s["ts"].iloc[0]).dt.total_seconds().to_numpy()
    if t[-1] <= 0:
        return None
    y = s[column].to_numpy(dtype=float)
    model = LinearRegression().fit(t.reshape(-1, 1), y)
    step = float(np.median(np.diff(t)))
    if step <= 0:
        step = 5.0
    future_t = t[-1] + step * np.arange(1, steps + 1)
    pred = np.clip(model.predict(future_t.reshape(-1, 1)), 0, 100)
    future_ts = s["ts"].iloc[-1] + pd.to_timedelta(future_t - t[-1], unit="s")
    return {"ts": list(future_ts), "pred": pred, "slope": float(model.coef_[0]),
            "now": float(model.predict([[t[-1]]])[0])}


def eta_message(f, threshold=90.0):
    """Скільки часу лишилось до порогу за поточним трендом (тільки якщо це в межах 6 годин)."""
    if not f or f["slope"] <= 1e-4 or f["now"] >= threshold:
        return None
    seconds = (threshold - f["now"]) / f["slope"]
    if seconds > 6 * 3600:
        return None
    minutes = max(1, int(round(seconds / 60)))
    return f"⚠️ За поточною тенденцією значення досягне {int(threshold)}% приблизно через {minutes} хв."


def draw_forecast_chart(df, column_name, title, color_line, y_axis_title):
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=with_gaps(df)["ts"], y=with_gaps(df)[column_name], name=title, line=dict(color=color_line, width=3)))
    f = forecast(df, column_name)
    if f:
        last_val = df[column_name].dropna().iloc[-1]
        last_ts = df.loc[df[column_name].notna(), "ts"].iloc[-1]
        fig.add_trace(go.Scatter(x=[last_ts] + f["ts"], y=[last_val] + list(f["pred"]),
                                 name="Прогноз (лінійний тренд)", line=dict(color="#f38ba8", dash="dash")))
    fig.update_layout(height=350, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                      margin=dict(l=0, r=0, t=30, b=40), xaxis_title="Час", yaxis_title=y_axis_title,
                      legend=dict(orientation="h", y=1.12, x=0), uirevision="keep")
    return fig, f


def html_progress_bar(label, value):
    color = get_status_color(value)
    return f"""
    <div style="margin-bottom: 8px;">
        <div style="display: flex; justify-content: space-between; font-size: 13px; color: #a6adc8; margin-bottom: 2px;">
            <span>{label}</span><span style="color: {color}; font-weight: bold;">{value}%</span>
        </div>
        <div style="background-color: #313244; border-radius: 4px; width: 100%; height: 8px;">
            <div style="background-color: {color}; width: {value}%; height: 100%; border-radius: 4px;"></div>
        </div>
    </div>
    """


def draw_detail_gauge(value, title):
    color = get_status_color(value)
    fig = go.Figure(go.Indicator(
        mode="gauge+number", value=value, title={'text': title, 'font': {'size': 20, 'color': '#cdd6f4'}},
        number={'font': {'size': 28, 'color': color}, 'suffix': "%"},
        gauge={'axis': {'range': [0, 100], 'tickwidth': 1, 'tickcolor': "#45475a"},
               'bar': {'color': color, 'thickness': 0.8}, 'bgcolor': "#313244", 'borderwidth': 0,
               'steps': [{'range': [0, 60], 'color': '#313244'}, {'range': [60, 85], 'color': '#45475a'}]}
    ))
    fig.update_layout(height=250, margin=dict(l=10, r=10, t=50, b=10), paper_bgcolor="rgba(0,0,0,0)")
    return fig


# =========================
# ЗАВАНТАЖЕННЯ ДАНИХ
# =========================
auto_refresh = False
selected_view = "overview"

if "nav_state" not in st.session_state:
    st.session_state.nav_state = "overview"

if not CFG.get("api_token"):
    render_connection_form("Токен не задано. Введіть admin_token із server_config.json на сервері.")
    st.stop()

data, api_error = fetch_data(limit=30)
if api_error == AUTH_ERROR:
    render_connection_form(AUTH_ERROR)
    st.stop()
settings = fetch_settings()

if not data:
    st.title("⚡ SysMonitor Enterprise")
    if api_error:
        st.error(f"🔴 {api_error}")
    else:
        st.warning("🟡 Сервер працює, але від Агентів ще немає даних.")
    st_autorefresh(interval=5000, key="empty_refresh")
else:
    df_all = pd.DataFrame(data)
    all_known_hosts = df_all['hostname'].unique()

    visible_hosts = [h for h in all_known_hosts if not settings.get(h, {}).get("is_hidden", 0)]
    host_map = {h: df_all[df_all['hostname'] == h] for h in visible_hosts}

    def get_display_name(h): return settings.get(h, {}).get("alias") or h
    def get_os_icon(os_type): return {"Windows": "⊞", "Linux": "🐧", "Docker": "🐳", "MacOS": "🍏"}.get(os_type, "🖥️")

    host_stats = []
    for host, host_df in host_map.items():
        latest = host_df.iloc[-1]
        host_stats.append({'host': host, 'cpu': latest['cpu_percent'], 'offline': is_offline(latest)})
    host_stats.sort(key=lambda x: (x['offline'], -x['cpu']))
    dynamic_hosts = [x['host'] for x in host_stats]

    # =========================
    # SIDEBAR
    # =========================
    def do_logout():
        log_event("logout", "", CURRENT_USER)
        st.session_state.clear()

    st.sidebar.title("🖥️ Навігація")
    st.sidebar.caption(f"👤 {CURRENT_USER} · роль: {ROLE}")
    st.sidebar.button("🚪 Вийти", use_container_width=True, on_click=do_logout)
    st.sidebar.markdown("---")

    if "server_selector" not in st.session_state:
        st.session_state.server_selector = "-- Оберіть сервер --"

    def set_overview():
        st.session_state.nav_state = "overview"
        st.session_state.server_selector = "-- Оберіть сервер --"

    def set_settings():
        st.session_state.nav_state = "settings"
        st.session_state.server_selector = "-- Оберіть сервер --"

    def set_connection():
        st.session_state.nav_state = "connection"
        st.session_state.server_selector = "-- Оберіть сервер --"

    def set_users():
        st.session_state.nav_state = "users"
        st.session_state.server_selector = "-- Оберіть сервер --"

    st.sidebar.button("🌐 Загальний огляд", use_container_width=True, on_click=set_overview)
    st.sidebar.markdown("---")

    server_list = ["-- Оберіть сервер --"]
    display_to_host = {}
    for h in sorted(host_map.keys()):
        disp = f"{get_os_icon(settings.get(h, {}).get('os_type', 'Unknown'))} {get_display_name(h)}"
        server_list.append(disp)
        display_to_host[disp] = h

    def server_changed():
        if st.session_state.server_selector != "-- Оберіть сервер --":
            st.session_state.nav_state = "details"

    st.sidebar.selectbox("🔍 Пошук сервера:", server_list, key="server_selector", on_change=server_changed)

    selected_view = st.session_state.nav_state
    selected_host = display_to_host.get(st.session_state.server_selector)
    if selected_view == "details" and not selected_host:
        selected_view = "overview"
    if selected_view in ("settings", "connection", "users") and ROLE != "admin":
        selected_view = "overview"

    st.sidebar.markdown("---")
    auto_refresh = st.sidebar.checkbox("🔄 Автооновлення (3 сек)", value=True)
    if ROLE == "admin":
        st.sidebar.markdown("<br>" * 4, unsafe_allow_html=True)
        st.sidebar.button("👥 Користувачі", use_container_width=True, on_click=set_users)
        st.sidebar.button("🔑 Підключення (токен)", use_container_width=True, on_click=set_connection)
        st.sidebar.button("⚙️ Управління серверами", use_container_width=True, on_click=set_settings)

    main_placeholder = st.empty()
    with main_placeholder.container():

        # --- СТОРІНКА 1: ЗАГАЛЬНИЙ ОГЛЯД ---
        if selected_view == "overview":
            st.title("🌐 Загальний огляд інфраструктури")
            cols = st.columns(4)
            for i, host in enumerate(dynamic_hosts):
                host_df = host_map[host]
                latest = host_df.iloc[-1].to_dict()
                offline = is_offline(latest)
                status_icon = "🔴 OFFLINE" if offline else "🟢 ONLINE"

                alias = get_display_name(host)
                os_type = settings.get(host, {}).get("os_type", "Unknown")

                with cols[i % 4]:
                    with st.container(border=True):
                        st.markdown(f"**{get_os_icon(os_type)} {alias}** <span style='float:right; font-size:12px;'>{status_icon}</span>", unsafe_allow_html=True)
                        if offline:
                            st.caption(f"Last seen: {latest.get('timestamp', 'Unknown')}")
                            st.markdown("<div style='height: 120px; display:flex; align-items:center; justify-content:center; color:#585b70;'>Немає зв'язку</div>", unsafe_allow_html=True)
                        else:
                            st.markdown(html_progress_bar("CPU", latest['cpu_percent']) + html_progress_bar("RAM", latest['ram_percent']) + html_progress_bar("Disk", latest['disk_percent']), unsafe_allow_html=True)
                            st.markdown("<div style='font-size: 11px; color: #a6adc8; margin-top: 10px;'>CPU Trend (Останні 20 циклів)</div>", unsafe_allow_html=True)
                            st.line_chart(host_df['cpu_percent'].values[-20:], height=80, use_container_width=True)

        # --- СТОРІНКА 2: МЕНЕДЖЕР ---
        elif selected_view == "settings":
            st.title("⚙️ Управління серверами")
            st.caption("Налаштуйте відображення або повністю видаліть мертві сервери з бази даних.")
            for h in all_known_hosts:
                s = settings.get(h, {})
                alias, os_type, is_hidden = s.get("alias") or h, s.get("os_type", "Unknown"), bool(s.get("is_hidden", 0))
                last_row = df_all[df_all['hostname'] == h].iloc[-1]
                status_badge = "👻 Приховано" if is_hidden else ("🔴 Offline" if is_offline(last_row) else "🟢 Online")

                with st.expander(f"🖥️ {h}  (Alias: {alias}) - {status_badge}"):
                    c1, c2 = st.columns([3, 1])
                    with c1:
                        new_alias = st.text_input("Зрозуміла назва (Alias)", value=alias, key=f"alias_{h}")
                        os_options = ["Unknown", "Windows", "Linux", "Docker", "MacOS"]
                        new_os = st.selectbox("Тип ОС", os_options, index=os_options.index(os_type) if os_type in os_options else 0, key=f"os_{h}")
                        new_hidden = st.checkbox("Приховати з дашборду", value=is_hidden, key=f"hid_{h}")
                        if st.button("💾 Зберегти налаштування", key=f"save_{h}"):
                            _, err = api("POST", "/settings", json_body={
                                "hostname": h, "alias": new_alias, "os_type": new_os,
                                "is_hidden": 1 if new_hidden else 0})
                            if err:
                                st.error(err)
                            else:
                                st.success("Збережено!"); time.sleep(0.5); st.rerun()
                    with c2:
                        st.markdown("<br><br>", unsafe_allow_html=True)
                        confirm_key = f"confirm_del_{h}"
                        if st.session_state.get(confirm_key):
                            st.warning("Видалити всю історію й налаштування цього сервера?")
                            if st.button("Так, видалити", type="primary", key=f"yes_{h}"):
                                _, err = api("DELETE", f"/server/{quote(h, safe='')}")
                                st.session_state[confirm_key] = False
                                if err:
                                    st.error(err)
                                else:
                                    st.toast("Видалено!"); time.sleep(1); st.rerun()
                            if st.button("Скасувати", key=f"no_{h}"):
                                st.session_state[confirm_key] = False
                                st.rerun()
                        else:
                            if st.button("🗑️ ВИДАЛИТИ ДАНІ", type="primary", key=f"del_{h}"):
                                st.session_state[confirm_key] = True
                                st.rerun()

            with st.expander("📜 Журнал дій (kill / reboot / shutdown / видалення)"):
                audit_rows = fetch_audit(50)
                if audit_rows:
                    a_df = pd.DataFrame(audit_rows).rename(columns={
                        "timestamp": "Час", "action": "Дія", "hostname": "Хост", "detail": "Деталі", "client": "Клієнт"})
                    st.dataframe(a_df[["Час", "Дія", "Хост", "Деталі", "Клієнт"]], use_container_width=True, hide_index=True)
                else:
                    st.caption("Записів поки немає.")

        # --- СТОРІНКА: КОРИСТУВАЧІ ---
        elif selected_view == "users":
            st.title("👥 Користувачі дашборду")
            st.caption(f"admin — повний доступ; viewer — лише перегляд. Мінімальна довжина пароля — {auth.MIN_PASSWORD_LEN} символів.")
            users = auth.load_users()
            roles = list(auth.ROLES)
            for uname in sorted(users):
                role_now = users[uname].get("role", "viewer")
                with st.expander(f"👤 {uname} — {role_now}" + ("  (це ви)" if uname == CURRENT_USER else "")):
                    new_role = st.selectbox("Роль", roles, index=roles.index(role_now) if role_now in roles else 1, key=f"urole_{uname}")
                    if st.button("💾 Зберегти роль", key=f"usaverole_{uname}"):
                        try:
                            auth.set_role(uname, new_role)
                            log_event("user_update", f"{uname}: role={new_role}", CURRENT_USER)
                            st.success("Роль змінено"); time.sleep(0.5); st.rerun()
                        except ValueError as e:
                            st.error(str(e))
                    new_pw = st.text_input("Новий пароль", type="password", key=f"upw_{uname}")
                    if st.button("🔑 Змінити пароль", key=f"usavepw_{uname}"):
                        try:
                            auth.set_password(uname, new_pw)
                            log_event("user_update", f"{uname}: пароль змінено", CURRENT_USER)
                            st.success("Пароль змінено")
                        except ValueError as e:
                            st.error(str(e))
                    if uname != CURRENT_USER:
                        confirm_key = f"confirm_deluser_{uname}"
                        if st.session_state.get(confirm_key):
                            st.warning(f"Видалити користувача {uname}?")
                            if st.button("Так, видалити", type="primary", key=f"uyes_{uname}"):
                                st.session_state[confirm_key] = False
                                try:
                                    auth.delete_user(uname)
                                    log_event("user_delete", uname, CURRENT_USER)
                                    st.rerun()
                                except ValueError as e:
                                    st.error(str(e))
                            if st.button("Скасувати", key=f"uno_{uname}"):
                                st.session_state[confirm_key] = False
                                st.rerun()
                        else:
                            if st.button("🗑️ Видалити користувача", type="primary", key=f"udel_{uname}"):
                                st.session_state[confirm_key] = True
                                st.rerun()

            st.markdown("---")
            st.subheader("➕ Додати користувача")
            with st.form("add_user_form", clear_on_submit=True):
                nu = st.text_input("Логін")
                npw = st.text_input("Пароль", type="password")
                nrole = st.selectbox("Роль", roles, index=1)
                add_submitted = st.form_submit_button("Створити")
            if add_submitted:
                try:
                    auth.add_user(nu, npw, nrole)
                    log_event("user_add", f"{nu.strip()}: role={nrole}", CURRENT_USER)
                    st.success(f"Користувача {nu.strip()} створено")
                except ValueError as e:
                    st.error(str(e))

        # --- СТОРІНКА: ПІДКЛЮЧЕННЯ ---
        elif selected_view == "connection":
            render_connection_form()

        # --- СТОРІНКА 3: ДЕТАЛЬНИЙ ОГЛЯД СЕРВЕРА ---
        else:
            latest = host_map[selected_host].iloc[-1].to_dict()
            offline = is_offline(latest)
            alias = get_display_name(selected_host)
            os_type = settings.get(selected_host, {}).get("os_type", "Unknown")

            st.title(f"{get_os_icon(os_type)} Детально: {alias}")
            st.caption(f"**Hostname:** `{selected_host}` | Status: **{'🔴 OFFLINE' if offline else '🟢 ONLINE'}** | Останнє оновлення: {latest.get('timestamp', 'N/A')}")

            period_options = {"15 хв": 15, "1 год": 60, "6 год": 360, "24 год": 1440, "7 днів": 10080}
            period_label = st.radio("Період графіків", list(period_options), index=1, horizontal=True, key="history_period")
            detail_data, detail_err = fetch_data(selected_host, limit=400, since_minutes=period_options[period_label])
            if detail_data:
                df = pd.DataFrame(detail_data)
            else:
                df = host_map[selected_host].copy()
                if detail_err:
                    st.warning(f"Не вдалося завантажити історію за період: {detail_err}")
                else:
                    st.info("За обраний період даних немає — показано останні записи.")
            df["ts"] = pd.to_datetime(df["timestamp"], errors="coerce")
            dg = with_gaps(df)

            # 1. СЕКЦІЯ РЕСУРСІВ
            st.subheader("⚙️ Ресурси")
            g1, g2, g3 = st.columns(3)
            with g1: st.plotly_chart(draw_detail_gauge(latest['cpu_percent'], "CPU"), use_container_width=True, config={'displayModeBar': False})
            with g2: st.plotly_chart(draw_detail_gauge(latest['ram_percent'], "RAM"), use_container_width=True, config={'displayModeBar': False})
            with g3: st.plotly_chart(draw_detail_gauge(latest['disk_percent'], "DISK Space"), use_container_width=True, config={'displayModeBar': False})
            st.markdown("---")

            # 2. ТЕМПЕРАТУРА
            st.subheader("🌡️ Температурні показники (°C)")
            t1, t2 = st.columns(2)
            with t1: st.metric("Поточна темп. Процесора (CPU)", "N/A" if pd.isna(latest.get("cpu_temp")) else f"{latest['cpu_temp']}°C")
            with t2: st.metric("Поточна темп. Мат. плати (MB)", "N/A" if pd.isna(latest.get("mb_temp")) else f"{latest['mb_temp']}°C")

            if df[["cpu_temp", "mb_temp"]].notna().any().any():
                fig_temp = go.Figure()
                fig_temp.add_trace(go.Scatter(x=dg["ts"], y=dg['cpu_temp'], name='CPU Temp (°C)', line=dict(color='#f38ba8')))
                fig_temp.add_trace(go.Scatter(x=dg["ts"], y=dg['mb_temp'], name='Motherboard (°C)', line=dict(color='#fab387')))
                fig_temp.update_layout(
                    height=300, margin=dict(l=0, r=0, t=10, b=40), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                    xaxis_title="Час", yaxis_title="Температура (°C)", uirevision="keep"
                )
                st.plotly_chart(fig_temp, use_container_width=True, config={'scrollZoom': True})
            else:
                st.info("Датчики температури недоступні (на Windows запустіть LibreHardwareMonitor із увімкненим Remote Web Server).")
            st.markdown("---")

            # 3. МЕРЕЖА ТА ДИСКИ
            st.subheader("📡 Мережа та 💾 Дискові операції")
            m1, m2, m3, m4 = st.columns(4)
            with m1: st.metric("🌐 Завантаження", f"{latest['net_recv_kbps']} KB/s")
            with m2: st.metric("🌐 Віддача", f"{latest['net_sent_kbps']} KB/s")
            with m3: st.metric("💾 Читання диска", f"{latest.get('disk_read_mbps', 0.0)} MB/s")
            with m4: st.metric("💾 Запис на диск", f"{latest.get('disk_write_mbps', 0.0)} MB/s")

            fig_net = go.Figure()
            fig_net.add_trace(go.Scatter(x=dg["ts"], y=dg['net_sent_kbps'], fill='tozeroy', name='Віддача (KB/s)', line=dict(color='#a6e3a1')))
            fig_net.add_trace(go.Scatter(x=dg["ts"], y=dg['net_recv_kbps'], fill='tozeroy', name='Завантаження (KB/s)', line=dict(color='#fab387')))
            fig_net.update_layout(
                height=300, margin=dict(l=0, r=0, t=10, b=40), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                xaxis_title="Час", yaxis_title="Швидкість (KB/s)", uirevision="keep"
            )
            st.plotly_chart(fig_net, use_container_width=True, config={'scrollZoom': True})
            st.markdown("---")

            if latest.get("gpu_info"):
                st.subheader("🎮 Стан Відеокарти")
                gpu_cols = st.columns(len(latest["gpu_info"]))
                for i, gpu in enumerate(latest["gpu_info"]):
                    with gpu_cols[i]:
                        st.info(f"**{gpu['name']}**")
                        st.metric("GPU Load", f"{gpu['load']}%")
                        st.metric("GPU Temp", f"{gpu['temp']}°C")
                        st.progress(min(1.0, max(0.0, gpu['load'] / 100)))
                st.markdown("---")

            # 4. ПРОГНОЗ
            st.subheader("📊 Аналітика та прогноз")
            st.caption("Лінійний тренд за останніми ~60 точками безперервного відрізка (після останнього розриву в даних), прогноз на 10 кроків уперед.")
            tab_cpu, tab_ram = st.tabs(["🖥️ Прогноз CPU", "📦 Прогноз RAM"])
            for tab, column, title, color, y_title in (
                (tab_cpu, 'cpu_percent', 'Поточне CPU', '#89b4fa', 'Завантаження CPU (%)'),
                (tab_ram, 'ram_percent', 'Поточне ОЗУ', '#a6e3a1', 'Завантаження RAM (%)'),
            ):
                with tab:
                    if offline:
                        st.info("Прогноз недоступний (сервер офлайн)")
                    else:
                        fig, f = draw_forecast_chart(df, column, title, color, y_title)
                        st.plotly_chart(fig, use_container_width=True, config={'scrollZoom': True})
                        msg = eta_message(f)
                        if msg:
                            st.caption(msg)
            st.markdown("---")

            # 5. УПРАВЛІННЯ
            st.subheader("🛡️ Управління процесами")
            left_col, right_col = st.columns([1, 4])
            with left_col:
                st.caption("Введіть PID для примусового закриття.")
                pid_to_kill = st.number_input("PID", min_value=1, step=1, value=1, label_visibility="collapsed", disabled=ROLE != "admin")
                if st.button("🛑 KILL", type="primary", use_container_width=True, disabled=offline or ROLE != "admin"):
                    _, err = api("POST", f"/kill/{quote(selected_host, safe='')}/{int(pid_to_kill)}", timeout=3)
                    if err:
                        st.error(err)
                    else:
                        st.success("Команду відправлено! Діє 60 с, агент виконає її при наступному звʼязку.")
            with right_col:
                p_df = pd.DataFrame(latest.get('top_processes') or [])
                if not p_df.empty:
                    p_df = p_df.rename(columns={"pid": "PID", "name": "Назва", "cpu_percent": "CPU%", "memory_percent": "RAM%"})
                    st.dataframe(p_df[["PID", "Назва", "CPU%", "RAM%"]], use_container_width=True, hide_index=True)
            st.markdown("---")

            st.subheader("⚠️ Зона контролю (Power Management)")
            st.caption("Зніміть два рівні блокування (Крок 1 ➔ Крок 2). Команда діє 60 с; якщо агент її не забрав — скасовується.")
            step1_key, step2_key, reset_key = f"unlock1_{selected_host}", f"unlock2_{selected_host}", f"reset_power_{selected_host}"

            if st.session_state.get(reset_key):
                st.session_state[step1_key] = st.session_state[step2_key] = st.session_state[reset_key] = False

            if step1_key not in st.session_state: st.session_state[step1_key] = False
            if step2_key not in st.session_state: st.session_state[step2_key] = False

            p_c1, p_c2, p_c3 = st.columns([1, 1, 2])
            with p_c1: st.toggle("🔓 Розблокувати Крок 1", key=step1_key, disabled=ROLE != "admin")
            with p_c2: st.toggle("🔓 Розблокувати Крок 2", key=step2_key, disabled=not st.session_state[step1_key])
            with p_c3:
                if st.session_state[step1_key] and st.session_state[step2_key]:
                    b1, b2 = st.columns(2)
                    for col, action, label, toast_text, icon in (
                        (b1, "reboot", "🔄 РЕСТАРТ", "Команду ПЕРЕЗАВАНТАЖЕННЯ відправлено!", "🔄"),
                        (b2, "shutdown", "🛑 ВИМКНУТИ", "Команду ВИМКНЕННЯ відправлено!", "🛑"),
                    ):
                        with col:
                            if st.button(label, type="primary", use_container_width=True, disabled=offline, key=f"{action}_{selected_host}"):
                                _, err = api("POST", f"/sysaction/{quote(selected_host, safe='')}/{action}", timeout=3)
                                if err:
                                    st.error(err)
                                else:
                                    st.toast(toast_text, icon=icon)
                                    st.session_state[reset_key] = True; time.sleep(1); st.rerun()
                else:
                    st.info("🔒 Систему заблоковано.")

if auto_refresh and selected_view not in ("settings", "connection", "users"):
    st_autorefresh(interval=3000, key="dashboard_refresh")
