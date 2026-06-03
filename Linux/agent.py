import os
import sys
import psutil
import requests
import time
import platform
import json
import subprocess

# ==========================================
# РОБОТА З КОНФІГУРАЦІЄЮ ТА ДИНАМІЧНИМ ТАЙМЕРОМ
# ==========================================
if getattr(sys, 'frozen', False):
    base_dir = os.path.dirname(sys.executable)
else:
    base_dir = os.path.dirname(os.path.abspath(__file__))

CONFIG_FILE = os.path.join(base_dir, "config.json")
DEFAULT_URL = "http://127.0.0.1:8000/api/metrics"
DEFAULT_INTERVAL = 5

def get_url_with_timeout(timeout=60):
    print("\n" + "="*55)
    print("🚀 ПЕРШИЙ ЗАПУСК АГЕНТА МОНІТОРИНГУ")
    print("="*55)
    print("Введіть URL-адресу сервера і натисніть [Enter].")
    print(f"Якщо нічого не вводити, через {timeout} сек застосується стандартна.")
    print("-" * 55)

    user_input = ""
    start_time = time.time()

    # ДИНАМІЧНИЙ ТАЙМЕР ДЛЯ WINDOWS
    if platform.system() == "Windows":
        import msvcrt
        while True:
            remaining = int(timeout - (time.time() - start_time))
            if remaining <= 0:
                print(f"\r[⏳ 0 сек] Час вийшов! Стандартна: {DEFAULT_URL}" + " "*20)
                return DEFAULT_URL

            # Виводимо таймер та введений текст в одному рядку
            sys.stdout.write(f"\r[⏳ {remaining:02d} сек] Ваш URL: {user_input} ")
            sys.stdout.flush()

            if msvcrt.kbhit():
                char = msvcrt.getch()
                if char in (b'\r', b'\n'):  # Натиснуто Enter
                    print()
                    return user_input.strip() if user_input.strip() else DEFAULT_URL
                elif char == b'\x08':       # Натиснуто Backspace
                    user_input = user_input[:-1]
                else:
                    try:
                        user_input += char.decode('utf-8')
                    except:
                        pass
            time.sleep(0.05)
    
    # ТАЙМЕР ДЛЯ LINUX
    else:
        import select
        sys.stdout.write("Ваш URL (або зачекайте 60 сек): ")
        sys.stdout.flush()
        i, o, e = select.select([sys.stdin], [], [], timeout)
        if i:
            user_input = sys.stdin.readline().strip()
            return user_input if user_input else DEFAULT_URL
        else:
            print(f"\nЧас вийшов! Застосовано: {DEFAULT_URL}")
            return DEFAULT_URL

def format_server_url(raw_url):
    """Автоматично виправляє введену адресу, якщо користувач забув http, порт або /api/metrics"""
    url = raw_url.strip().rstrip('/')
    
    # 1. Якщо користувач забув http://
    if not url.startswith("http"):
        url = f"http://{url}"
        
    # 2. Якщо користувач забув порт (перевіряємо чи є двокрапка після http://)
    if ":" not in url.split("://")[1]:
        url = f"{url}:8000"
        
    # 3. Якщо користувач забув шлях /api/metrics
    if not url.endswith("/api/metrics"):
        url = f"{url}/api/metrics"
        
    return url

def load_config():
    if not os.path.exists(CONFIG_FILE):
        url = get_url_with_timeout(60)
        
        # МАГІЯ ТУТ: Виправляємо URL перед тим, як зберегти
        url = format_server_url(url) 
        
        new_config = {"server_url": url, "interval_seconds": DEFAULT_INTERVAL}
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump(new_config, f, indent=4)
        except: pass
        return new_config
    else:
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                config_data = json.load(f)
                # Також виправляємо, якщо користувач криво відредагував config.json
                config_data["server_url"] = format_server_url(config_data.get("server_url", DEFAULT_URL))
                return config_data
        except:
            return {"server_url": DEFAULT_URL, "interval_seconds": DEFAULT_INTERVAL}
        
        
config = load_config()
SERVER_URL = config.get("server_url", DEFAULT_URL)
INTERVAL = config.get("interval_seconds", DEFAULT_INTERVAL)
HOSTNAME = platform.node()

# ==========================================
# ГЛОБАЛЬНІ ЗМІННІ ДЛЯ ЛІЧИЛЬНИКІВ
# ==========================================
last_net_io = psutil.net_io_counters()
last_disk_io = psutil.disk_io_counters()
last_time = time.time()

# ==========================================
# ФУНКЦІЇ ЗБОРУ МЕТРИК
# ==========================================
def get_temperatures():
    temps_data = {"cpu": None, "mb": None}
    if platform.system() == "Linux":
        try:
            if hasattr(psutil, "sensors_temperatures"):
                temps = psutil.sensors_temperatures()
                if temps:
                    if 'coretemp' in temps: temps_data["cpu"] = temps['coretemp'][0].current
                    elif 'cpu_thermal' in temps: temps_data["cpu"] = temps['cpu_thermal'][0].current
                    if 'acpitz' in temps: temps_data["mb"] = temps['acpitz'][0].current
        except: pass

    if platform.system() == "Windows" and temps_data["cpu"] is None:
        try:
            res = requests.get("http://127.0.0.1:8085/data.json", timeout=2)
            if res.status_code == 200:
                lhm_data = res.json()
                def find_temp(node, target_name):
                    if node.get("Text") == target_name and "°C" in node.get("Value", ""):
                        return float(node["Value"].replace("°C", "").replace(",", ".").strip())
                    for child in node.get("Children", []):
                        val = find_temp(child, target_name)
                        if val is not None: return val
                    return None
                cpu_temp = find_temp(lhm_data, "CPU Package")
                if cpu_temp:
                    temps_data["cpu"] = cpu_temp
                    temps_data["mb"] = cpu_temp
        except: pass
    return temps_data

def get_gpu_info():
    gpu_data = []
    try:
        if platform.system() == "Windows":
            creationflags = 0x08000000 
            res = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
                creationflags=creationflags, text=True
            )
        else:
            res = subprocess.check_output(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
                text=True
            )
        for line in res.strip().split('\n'):
            parts = [p.strip() for p in line.split(',')]
            if len(parts) == 5:
                gpu_data.append({
                    "name": parts[0],
                    "load": float(parts[1]) if parts[1] != '[Not Supported]' else 0.0,
                    "temp": float(parts[2]) if parts[2] != '[Not Supported]' else 0.0,
                    "memory_used": int(parts[3]) if parts[3] != '[Not Supported]' else 0,
                    "memory_total": int(parts[4]) if parts[4] != '[Not Supported]' else 0
                })
    except: pass 
    return gpu_data

def get_top_processes(limit=5):
    processes = []
    for proc in psutil.process_iter(['pid', 'name', 'cpu_percent', 'memory_percent']):
        try: processes.append(proc.info)
        except: pass
    processes.sort(key=lambda p: p.get('memory_percent') or 0, reverse=True)
    return processes[:limit]

def get_system_metrics():
    global last_net_io, last_disk_io, last_time
    current_net_io = psutil.net_io_counters()
    current_disk_io = psutil.disk_io_counters()
    current_time = time.time()
    time_diff = current_time - last_time
    
    if time_diff > 0:
        sent_kbps = ((current_net_io.bytes_sent - last_net_io.bytes_sent) / time_diff) / 1024
        recv_kbps = ((current_net_io.bytes_recv - last_net_io.bytes_recv) / time_diff) / 1024
        read_mbps = ((current_disk_io.read_bytes - last_disk_io.read_bytes) / time_diff) / (1024 * 1024)
        write_mbps = ((current_disk_io.write_bytes - last_disk_io.write_bytes) / time_diff) / (1024 * 1024)
    else:
        sent_kbps = recv_kbps = read_mbps = write_mbps = 0.0
        
    last_net_io, last_disk_io, last_time = current_net_io, current_disk_io, current_time
    temps = get_temperatures()

    return {
        "hostname": HOSTNAME, "cpu_percent": psutil.cpu_percent(interval=1), "cpu_temp": temps["cpu"],
        "mb_temp": temps["mb"], "ram_percent": psutil.virtual_memory().percent, "disk_percent": psutil.disk_usage('/').percent,
        "net_sent_kbps": round(sent_kbps, 2), "net_recv_kbps": round(recv_kbps, 2), "disk_read_mbps": round(read_mbps, 2),
        "disk_write_mbps": round(write_mbps, 2), "gpu_info": get_gpu_info(), "top_processes": get_top_processes(limit=5)
    }

# ==========================================
# ГОЛОВНИЙ ЦИКЛ (MAIN) ТА ПРИХОВУВАННЯ ВІКНА
# ==========================================
def main():
    print(f"\n[*] Агент працює на вузлі: {HOSTNAME}")
    print(f"[*] Цільовий сервер: {SERVER_URL}")
    print("\n[!] УВАГА: Консоль зникне через 3 секунди, але Агент продовжить роботу у фоні!")
    print("[!] Щоб зупинити його пізніше, скористайтеся Диспетчером завдань.")
    
    time.sleep(3)

    # МАГІЯ: Програмно ховаємо вікно консолі у Windows, не вбиваючи процес!
    if platform.system() == "Windows":
        import ctypes
        ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(), 0)

    # Фоновий цикл збору даних
    while True:
        data = get_system_metrics()
        try:
            response = requests.post(SERVER_URL, json=data, timeout=3)
            if response.status_code == 200:
                commands = response.json().get("commands", {})
                for action_obj in commands.get("sys_actions", []):
                    action, pwd = action_obj.get("action"), action_obj.get("password", "")
                    if action == "reboot":
                        if platform.system() == "Windows": os.system("shutdown /r /t 5")
                        else: os.system(f"echo '{pwd}' | sudo -S reboot")
                    elif action == "shutdown":
                        if platform.system() == "Windows": os.system("shutdown /s /t 5")
                        else: os.system(f"echo '{pwd}' | sudo -S shutdown now")
                
                for pid in commands.get("kill_pids", []):
                    try: psutil.Process(pid).terminate()
                    except: pass
        except Exception:
            pass # У фоні помилки просто ігноруються
            
        time.sleep(INTERVAL)

if __name__ == "__main__":
    main()