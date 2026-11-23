"""
SysMonitor — сервер (FastAPI + SQLite).

Безпека:
  * agent_token — дозволяє ТІЛЬКИ надсилати метрики (POST /api/metrics);
  * admin_token — потрібен дашборду для читання даних і керування (kill / reboot / shutdown / видалення).
Обидва токени генеруються при першому запуску й лежать у server_config.json.
"""
import datetime
import hmac
import json
import logging
import math
import multiprocessing
import os
import secrets
import sqlite3
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from typing import Any, Dict, List, Literal, Optional

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field

import common

APP_DIR = common.app_dir()
CONFIG_FILE = os.path.join(APP_DIR, "server_config.json")
DB_FILE = os.path.join(APP_DIR, "metrics.db")
LOG_FILE = os.path.join(APP_DIR, "server.log")
TS_FORMAT = "%Y-%m-%d %H:%M:%S"
MAX_PENDING_PER_HOST = 50

DEFAULT_CONFIG = {
    "host": "0.0.0.0",
    "port": 8000,
    "retention_days": 7,       # скільки днів зберігати метрики
    "command_ttl_sec": 60,     # скільки секунд діє команда kill/reboot/shutdown
    "ssl_certfile": "",        # шлях до сертифіката для HTTPS (необов'язково)
    "ssl_keyfile": "",
}

log = logging.getLogger("server")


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
_config = None
_config_lock = threading.Lock()
_tokens_generated = False


def _ask_binding(default_host, default_port):
    print("\n" + "=" * 55)
    print("ПЕРШИЙ ЗАПУСК СЕРВЕРА")
    print("=" * 55)
    print("Введіть IP та порт (наприклад 0.0.0.0:8000).")
    print("  0.0.0.0   - доступ з будь-якого комп'ютера в мережі")
    print("  127.0.0.1 - доступ тільки з цього комп'ютера")
    raw = common.prompt_with_timeout("Хост:Порт", f"{default_host}:{default_port}", timeout=60)
    try:
        return common.parse_host_port(raw, default_host, default_port)
    except ValueError:
        print("Некоректне значення, використано стандартне.")
        return default_host, default_port


def get_config():
    global _config, _tokens_generated
    with _config_lock:
        if _config is not None:
            return _config
        cfg = dict(DEFAULT_CONFIG)
        existing = common.load_json(CONFIG_FILE, None)
        first_run = not isinstance(existing, dict)
        if not first_run:
            cfg.update(existing)
        changed = first_run
        if first_run and common.interactive_available():
            cfg["host"], cfg["port"] = _ask_binding(cfg["host"], cfg["port"])
        for key in ("agent_token", "admin_token"):
            if not cfg.get(key):
                cfg[key] = secrets.token_urlsafe(32)
                changed = True
                _tokens_generated = True
        cfg["port"] = int(cfg["port"])
        if changed:
            common.save_json(CONFIG_FILE, cfg, private=True)
        _config = cfg
        return _config


# ==========================================
# БАЗА ДАНИХ
# ==========================================
_init_lock = threading.Lock()
_db_ready = False


def init_db():
    global _db_ready
    with _init_lock:
        if _db_ready:
            return
        conn = sqlite3.connect(DB_FILE, timeout=10)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS system_metrics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT, hostname TEXT, cpu_percent REAL, cpu_temp REAL, mb_temp REAL,
                    ram_percent REAL, disk_percent REAL, net_sent_kbps REAL, net_recv_kbps REAL,
                    net_total_sent_mb REAL, net_total_recv_mb REAL, gpu_info TEXT, top_processes TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS server_settings (
                    hostname TEXT PRIMARY KEY, alias TEXT, os_type TEXT, is_hidden INTEGER DEFAULT 0
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS hosts (
                    hostname TEXT PRIMARY KEY, last_seen TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT, action TEXT, hostname TEXT, detail TEXT, client TEXT
                )
            """)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(system_metrics)")}
            for name in ("disk_read_mbps", "disk_write_mbps"):
                if name not in cols:
                    conn.execute(f"ALTER TABLE system_metrics ADD COLUMN {name} REAL DEFAULT 0.0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_metrics_host_id ON system_metrics(hostname, id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_metrics_ts ON system_metrics(timestamp)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_metrics_host_ts ON system_metrics(hostname, timestamp)")
            # Для баз, створених старою версією: заповнюємо таблицю хостів
            conn.execute("""
                INSERT OR IGNORE INTO hosts (hostname, last_seen)
                SELECT hostname, MAX(timestamp) FROM system_metrics GROUP BY hostname
            """)
            conn.commit()
        finally:
            conn.close()
        _db_ready = True


@contextmanager
def db():
    init_db()
    conn = sqlite3.connect(DB_FILE, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA synchronous=NORMAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def audit(action, hostname, detail, request: Optional[Request] = None):
    client = request.client.host if request is not None and request.client else ""
    actor = request.headers.get("x-actor", "").strip()[:64] if request is not None else ""
    if actor:
        client = f"{client} ({actor})"
    now = datetime.datetime.now().strftime(TS_FORMAT)
    try:
        with db() as conn:
            conn.execute(
                "INSERT INTO audit_log (timestamp, action, hostname, detail, client) VALUES (?, ?, ?, ?, ?)",
                (now, action, hostname, detail, client),
            )
    except sqlite3.Error:
        log.exception("Не вдалося записати audit_log")
    log.info("AUDIT %s host=%s %s client=%s", action, hostname, detail, client)


def purge_old_data():
    days = max(1, int(get_config().get("retention_days", 7)))
    cutoff = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime(TS_FORMAT)
    with db() as conn:
        n = conn.execute("DELETE FROM system_metrics WHERE timestamp < ?", (cutoff,)).rowcount
        conn.execute("DELETE FROM hosts WHERE last_seen < ?", (cutoff,))
        conn.execute("DELETE FROM audit_log WHERE timestamp < ?", (
            (datetime.datetime.now() - datetime.timedelta(days=max(days, 30))).strftime(TS_FORMAT),))
    if n:
        log.info("Очищення: видалено %d старих записів метрик", n)


def _retention_loop():
    while True:
        try:
            purge_old_data()
        except Exception:
            log.exception("Помилка очищення старих даних")
        time.sleep(3600)


# ==========================================
# АВТОРИЗАЦІЯ
# ==========================================
def _extract_token(authorization: Optional[str], x_api_key: Optional[str]) -> str:
    if x_api_key:
        return x_api_key.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _token_ok(given: str, expected: str) -> bool:
    return bool(given) and bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


def require_agent(authorization: Optional[str] = Header(None), x_api_key: Optional[str] = Header(None)):
    if not _token_ok(_extract_token(authorization, x_api_key), get_config()["agent_token"]):
        raise HTTPException(status_code=401, detail="Невірний або відсутній agent token",
                            headers={"WWW-Authenticate": "Bearer"})


def require_admin(authorization: Optional[str] = Header(None), x_api_key: Optional[str] = Header(None)):
    if not _token_ok(_extract_token(authorization, x_api_key), get_config()["admin_token"]):
        raise HTTPException(status_code=401, detail="Невірний або відсутній admin token",
                            headers={"WWW-Authenticate": "Bearer"})


# ==========================================
# МОДЕЛІ
# ==========================================
class MetricData(BaseModel):
    hostname: str = Field(..., min_length=1, max_length=255)
    cpu_percent: float = Field(..., ge=0, le=100)
    cpu_temp: Optional[float] = None
    mb_temp: Optional[float] = None
    ram_percent: float = Field(..., ge=0, le=100)
    disk_percent: float = Field(..., ge=0, le=100)
    net_sent_kbps: float = Field(0.0, ge=0)
    net_recv_kbps: float = Field(0.0, ge=0)
    net_total_sent_mb: float = Field(0.0, ge=0)
    net_total_recv_mb: float = Field(0.0, ge=0)
    disk_read_mbps: float = Field(0.0, ge=0)
    disk_write_mbps: float = Field(0.0, ge=0)
    gpu_info: List[Dict[str, Any]] = []
    top_processes: List[Dict[str, Any]] = []


class ServerSettingUpdate(BaseModel):
    hostname: str = Field(..., min_length=1, max_length=255)
    alias: Optional[str] = Field(None, max_length=100)
    os_type: Literal["Unknown", "Windows", "Linux", "Docker", "MacOS"] = "Unknown"
    is_hidden: int = Field(0, ge=0, le=1)


def host_param():
    return Path(..., min_length=1, max_length=255)

app = FastAPI(title="SysMonitor")


@app.get("/health")
def health():
    return {"status": "ok"}


# ==========================================
# НАЛАШТУВАННЯ СЕРВЕРІВ
# ==========================================
@app.get("/api/settings", dependencies=[Depends(require_admin)])
def get_settings():
    with db() as conn:
        rows = conn.execute("SELECT * FROM server_settings").fetchall()
    return {row["hostname"]: dict(row) for row in rows}


@app.post("/api/settings", dependencies=[Depends(require_admin)])
def update_settings(setting: ServerSettingUpdate, request: Request):
    with db() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO server_settings (hostname, alias, os_type, is_hidden) VALUES (?, ?, ?, ?)",
            (setting.hostname, setting.alias, setting.os_type, setting.is_hidden),
        )
    audit("settings", setting.hostname,
          f"alias={setting.alias!r} os={setting.os_type} hidden={setting.is_hidden}", request)
    return {"status": "success"}


@app.delete("/api/server/{hostname}", dependencies=[Depends(require_admin)])
def delete_server(request: Request, hostname: str = host_param()):
    with db() as conn:
        conn.execute("DELETE FROM system_metrics WHERE hostname = ?", (hostname,))
        conn.execute("DELETE FROM server_settings WHERE hostname = ?", (hostname,))
        conn.execute("DELETE FROM hosts WHERE hostname = ?", (hostname,))
    with _cmd_lock:
        _pending.pop(hostname, None)
    audit("delete_server", hostname, "історію та налаштування видалено", request)
    return {"status": "success"}


# ==========================================
# ЧЕРГА КОМАНД ДЛЯ АГЕНТІВ (з терміном дії)
# ==========================================
_cmd_lock = threading.Lock()
_pending: Dict[str, Dict[str, list]] = {}


def _push_command(hostname: str, kind: str, payload: dict):
    with _cmd_lock:
        bucket = _pending.setdefault(hostname, {"kill_pids": [], "sys_actions": []})
        if len(bucket[kind]) >= MAX_PENDING_PER_HOST:
            raise HTTPException(status_code=429, detail="Забагато невиконаних команд для цього хоста")
        bucket[kind].append({**payload, "id": secrets.token_hex(4), "created": time.time()})


def _pop_commands(hostname: str) -> dict:
    ttl = float(get_config().get("command_ttl_sec", 60))
    now = time.time()
    with _cmd_lock:
        bucket = _pending.pop(hostname, None)
    if not bucket:
        return {"kill_pids": [], "sys_actions": []}

    def fresh(items):
        return [c for c in items if now - c["created"] <= ttl]

    return {
        "kill_pids": [c["pid"] for c in fresh(bucket["kill_pids"])],
        "sys_actions": [{"id": c["id"], "action": c["action"]} for c in fresh(bucket["sys_actions"])],
    }


def _host_exists(hostname: str) -> bool:
    with db() as conn:
        return conn.execute("SELECT 1 FROM hosts WHERE hostname = ?", (hostname,)).fetchone() is not None


@app.post("/api/kill/{hostname}/{pid}", dependencies=[Depends(require_admin)])
def add_kill_task(request: Request, hostname: str = host_param(), pid: int = Path(..., ge=1)):
    if not _host_exists(hostname):
        raise HTTPException(status_code=404, detail="Невідомий хост")
    _push_command(hostname, "kill_pids", {"pid": pid})
    audit("kill", hostname, f"pid={pid}", request)
    return {"status": "success"}


@app.post("/api/sysaction/{hostname}/{action}", dependencies=[Depends(require_admin)])
def add_sys_action(request: Request, hostname: str = host_param(),
                   action: Literal["reboot", "shutdown"] = Path(...)):
    if not _host_exists(hostname):
        raise HTTPException(status_code=404, detail="Невідомий хост")
    _push_command(hostname, "sys_actions", {"action": action})
    audit("sysaction", hostname, action, request)
    return {"status": "success"}


# ==========================================
# МЕТРИКИ
# ==========================================
@app.post("/api/metrics", dependencies=[Depends(require_agent)])
def receive_metrics(data: MetricData):
    now = datetime.datetime.now().strftime(TS_FORMAT)
    with db() as conn:
        conn.execute("""
            INSERT INTO system_metrics (timestamp, hostname, cpu_percent, cpu_temp, mb_temp, ram_percent, disk_percent,
                net_sent_kbps, net_recv_kbps, net_total_sent_mb, net_total_recv_mb,
                disk_read_mbps, disk_write_mbps, gpu_info, top_processes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (now, data.hostname, data.cpu_percent, data.cpu_temp, data.mb_temp, data.ram_percent, data.disk_percent,
              data.net_sent_kbps, data.net_recv_kbps, data.net_total_sent_mb, data.net_total_recv_mb,
              data.disk_read_mbps, data.disk_write_mbps, json.dumps(data.gpu_info), json.dumps(data.top_processes)))
        conn.execute("INSERT OR REPLACE INTO hosts (hostname, last_seen) VALUES (?, ?)", (data.hostname, now))
    return {"status": "success", "commands": _pop_commands(data.hostname)}


def _loads(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


def _row_to_dict(row, now):
    item = dict(row)
    item["top_processes"] = _loads(item.get("top_processes"), [])
    item["gpu_info"] = _loads(item.get("gpu_info"), [])
    try:
        age = (now - datetime.datetime.strptime(item["timestamp"], TS_FORMAT)).total_seconds()
        item["age_seconds"] = max(0.0, age)
    except (TypeError, ValueError):
        item["age_seconds"] = None
    return item


HISTORY_COLUMNS = ("cpu_percent", "cpu_temp", "mb_temp", "ram_percent", "disk_percent", "net_sent_kbps",
                   "net_recv_kbps", "net_total_sent_mb", "net_total_recv_mb", "disk_read_mbps", "disk_write_mbps")


def _history(conn, hostname, minutes, max_points, now):
    """Історія хоста за останні `minutes` хвилин. Якщо точок занадто багато — усереднюється по часових
    інтервалах (пробіли в даних лишаються пробілами, без вигаданих значень)."""
    cutoff = (now - datetime.timedelta(minutes=minutes)).strftime(TS_FORMAT)
    bucket_sec = math.ceil(minutes * 60 / max_points)
    if bucket_sec <= 6:  # поблизу інтервалу агента — віддаємо сирі рядки
        rows = conn.execute(
            "SELECT * FROM system_metrics WHERE hostname = ? AND timestamp >= ? ORDER BY id ASC LIMIT 5000",
            (hostname, cutoff)).fetchall()
        return [_row_to_dict(r, now) for r in rows]
    avgs = ", ".join(f"AVG({c}) AS {c}" for c in HISTORY_COLUMNS)
    rows = conn.execute(
        f"SELECT MAX(timestamp) AS timestamp, hostname, {avgs} FROM system_metrics "
        "WHERE hostname = ? AND timestamp >= ? "
        "GROUP BY CAST(strftime('%s', timestamp) AS INTEGER) / ? ORDER BY MAX(id) ASC",
        (hostname, cutoff, bucket_sec)).fetchall()
    result = []
    for r in rows:
        item = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in dict(r).items()}
        item["top_processes"], item["gpu_info"] = [], []
        try:
            age = (now - datetime.datetime.strptime(item["timestamp"], TS_FORMAT)).total_seconds()
            item["age_seconds"] = max(0.0, age)
        except (TypeError, ValueError):
            item["age_seconds"] = None
        result.append(item)
    return result


@app.get("/api/metrics", dependencies=[Depends(require_admin)])
def get_metrics(hostname: Optional[str] = Query(None, max_length=255),
                limit: int = Query(300, ge=1, le=5000),
                since_minutes: Optional[int] = Query(None, ge=1, le=10080)):
    """Без since_minutes: останні `limit` записів для кожного хоста (або тільки для `hostname`), від старих до нових.
    З since_minutes (потрібен hostname): історія за часове вікно, не більше `limit` точок.
    Поле age_seconds — скільки секунд тому надійшов запис (за годинником сервера)."""
    now = datetime.datetime.now()
    result = []
    with db() as conn:
        if since_minutes and hostname:
            return _history(conn, hostname, since_minutes, max(limit, 50), now)
        if hostname:
            hosts = [hostname]
        else:
            hosts = [r["hostname"] for r in conn.execute("SELECT hostname FROM hosts")]
        for h in hosts:
            rows = conn.execute(
                "SELECT * FROM system_metrics WHERE hostname = ? ORDER BY id DESC LIMIT ?", (h, limit)
            ).fetchall()
            result.extend(_row_to_dict(r, now) for r in reversed(rows))
    return result


@app.get("/api/audit", dependencies=[Depends(require_admin)])
def get_audit(limit: int = Query(50, ge=1, le=500)):
    with db() as conn:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


class AuditEvent(BaseModel):
    action: Literal["login", "login_failed", "logout", "user_add", "user_delete", "user_update"]
    detail: str = Field("", max_length=200)


@app.post("/api/audit", dependencies=[Depends(require_admin)])
def post_audit(event: AuditEvent, request: Request):
    """Події дашборду (входи, зміни користувачів). Користувач передається у заголовку X-Actor."""
    audit(event.action, "", event.detail, request)
    return {"status": "success"}


# ==========================================
# ЗАПУСК
# ==========================================
def main():
    multiprocessing.freeze_support()  # необхідно для Windows .exe
    setup_logging()
    try:
        cfg = get_config()
        init_db()
        purge_old_data()
        threading.Thread(target=_retention_loop, daemon=True).start()

        ssl_kwargs = {}
        if cfg.get("ssl_certfile") and cfg.get("ssl_keyfile"):
            ssl_kwargs = {"ssl_certfile": cfg["ssl_certfile"], "ssl_keyfile": cfg["ssl_keyfile"]}
        scheme = "https" if ssl_kwargs else "http"
        host, port = cfg["host"], cfg["port"]

        log.info("Сервер стартує на %s://%s:%s", scheme, host, port)
        log.info("Агенти: %s://<адреса>:%s/api/metrics (agent_token)", scheme, port)
        log.info("Дашборд: %s://<адреса>:%s/api (admin_token)", scheme, port)
        log.info("Токени зберігаються у файлі: %s", CONFIG_FILE)
        if _tokens_generated:
            log.info("Згенеровано нові токени:")
            log.info("  agent_token = %s", cfg["agent_token"])
            log.info("  admin_token = %s", cfg["admin_token"])
        if not ssl_kwargs and host not in ("127.0.0.1", "localhost"):
            log.warning("Працює без HTTPS: токени передаються відкритим текстом. "
                        "Задайте ssl_certfile/ssl_keyfile або використайте reverse proxy.")

        uvicorn.run(app, host=host, port=port, log_config=None, **ssl_kwargs)
    except Exception:
        log.exception("Критична помилка при запуску сервера")
        if common.interactive_available():
            traceback.print_exc()
            input("\nНатисніть Enter, щоб закрити вікно...")


if __name__ == "__main__":
    main()
