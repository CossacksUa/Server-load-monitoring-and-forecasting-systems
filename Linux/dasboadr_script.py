import os
import sys
import time
import platform
import json

# ==========================================
# РОБОТА З КОНФІГУРАЦІЄЮ ТА ДИНАМІЧНИМ ТАЙМЕРОМ
# ==========================================
CONFIG_FILE = "dashboard_config.json"
DEFAULT_API_URL = "http://127.0.0.1:8000/api"

def format_dashboard_url(raw_url):
    """Автоматично виправляє URL для Дашборду"""
    url = raw_url.strip().rstrip('/')
    
    if not url.startswith("http"):
        url = f"http://{url}"
        
    if ":" not in url.split("://")[1]:
        url = f"{url}:8000"
        
    # Дашборду потрібен корінь /api, а не /api/metrics
    if url.endswith("/api/metrics"):
        url = url.replace("/api/metrics", "/api")
    elif not url.endswith("/api"):
        url = f"{url}/api"
        
    return url

def get_url_with_timeout(timeout=60):
    print("\n" + "="*55)
    print("ПЕРШИЙ ЗАПУСК ПАНЕЛІ КЕРУВАННЯ (DASHBOARD)")
    print("="*55)
    print("Введіть URL-адресу сервера і натисніть [Enter].")
    print(f"Якщо нічого не вводити, через {timeout} сек застосується стандартна.")
    print("-" * 55)

    user_input = ""
    start_time = time.time()

    if platform.system() == "Windows":
        import msvcrt
        while True:
            remaining = int(timeout - (time.time() - start_time))
            if remaining <= 0:
                print(f"\r[Час вийшов] Стандартна адреса: {DEFAULT_API_URL}" + " "*20)
                return DEFAULT_API_URL

            sys.stdout.write(f"\r[{remaining:02d} сек] Ваш URL: {user_input} ")
            sys.stdout.flush()

            if msvcrt.kbhit():
                char = msvcrt.getch()
                if char in (b'\r', b'\n'):  
                    print()
                    return user_input.strip() if user_input.strip() else DEFAULT_API_URL
                elif char == b'\x08':       
                    user_input = user_input[:-1]
                else:
                    try:
                        user_input += char.decode('utf-8')
                    except:
                        pass
            time.sleep(0.05)
    else:
        import select
        sys.stdout.write("Ваш URL (або зачекайте 60 сек): ")
        sys.stdout.flush()
        i, o, e = select.select([sys.stdin], [], [], timeout)
        if i:
            user_input = sys.stdin.readline().strip()
            return user_input if user_input else DEFAULT_API_URL
        else:
            print(f"\nЧас вийшов! Застосовано: {DEFAULT_API_URL}")
            return DEFAULT_API_URL

def load_dashboard_config():
    if not os.path.exists(CONFIG_FILE):
        url = get_url_with_timeout(60)
        url = format_dashboard_url(url) 
        
        new_config = {"api_url": url}
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(new_config, f, indent=4)
        except: pass
        return new_config
    else:
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                config_data = json.load(f)
                config_data["api_url"] = format_dashboard_url(config_data.get("api_url", DEFAULT_API_URL))
                return config_data
        except:
            return {"api_url": DEFAULT_API_URL}

# Отримуємо конфігурацію ДО імпорту Streamlit
config_data = load_dashboard_config()
API_URL = config_data.get("api_url", DEFAULT_API_URL)


# =========================
# ІМПОРТ БІБЛІОТЕК ДЛЯ ІНТЕРФЕЙСУ
# =========================
import streamlit as st
import requests
import pandas as pd
import numpy as np
import datetime
import plotly.graph_objects as go
from sklearn.linear_model import LinearRegression
from streamlit_autorefresh import st_autorefresh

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

OFFLINE_THRESHOLD_SEC = 20

# Візуальне попередження в сайдбарі про поточний режим API
if "127.0.0.1" in API_URL or "localhost" in API_URL:
    st.sidebar.caption(f"🔧 API: Локальне ({API_URL})")
else:
    st.sidebar.caption(f"🌐 API: Віддалене ({API_URL})")

# =========================
# API ФУНКЦІЇ
# =========================
@st.cache_data(ttl=3, show_spinner=False)
def fetch_data():
    try: return requests.get(f"{API_URL}/metrics", timeout=3).json()
    except: return []

@st.cache_data(ttl=3, show_spinner=False)
def fetch_settings():
    try: return requests.get(f"{API_URL}/settings", timeout=2).json()
    except: return {}

def get_status_color(value):
    if value >= 85: return "#f38ba8" 
    elif value >= 60: return "#f9e2af" 
    return "#a6e3a1" 

def is_offline(timestamp_str):
    if not timestamp_str: return True
    try:
        last_dt = datetime.datetime.strptime(timestamp_str, "%Y-%m-%d %H:%M:%S")
        return (datetime.datetime.now() - last_dt).total_seconds() > OFFLINE_THRESHOLD_SEC
    except: return True

def predict_future(y_values, future_steps=10):
    if len(y_values) < 5: return [], []

    # Формуємо масив з In-Memory тренуванням моделі
    model = LinearRegression().fit(np.arange(len(y_values)).reshape(-1, 1), np.array(y_values))
    
    # Генерація кроків для прогнозування
    future_X = np.arange(len(y_values), len(y_values) + future_steps).reshape(-1, 1)

    # Повернення результату з обмеженням від 0 до 100 відсотків
    return future_X.flatten(), np.clip(model.predict(future_X), 0, 100)

def draw_forecast_chart(df, column_name, title, color_line, y_axis_title):
    y_vals = df[column_name].tolist()
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=np.arange(len(df)), y=y_vals, name=title, line=dict(color=color_line, width=3)))
    
    future_x, future_y = predict_future(y_vals)
    if len(future_x) > 0:
        fig.add_trace(go.Scatter(x=np.insert(future_x, 0, len(y_vals)-1), y=np.insert(future_y, 0, y_vals[-1]), name='ML Прогноз', line=dict(color='#f38ba8', dash='dash')))
        
    fig.update_layout(
        height=350, paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", margin=dict(l=0, r=0, t=10, b=40),
        xaxis_title="Час (цикли вимірювання)", yaxis_title=y_axis_title
    )
    return fig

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
        gauge={'axis': {'range': [0, 100], 'tickwidth': 1, 'tickcolor': "#45475a"}, 'bar': {'color': color, 'thickness': 0.8}, 'bgcolor': "#313244", 'borderwidth': 0, 'steps': [{'range': [0, 60], 'color': '#313244'}, {'range': [60, 85], 'color': '#45475a'}]}
    ))
    fig.update_layout(height=250, margin=dict(l=10, r=10, t=50, b=10), paper_bgcolor="rgba(0,0,0,0)")
    return fig

# =========================
# ЗАВАНТАЖЕННЯ ДАНИХ
# =========================
data = fetch_data()
settings = fetch_settings()

if not data:
    st.title("⚡ SysMonitor Enterprise")
    st.warning("🔴 API недоступне або немає даних від Агентів.")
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
        host_stats.append({'host': host, 'cpu': latest['cpu_percent'], 'offline': is_offline(latest.get('timestamp'))})
    host_stats.sort(key=lambda x: (x['offline'], -x['cpu']))
    dynamic_hosts = [x['host'] for x in host_stats]

    # =========================
    # SIDEBAR
    # =========================
    st.sidebar.title("🖥️ Навігація")

    if "nav_state" not in st.session_state: st.session_state.nav_state = "overview"
    if "server_selector" not in st.session_state: st.session_state.server_selector = "-- Оберіть сервер --"

    def set_overview():
        st.session_state.nav_state = "overview"
        st.session_state.server_selector = "-- Оберіть сервер --"

    def set_settings():
        st.session_state.nav_state = "settings"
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

    st.sidebar.markdown("---")
    auto_refresh = st.sidebar.checkbox("🔄 Автооновлення (3 сек)", value=True)
    st.sidebar.markdown("<br>" * 8, unsafe_allow_html=True)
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
                offline = is_offline(latest.get('timestamp'))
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
                alias, os_type, is_hidden = s.get("alias", h), s.get("os_type", "Unknown"), bool(s.get("is_hidden", 0))
                status_badge = "👻 Приховано" if is_hidden else ("🔴 Offline" if is_offline(df_all[df_all['hostname'] == h].iloc[-1].get('timestamp')) else "🟢 Online")
                
                with st.expander(f"🖥️ {h}  (Alias: {alias}) - {status_badge}"):
                    c1, c2 = st.columns([3, 1])
                    with c1:
                        new_alias = st.text_input("Зрозуміла назва (Alias)", value=alias, key=f"alias_{h}")
                        os_options = ["Unknown", "Windows", "Linux", "Docker", "MacOS"]
                        new_os = st.selectbox("Тип ОС", os_options, index=os_options.index(os_type) if os_type in os_options else 0, key=f"os_{h}")
                        new_hidden = st.checkbox("Приховати з дашборду", value=is_hidden, key=f"hid_{h}")
                        if st.button("💾 Зберегти налаштування", key=f"save_{h}"):
                            requests.post(f"{API_URL}/settings", json={"hostname": h, "alias": new_alias, "os_type": new_os, "is_hidden": 1 if new_hidden else 0})
                            st.success("Збережено!"); time.sleep(0.5); st.rerun()
                    with c2:
                        st.markdown("<br><br><br>", unsafe_allow_html=True)
                        if st.button("🗑️ ВИДАЛИТИ ДАНІ", type="primary", key=f"del_{h}"):
                            requests.delete(f"{API_URL}/server/{h}")
                            st.toast("Видалено!"); time.sleep(1); st.rerun()

        # --- СТОРІНКА 3: ДЕТАЛЬНИЙ ОГЛЯД СЕРВЕРА ---
        else:
            df = host_map[selected_host].copy()
            latest = df.iloc[-1].to_dict()
            offline = is_offline(latest.get('timestamp'))
            alias = get_display_name(selected_host)
            os_type = settings.get(selected_host, {}).get("os_type", "Unknown")

            st.title(f"{get_os_icon(os_type)} Детально: {alias}")
            st.caption(f"**Hostname:** `{selected_host}` | Status: **{'🔴 OFFLINE' if offline else '🟢 ONLINE'}** | Останнє оновлення: {latest.get('timestamp', 'N/A')}")

            # 1. СЕКЦІЯ РЕСУРСІВ
            st.subheader("⚙️ Ресурси")
            g1, g2, g3 = st.columns(3)
            with g1: st.plotly_chart(draw_detail_gauge(latest['cpu_percent'], "CPU"), use_container_width=True, config={'displayModeBar': False})
            with g2: st.plotly_chart(draw_detail_gauge(latest['ram_percent'], "RAM"), use_container_width=True, config={'displayModeBar': False})
            with g3: st.plotly_chart(draw_detail_gauge(latest['disk_percent'], "DISK Space"), use_container_width=True, config={'displayModeBar': False})
            st.markdown("---")

            # 2. НОВИЙ ГРАФІК ТЕМПЕРАТУРИ
            st.subheader("🌡️ Температурні показники (°C)")
            t1, t2 = st.columns(2)
            with t1: st.metric("Поточна темп. Процесора (CPU)", "N/A" if pd.isna(latest.get("cpu_temp")) else f"{latest['cpu_temp']}°C")
            with t2: st.metric("Поточна темп. Мат. плати (MB)", "N/A" if pd.isna(latest.get("mb_temp")) else f"{latest['mb_temp']}°C")
            
            fig_temp = go.Figure()
            fig_temp.add_trace(go.Scatter(x=np.arange(len(df)), y=df['cpu_temp'].values, name='CPU Temp (°C)', line=dict(color='#f38ba8')))
            fig_temp.add_trace(go.Scatter(x=np.arange(len(df)), y=df['mb_temp'].values, name='Motherboard (°C)', line=dict(color='#fab387')))
            fig_temp.update_layout(
                height=300, margin=dict(l=0, r=0, t=10, b=40), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                xaxis_title="Час (цикли вимірювання)", yaxis_title="Температура (°C)"
            )
            st.plotly_chart(fig_temp, use_container_width=True, config={'scrollZoom': True})
            st.markdown("---")

            # 3. МЕРЕЖА ТА ДИСКИ
            st.subheader("📡 Мережа та 💾 Дискові операції")
            m1, m2, m3, m4 = st.columns(4)
            with m1: st.metric("🌐 Завантаження", f"{latest['net_recv_kbps']} KB/s")
            with m2: st.metric("🌐 Віддача", f"{latest['net_sent_kbps']} KB/s")
            with m3: st.metric("💾 Читання диска", f"{latest.get('disk_read_mbps', 0.0)} MB/s")
            with m4: st.metric("💾 Запис на диск", f"{latest.get('disk_write_mbps', 0.0)} MB/s")

            fig_net = go.Figure()
            fig_net.add_trace(go.Scatter(x=np.arange(len(df)), y=df['net_sent_kbps'].values, fill='tozeroy', name='Віддача (KB/s)', line=dict(color='#a6e3a1')))
            fig_net.add_trace(go.Scatter(x=np.arange(len(df)), y=df['net_recv_kbps'].values, fill='tozeroy', name='Завантаження (KB/s)', line=dict(color='#fab387')))
            fig_net.update_layout(
                height=300, margin=dict(l=0, r=0, t=10, b=40), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                xaxis_title="Час (цикли вимірювання)", yaxis_title="Швидкість (KB/s)"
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
                        st.progress(gpu['load'] / 100)
                st.markdown("---")

            # 4. АНАЛІТИКА ТА ML
            st.subheader("📊 Аналітика та Machine Learning (Прогноз)")
            tab_cpu, tab_ram = st.tabs(["🖥️ Прогноз CPU", "📦 Прогноз RAM"])
            with tab_cpu:
                if not offline: st.plotly_chart(draw_forecast_chart(df, 'cpu_percent', 'Поточне CPU', '#89b4fa', 'Завантаження CPU (%)'), use_container_width=True, config={'scrollZoom': True})
                else: st.info("Прогноз недоступний (сервер офлайн)")
            with tab_ram:
                if not offline: st.plotly_chart(draw_forecast_chart(df, 'ram_percent', 'Поточне ОЗУ', '#a6e3a1', 'Завантаження RAM (%)'), use_container_width=True, config={'scrollZoom': True})
                else: st.info("Прогноз недоступний (сервер офлайн)")
            st.markdown("---")

            # 5. УПРАВЛІННЯ
            st.subheader("🛡️ Управління процесами")
            left_col, right_col = st.columns([1, 4])
            with left_col:
                st.caption("Введіть PID для примусового закриття.")
                pid_to_kill = st.number_input("PID", min_value=0, step=1, label_visibility="collapsed")
                if st.button("🛑 KILL", type="primary", use_container_width=True) and not offline:
                    try:
                        if requests.post(f"{API_URL}/kill/{selected_host}/{pid_to_kill}", timeout=2).status_code == 200: st.success("Команду відправлено!")
                    except: st.error("Сервер недоступний")
            with right_col:
                p_df = pd.DataFrame(latest['top_processes'])
                if not p_df.empty:
                    p_df = p_df.rename(columns={"pid": "PID", "name": "Назва", "cpu_percent": "CPU%", "memory_percent": "RAM%"})
                    st.dataframe(p_df[["PID", "Назва", "CPU%", "RAM%"]], use_container_width=True, hide_index=True)
            st.markdown("---")

            st.subheader("⚠️ Зона контролю (Power Management)")
            st.caption("Зніміть два рівні блокування (Крок 1 ➔ Крок 2).")
            step1_key, step2_key, reset_key = f"unlock1_{selected_host}", f"unlock2_{selected_host}", f"reset_power_{selected_host}"
            
            if st.session_state.get(reset_key):
                st.session_state[step1_key] = st.session_state[step2_key] = st.session_state[reset_key] = False

            if step1_key not in st.session_state: st.session_state[step1_key] = False
            if step2_key not in st.session_state: st.session_state[step2_key] = False

            p_c1, p_c2, p_c3 = st.columns([1, 1, 2])
            with p_c1: st.toggle("🔓 Розблокувати Крок 1", key=step1_key)
            with p_c2: st.toggle("🔓 Розблокувати Крок 2", key=step2_key, disabled=not st.session_state[step1_key])
            with p_c3:
                if st.session_state[step1_key] and st.session_state[step2_key]:
                    sudo_pwd = st.text_input("🔑 Пароль sudo", type="password", label_visibility="collapsed")
                    b1, b2 = st.columns(2)
                    with b1:
                        if st.button("🔄 РЕСТАРТ", type="primary", use_container_width=True):
                            requests.post(f"{API_URL}/sysaction/{selected_host}/reboot", json={"password": sudo_pwd}, timeout=2)
                            st.toast("Команду ПЕРЕЗАВАНТАЖЕННЯ відправлено!", icon="🔄")
                            st.session_state[reset_key] = True; time.sleep(1); st.rerun()
                    with b2:
                        if st.button("🛑 ВИМКНУТИ", type="primary", use_container_width=True):
                            requests.post(f"{API_URL}/sysaction/{selected_host}/shutdown", json={"password": sudo_pwd}, timeout=2)
                            st.toast("Команду ВИМКНЕННЯ відправлено!", icon="🛑")
                            st.session_state[reset_key] = True; time.sleep(1); st.rerun()
                else: st.info("🔒 Систему заблоковано.")

if 'auto_refresh' in locals() and auto_refresh and selected_view != "settings":
    st_autorefresh(interval=3000, key="dashboard_refresh")