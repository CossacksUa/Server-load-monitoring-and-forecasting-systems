"""
SysMonitor — агент (Windows і Linux). Збирає метрики й надсилає їх на сервер.

Конфігурація (config.json поруч з агентом):
  server_url       - адреса сервера (напр. http://192.168.1.10:8000/api/metrics)
  api_token        - agent_token із server_config.json на сервері
  interval_seconds - інтервал надсилання (за замовчуванням 5)
  verify_tls       - перевіряти сертифікат при https (за замовчуванням true)
  hide_console     - сховати вікно консолі у Windows після старту (за замовчуванням true)
"""
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from logging.handlers import RotatingFileHandler

import psutil
import requests

import common

IS_WINDOWS = platform.system() == "Windows"
BASE_DIR = common.app_dir()
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
LOG_FILE = os.path.join(BASE_DIR, "agent.log")
DEFAULT_URL = "http://127.0.0.1:8000/api/metrics"
DEFAULT_INTERVAL = 5
HOSTNAME = platform.node()
DISK_PATH = (os.environ.get("SystemDrive", "C:") + "\\") if IS_WINDOWS else "/"
NCPU = psutil.cpu_count() or 1
NO_WINDOW = {"creationflags": 0x08000000} if IS_WINDOWS else {}

log = logging.getLogger("agent")


def setup_logging():
    log.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    try:
        fh = RotatingFileHandler(LOG_FILE, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        log.addHandler(fh)
    except OSError:
        pass
    if sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        log.addHandler(sh)


# ==========================================
# КОНФІГУРАЦІЯ
# ==========================================
def load_config():
    cfg = common.load_json(CONFIG_FILE, None)
    changed = not isinstance(cfg, dict)
    cfg = {} if changed else dict(cfg)

    if common.interactive_available():
        if not cfg.get("server_url"):
            print("\n" + "=" * 55)
            print("ПЕРШИЙ ЗАПУСК АГЕНТА МОНІТОРИНГУ")
            print("=" * 55)
            cfg["server_url"] = common.prompt_with_timeout(
                "Адреса сервера (напр. 192.168.1.10:8000)", DEFAULT_URL, timeout=60)
            changed = True
        if not cfg.get("api_token"):
            print("Токен агента (agent_token) знайдіть у server_config.json на сервері.")
            cfg["api_token"] = common.prompt_with_timeout("Agent token", "", timeout=120, secret=True)
            changed = True

    cfg.setdefault("server_url", DEFAULT_URL)
    cfg.setdefault("api_token", "")
    cfg.setdefault("interval_seconds", DEFAULT_INTERVAL)
    cfg.setdefault("verify_tls", True)
    cfg.setdefault("hide_console", True)

    try:
        cfg["server_url"] = common.normalize_url(cfg["server_url"], "/api/metrics")
    except ValueError:
        log.error("Некоректний server_url у config.json, використано %s", DEFAULT_URL)
        cfg["server_url"] = DEFAULT_URL
    try:
        cfg["interval_seconds"] = max(1.0, float(cfg["interval_seconds"]))
    except (TypeError, ValueError):
        cfg["interval_seconds"] = float(DEFAULT_INTERVAL)

    if changed:
        try:
            common.save_json(CONFIG_FILE, cfg, private=True)
        except OSError:
            log.exception("Не вдалося зберегти config.json")
    return cfg


# ==========================================
# ТЕМПЕРАТУРИ
# ==========================================
LHM_URL = "http://127.0.0.1:8085/data.json"   # веб-сервер LibreHardwareMonitor
_TEMP_RE = re.compile(r"-?\d+(?:[.,]\d+)?")
_CPU_SENSOR_NAMES = ("CPU Package", "Core (Tctl/Tdie)", "Core (Tdie)", "Core Max", "Core Average", "CPU Total")
_MB_SENSOR_NAMES = ("Motherboard", "System", "PCH", "Chipset")


def _walk(node):
    yield node
    for child in node.get("Children") or []:
        yield from _walk(child)


def _parse_temp(value):
    if not isinstance(value, str) or "°C" not in value:
        return None
    m = _TEMP_RE.search(value)
    return float(m.group().replace(",", ".")) if m else None


def _windows_temps():
    try:
        res = requests.get(LHM_URL, timeout=2)
        res.raise_for_status()
        tree = res.json()
    except (requests.RequestException, ValueError):
        return None, None
    sensors = {}
    for node in _walk(tree):
        t = _parse_temp(node.get("Value"))
        if t is not None:
            sensors.setdefault(node.get("Text"), t)
    cpu = next((sensors[n] for n in _CPU_SENSOR_NAMES if n in sensors), None)
    mb = next((sensors[n] for n in _MB_SENSOR_NAMES if n in sensors), None)
    return cpu, mb


def _linux_temps():
    if not hasattr(psutil, "sensors_temperatures"):
        return None, None
    try:
        temps = psutil.sensors_temperatures()
    except Exception:
        return None, None
    cpu = None
    for chip in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu-thermal"):
        entries = temps.get(chip)
        if entries:
            best = next((e for e in entries
                         if (e.label or "").lower() in ("package id 0", "tctl", "tdie")), entries[0])
            cpu = best.current
            break
    mb = None
    acpi = temps.get("acpitz")
    if acpi:
        mb = acpi[0].current
    return cpu, mb


def get_temperatures():
    return _windows_temps() if IS_WINDOWS else _linux_temps()


# ==========================================
# GPU (NVIDIA)
# ==========================================
NVIDIA_SMI = shutil.which("nvidia-smi")


def _num(value, cast=float, default=0):
    try:
        return cast(float(value))
    except (TypeError, ValueError):
        return default


def get_gpu_info():
    if not NVIDIA_SMI:
        return []
    try:
        out = subprocess.check_output(
            [NVIDIA_SMI, "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total",
             "--format=csv,noheader,nounits"],
            text=True, timeout=5, stderr=subprocess.DEVNULL, **NO_WINDOW)
    except (subprocess.SubprocessError, OSError):
        return []
    gpus = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) == 5:
            gpus.append({
                "name": parts[0],
                "load": _num(parts[1], float, 0.0),
                "temp": _num(parts[2], float, 0.0),
                "memory_used": _num(parts[3], int, 0),
                "memory_total": _num(parts[4], int, 0),
            })
    return gpus


# ==========================================
# ПРОЦЕСИ ТА МЕТРИКИ
# ==========================================
def get_top_processes():
    procs = []
    for p in psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]):
        info = p.info
        if info.get("pid") == 0:  # "System Idle Process" у Windows
            continue
        procs.append({
            "pid": info["pid"],
            "name": info.get("name") or "?",
            "cpu_percent": round((info.get("cpu_percent") or 0.0) / NCPU, 1),
            "memory_percent": round(info.get("memory_percent") or 0.0, 1),
        })
    by_mem = sorted(procs, key=lambda x: x["memory_percent"], reverse=True)[:5]
    by_cpu = sorted(procs, key=lambda x: x["cpu_percent"], reverse=True)[:3]
    return by_mem + [p for p in by_cpu if p not in by_mem]


_prev = {}


def prime_counters():
    """Ініціалізує лічильники, щоб перший цикл мав коректні значення."""
    _prev.update(time=time.time(), net=psutil.net_io_counters(), disk=psutil.disk_io_counters())
    psutil.cpu_percent(interval=None)
    for p in psutil.process_iter():
        try:
            p.cpu_percent(None)
        except psutil.Error:
            pass


def _rate(cur, prev, attr, dt, divisor):
    if cur is None or prev is None:
        return 0.0
    return max(0.0, getattr(cur, attr) - getattr(prev, attr)) / dt / divisor


def get_system_metrics():
    now = time.time()
    dt = max(now - _prev["time"], 1e-6)
    net, disk = psutil.net_io_counters(), psutil.disk_io_counters()
    sent_kbps = _rate(net, _prev.get("net"), "bytes_sent", dt, 1024)
    recv_kbps = _rate(net, _prev.get("net"), "bytes_recv", dt, 1024)
    read_mbps = _rate(disk, _prev.get("disk"), "read_bytes", dt, 1024 * 1024)
    write_mbps = _rate(disk, _prev.get("disk"), "write_bytes", dt, 1024 * 1024)
    _prev.update(time=now, net=net, disk=disk)

    try:
        disk_percent = psutil.disk_usage(DISK_PATH).percent
    except OSError:
        disk_percent = 0.0
    cpu_temp, mb_temp = get_temperatures()

    return {
        "hostname": HOSTNAME,
        "cpu_percent": min(100.0, psutil.cpu_percent(interval=None)),
        "cpu_temp": cpu_temp,
        "mb_temp": mb_temp,
        "ram_percent": min(100.0, psutil.virtual_memory().percent),
        "disk_percent": min(100.0, disk_percent),
        "net_sent_kbps": round(sent_kbps, 2),
        "net_recv_kbps": round(recv_kbps, 2),
        "net_total_sent_mb": round(net.bytes_sent / 1048576, 1) if net else 0.0,
        "net_total_recv_mb": round(net.bytes_recv / 1048576, 1) if net else 0.0,
        "disk_read_mbps": round(read_mbps, 2),
        "disk_write_mbps": round(write_mbps, 2),
        "gpu_info": get_gpu_info(),
        "top_processes": get_top_processes(),
    }


# ==========================================
# ВИКОНАННЯ КОМАНД ВІД СЕРВЕРА
# ==========================================
def run_power_action(action):
    if action not in ("reboot", "shutdown"):
        log.warning("Невідома дія від сервера проігнорована: %r", action)
        return
    if IS_WINDOWS:
        cmd = ["shutdown", "/r" if action == "reboot" else "/s", "/t", "5"]
    else:
        cmd = ["shutdown", "-r" if action == "reboot" else "-P", "now"]
        if hasattr(os, "geteuid") and os.geteuid() != 0:
            cmd = ["sudo", "-n"] + cmd  # -n: без пароля; потрібне правило NOPASSWD у sudoers
    log.warning("Виконую команду від сервера: %s", " ".join(cmd))
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15, **NO_WINDOW)
        if res.returncode != 0:
            log.error("Команда завершилась з кодом %s: %s", res.returncode, (res.stderr or "").strip())
    except (subprocess.SubprocessError, OSError):
        log.exception("Не вдалося виконати команду")


def kill_process(pid):
    protected = 4 if IS_WINDOWS else 1
    if not isinstance(pid, int) or pid <= protected or pid == os.getpid():
        log.warning("Відмова завершувати захищений/невалідний PID %r", pid)
        return
    try:
        proc = psutil.Process(pid)
        name = proc.name()
        proc.terminate()
        log.warning("Завершено процес %s (PID %d) за командою сервера", name, pid)
    except psutil.Error as e:
        log.error("Не вдалося завершити PID %d: %s", pid, e)


def handle_commands(commands):
    for pid in commands.get("kill_pids") or []:
        kill_process(pid)
    for item in commands.get("sys_actions") or []:
        run_power_action(item.get("action") if isinstance(item, dict) else None)


# ==========================================
# ГОЛОВНИЙ ЦИКЛ
# ==========================================
def hide_console_window():
    if not IS_WINDOWS:
        return
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def main():
    setup_logging()
    cfg = load_config()
    url, interval = cfg["server_url"], cfg["interval_seconds"]

    session = requests.Session()
    if cfg["api_token"]:
        session.headers["Authorization"] = f"Bearer {cfg['api_token']}"
    else:
        log.error("api_token порожній у %s — сервер відхилятиме запити (401).", CONFIG_FILE)

    log.info("Агент працює на вузлі %s, сервер: %s, інтервал: %ss", HOSTNAME, url, interval)
    log.info("Лог: %s", LOG_FILE)
    if IS_WINDOWS and cfg["hide_console"] and common.interactive_available():
        print("\nКонсоль буде сховано через 3 секунди, агент працює у фоні.")
        print("Зупинити: Диспетчер завдань. Лог: " + LOG_FILE)
        time.sleep(3)
        hide_console_window()

    prime_counters()
    time.sleep(1)

    failures = 0
    last_state = None
    while True:
        try:
            data = get_system_metrics()
            resp = session.post(url, json=data, timeout=5, verify=cfg["verify_tls"])
            if resp.status_code == 200:
                if last_state != "ok":
                    log.info("Зв'язок із сервером встановлено")
                    last_state = "ok"
                failures = 0
                handle_commands(resp.json().get("commands") or {})
            else:
                raise RuntimeError(f"HTTP {resp.status_code}" +
                                   (" (токен відхилено)" if resp.status_code == 401 else ""))
        except Exception as e:
            failures += 1
            state = f"err:{e.__class__.__name__}:{e}"
            if state != last_state:
                log.warning("Помилка надсилання метрик: %s", e)
                last_state = state
        delay = interval if failures == 0 else min(interval * (2 ** min(failures, 5)), 60)
        time.sleep(delay)


if __name__ == "__main__":
    main()
