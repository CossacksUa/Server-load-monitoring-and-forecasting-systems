import os
import sys
import time
import platform
import json
import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel
from typing import List, Dict, Any, Optional
import sqlite3
import datetime
import multiprocessing
import traceback

# ==========================================
# РОБОТА З КОНФІГУРАЦІЄЮ ТА ДИНАМІЧНИМ ТАЙМЕРОМ
# ==========================================
CONFIG_FILE = "server_config.json"
DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8000

def parse_host_port(raw_input):
    """Розумний парсер вводу для сервера"""
    raw = raw_input.strip()
    if not raw:
        return DEFAULT_HOST, DEFAULT_PORT
        
    if ":" in raw:
        parts = raw.split(":")
        return parts[0], int(parts[1])
        
    # Якщо користувач ввів тільки цифри (наприклад, "8080") -> це порт
    if raw.isdigit():
        return DEFAULT_HOST, int(raw)
        
    # Якщо користувач ввів тільки IP (наприклад, "192.168.1.100") -> це хост
    return raw, DEFAULT_PORT

def get_binding_with_timeout(timeout=60):
    print("\n" + "="*55)
    print("🚀 ПЕРШИЙ ЗАПУСК СЕРВЕРА (FastAPI)")
    print("="*55)
    print("Введіть IP та Порт для запуску (наприклад, 0.0.0.0:8000).")
    print(" ➔ 0.0.0.0 означає доступ з БУДЬ-ЯКОГО комп'ютера у мережі.")
    print(" ➔ 127.0.0.1 означає доступ ТІЛЬКИ з цього комп'ютера.")
    print(f"Якщо нічого не вводити, через {timeout} сек запуститься {DEFAULT_HOST}:{DEFAULT_PORT}")
    print("-" * 55)

    user_input = ""
    start_time = time.time()

    if platform.system() == "Windows":
        import msvcrt
        while True:
            remaining = int(timeout - (time.time() - start_time))
            if remaining <= 0:
                print(f"\r[Час вийшов] Стандартний запуск: {DEFAULT_HOST}:{DEFAULT_PORT}" + " "*20)
                return DEFAULT_HOST, DEFAULT_PORT

            sys.stdout.write(f"\r[{remaining:02d} сек] Хост:Порт -> {user_input} ")
            sys.stdout.flush()

            if msvcrt.kbhit():
                char = msvcrt.getch()
                if char in (b'\r', b'\n'):  
                    print()
                    return parse_host_port(user_input)
                elif char == b'\x08':       
                    user_input = user_input[:-1]
                else:
                    try: user_input += char.decode('utf-8')
                    except: pass
            time.sleep(0.05)
    else:
        import select
        sys.stdout.write("Хост:Порт (або зачекайте 60 сек): ")
        sys.stdout.flush()
        i, o, e = select.select([sys.stdin], [], [], timeout)
        if i:
            user_input = sys.stdin.readline().strip()
            return parse_host_port(user_input)
        else:
            print(f"\nЧас вийшов! Застосовано: {DEFAULT_HOST}:{DEFAULT_PORT}")
            return DEFAULT_HOST, DEFAULT_PORT

def load_server_config():
    if not os.path.exists(CONFIG_FILE):
        host, port = get_binding_with_timeout(60)
        new_config = {"host": host, "port": port}
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(new_config, f, indent=4)
        except: pass
        return new_config
    else:
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except:
            return {"host": DEFAULT_HOST, "port": DEFAULT_PORT}

# Отримуємо налаштування
config_data = load_server_config()
SERVER_HOST = config_data.get("host", DEFAULT_HOST)
SERVER_PORT = int(config_data.get("port", DEFAULT_PORT))


# ==========================================
# ІНІЦІАЛІЗАЦІЯ FASTAPI ТА БАЗИ ДАНИХ
# ==========================================
app = FastAPI(title="Система Моніторингу Enterprise")

def init_db():
    conn = sqlite3.connect("metrics.db")
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS system_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT, hostname TEXT, cpu_percent REAL, cpu_temp REAL, mb_temp REAL, 
            ram_percent REAL, disk_percent REAL, net_sent_kbps REAL, net_recv_kbps REAL, 
            net_total_sent_mb REAL, net_total_recv_mb REAL, gpu_info TEXT, top_processes TEXT
        )
    ''')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS server_settings (
            hostname TEXT PRIMARY KEY, alias TEXT, os_type TEXT, is_hidden INTEGER DEFAULT 0
        )
    ''')
    
    # М'яка міграція: додавання колонки для дисків, якщо їх ще немає
    try: cursor.execute("ALTER TABLE system_metrics ADD COLUMN disk_read_mbps REAL DEFAULT 0.0")
    except: pass
    try: cursor.execute("ALTER TABLE system_metrics ADD COLUMN disk_write_mbps REAL DEFAULT 0.0")
    except: pass
    
    conn.commit()
    conn.close()

# --- МОДЕЛІ ДАНИХ ---
class MetricData(BaseModel):
    hostname: str
    cpu_percent: float
    cpu_temp: Optional[float] = None
    mb_temp: Optional[float] = None  
    ram_percent: float
    disk_percent: float
    net_sent_kbps: float = 0.0
    net_recv_kbps: float = 0.0
    net_total_sent_mb: float = 0.0
    net_total_recv_mb: float = 0.0
    disk_read_mbps: float = 0.0   
    disk_write_mbps: float = 0.0  
    gpu_info: List[Dict[str, Any]] = []
    top_processes: List[Dict[str, Any]]

class ServerSettingUpdate(BaseModel):
    hostname: str
    alias: Optional[str] = None
    os_type: str = "Unknown"
    is_hidden: int = 0

# --- ЕНДПОІНТИ НАЛАШТУВАНЬ ---
@app.get("/api/settings")
async def get_settings():
    conn = sqlite3.connect("metrics.db")
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM server_settings")
    rows = cursor.fetchall()
    conn.close()
    return {row["hostname"]: dict(row) for row in rows}

@app.post("/api/settings")
async def update_settings(setting: ServerSettingUpdate):
    conn = sqlite3.connect("metrics.db")
    cursor = conn.cursor()
    cursor.execute('''
        INSERT OR REPLACE INTO server_settings (hostname, alias, os_type, is_hidden)
        VALUES (?, ?, ?, ?)
    ''', (setting.hostname, setting.alias, setting.os_type, setting.is_hidden))
    conn.commit()
    conn.close()
    return {"status": "success"}

@app.delete("/api/server/{hostname}")
async def delete_server(hostname: str):
    conn = sqlite3.connect("metrics.db")
    cursor = conn.cursor()
    cursor.execute("DELETE FROM system_metrics WHERE hostname = ?", (hostname,))
    cursor.execute("DELETE FROM server_settings WHERE hostname = ?", (hostname,))
    conn.commit()
    conn.close()
    return {"status": "success"}

# --- ЕНДПОІНТИ МОНІТОРИНГУ ---
pending_kills = {} 
pending_sys_actions = {} 

@app.post("/api/kill/{hostname}/{pid}")
async def add_kill_task(hostname: str, pid: int):
    if hostname not in pending_kills: pending_kills[hostname] = []
    pending_kills[hostname].append(pid)
    return {"status": "success"}

@app.post("/api/sysaction/{hostname}/{action}")
async def add_sys_action(hostname: str, action: str, payload: dict = {}):
    pwd = payload.get("password", "") 
    if hostname not in pending_sys_actions: pending_sys_actions[hostname] = []
    pending_sys_actions[hostname].append({"action": action, "password": pwd})
    return {"status": "success"}

@app.post("/api/metrics")
async def receive_metrics(data: MetricData):
    conn = sqlite3.connect("metrics.db")
    cursor = conn.cursor()
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor.execute('''
        INSERT INTO system_metrics (timestamp, hostname, cpu_percent, cpu_temp, mb_temp, ram_percent, disk_percent, 
        net_sent_kbps, net_recv_kbps, net_total_sent_mb, net_total_recv_mb, disk_read_mbps, disk_write_mbps, gpu_info, top_processes)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (now, data.hostname, data.cpu_percent, data.cpu_temp, data.mb_temp, data.ram_percent, data.disk_percent,
        data.net_sent_kbps, data.net_recv_kbps, data.net_total_sent_mb, data.net_total_recv_mb, 
        data.disk_read_mbps, data.disk_write_mbps, json.dumps(data.gpu_info), json.dumps(data.top_processes)))
    conn.commit()
    conn.close()
    
    pids_to_kill = pending_kills.get(data.hostname, [])
    sys_actions = pending_sys_actions.get(data.hostname, []) 
    if data.hostname in pending_kills: pending_kills[data.hostname] = [] 
    if data.hostname in pending_sys_actions: pending_sys_actions[data.hostname] = [] 
        
    return {"status": "success", "commands": {"kill_pids": pids_to_kill, "sys_actions": sys_actions}}

@app.get("/api/metrics")
async def get_metrics():
    conn = sqlite3.connect("metrics.db")
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM system_metrics ORDER BY id DESC LIMIT 500')
    rows = cursor.fetchall()
    conn.close()
    result = []
    for row in reversed(rows):
        item = dict(row)
        item['top_processes'] = json.loads(item['top_processes'])
        item['gpu_info'] = json.loads(item['gpu_info']) if item.get('gpu_info') else []
        result.append(item)
    return result

# ==========================================
# МАГІЯ ЗАПУСКУ СЕРВЕРА З КОДУ
# ==========================================
if __name__ == "__main__":
    # ЦЕЙ РЯДОК ЖИТТЄВО НЕОБХІДНИЙ ДЛЯ WINDOWS .EXE (UVICORN)
    multiprocessing.freeze_support()
    
    try:
        print(f"\n[+] Ініціалізація бази даних...")
        init_db() 
        
        print(f"[+] Сервер успішно стартує!")
        print(f"[+] Агенти повинні відправляти дані на: http://{SERVER_HOST}:{SERVER_PORT}/api/metrics")
        print(f"[+] Дашборд повинен підключатися до: http://{SERVER_HOST}:{SERVER_PORT}/api")
        
        # Програмний запуск uvicorn 
        uvicorn.run(app, host=SERVER_HOST, port=SERVER_PORT, log_config=None)
        
    except Exception as e:
        # Якщо станеться помилка, вікно НЕ закриється, а покаже текст
        print("\n" + "="*50)
        print("❌ КРИТИЧНА ПОМИЛКА ПРИ ЗАПУСКУ СЕРВЕРА:")
        traceback.print_exc()
        print("="*50)
        input("\nНатисніть Enter, щоб закрити вікно...")