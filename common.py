"""Спільні допоміжні функції для agent.py, server.py, run_dashboard.py та dashboard.py."""
import json
import os
import sys
import time
from urllib.parse import urlsplit

IS_WINDOWS = os.name == "nt"


def app_dir():
    """Папка, де лежить програма (поруч з .exe або зі скриптом)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def load_json(path, default=None):
    """Читає JSON; якщо файлу немає або він пошкоджений — повертає default."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data, private=False):
    """Атомарно записує JSON. private=True обмежує права (для файлів з токенами)."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
    if private and not IS_WINDOWS:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    os.replace(tmp, path)


def interactive_available():
    """True, якщо є консоль, де можна запитати щось у користувача."""
    try:
        return sys.stdin is not None and sys.stdout is not None and sys.stdin.isatty()
    except (AttributeError, ValueError):
        return False


def prompt_with_timeout(label, default="", timeout=60, secret=False):
    """Питає значення у консолі. Якщо за `timeout` секунд нічого не введено — повертає default."""
    if not interactive_available():
        return default

    shown = f" [{default}]" if default and not secret else ""
    sys.stdout.write(f"{label}{shown}: ")
    sys.stdout.flush()

    if IS_WINDOWS:
        import msvcrt
        buf = []
        start = time.time()
        while time.time() - start < timeout:
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\r", "\n"):
                    sys.stdout.write("\n")
                    value = "".join(buf).strip()
                    return value or default
                if ch == "\x03":
                    raise KeyboardInterrupt
                if ch == "\x08":
                    if buf:
                        buf.pop()
                        sys.stdout.write("\b \b")
                        sys.stdout.flush()
                elif ch in ("\x00", "\xe0"):
                    msvcrt.getwch()  # службова клавіша (стрілки тощо) — пропускаємо
                else:
                    buf.append(ch)
                    sys.stdout.write("*" if secret else ch)
                    sys.stdout.flush()
            time.sleep(0.02)
        sys.stdout.write("\n")
        return default

    # Linux / macOS
    if secret:
        import getpass
        return getpass.getpass("").strip() or default
    import select
    ready, _, _ = select.select([sys.stdin], [], [], timeout)
    if ready:
        return sys.stdin.readline().strip() or default
    sys.stdout.write("\n")
    return default


def normalize_url(raw, path, default_port=8000):
    """
    Приводить адресу до вигляду scheme://host[:port]<prefix><path>.
    Приклади: "192.168.1.10" -> "http://192.168.1.10:8000<path>",
              "https://mon.example.com/api" -> "https://mon.example.com<path>".
    Піднімає ValueError, якщо адреса некоректна.
    """
    raw = (raw or "").strip()
    if not raw:
        raise ValueError("порожня адреса")
    if "://" not in raw:
        raw = "http://" + raw
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("некоректна адреса")
    port = parts.port  # може підняти ValueError
    if port is None and parts.scheme == "http":
        port = default_port
    host = parts.hostname
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc += f":{port}"
    prefix = parts.path.rstrip("/")
    for suffix in ("/api/metrics", "/api"):
        if prefix.endswith(suffix):
            prefix = prefix[: -len(suffix)]
            break
    return f"{parts.scheme}://{netloc}{prefix}{path}"


def parse_host_port(raw, default_host, default_port):
    """Розбирає "host:port", "port" або "host". Піднімає ValueError при некоректному порту."""
    raw = (raw or "").strip()
    if not raw:
        return default_host, default_port
    if raw.isdigit():
        return default_host, int(raw)
    if ":" in raw:
        host, _, port = raw.rpartition(":")
        return host or default_host, int(port)
    return raw, default_port
