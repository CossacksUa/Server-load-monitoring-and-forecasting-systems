"""Запуск дашборду SysMonitor (Streamlit)."""
import os
import sys

import auth
import common

CONFIG_FILE = os.path.join(common.app_dir(), "dashboard_config.json")
DEFAULT_API_URL = "http://127.0.0.1:8000/api"
DEFAULT_LISTEN = "0.0.0.0"
DEFAULT_PORT = 8501


def init_config():
    """Створює/доповнює dashboard_config.json. Токен можна ввести тут або пізніше у самому дашборді."""
    cfg = common.load_json(CONFIG_FILE, None)
    changed = not isinstance(cfg, dict)
    cfg = {} if changed else dict(cfg)

    if common.interactive_available():
        if not cfg.get("api_url"):
            print("\n" + "=" * 55)
            print("ПЕРШИЙ ЗАПУСК ПАНЕЛІ КЕРУВАННЯ (DASHBOARD)")
            print("=" * 55)
            cfg["api_url"] = common.prompt_with_timeout(
                "Адреса сервера (напр. 192.168.1.10:8000)", DEFAULT_API_URL, timeout=60)
            changed = True
        if not cfg.get("api_token"):
            print("Токен адміністратора (admin_token) знайдіть у server_config.json на сервері.")
            cfg["api_token"] = common.prompt_with_timeout("Admin token", "", timeout=120, secret=True)
            changed = True

    cfg.setdefault("api_url", DEFAULT_API_URL)
    cfg.setdefault("api_token", "")
    cfg.setdefault("verify_tls", True)
    cfg.setdefault("offline_threshold_sec", 30)
    cfg.setdefault("listen_address", DEFAULT_LISTEN)   # 127.0.0.1 — тільки цей комп'ютер
    cfg.setdefault("listen_port", DEFAULT_PORT)
    cfg.setdefault("ssl_certfile", "")                 # HTTPS для самого дашборду
    cfg.setdefault("ssl_keyfile", "")
    cfg.setdefault("session_max_hours", 12)
    try:
        cfg["api_url"] = common.normalize_url(cfg["api_url"], "/api")
    except ValueError:
        cfg["api_url"] = DEFAULT_API_URL
    if changed:
        try:
            common.save_json(CONFIG_FILE, cfg, private=True)
        except OSError:
            pass
    return cfg


def main():
    cfg = init_config()
    message = auth.bootstrap_admin()
    if message:
        print("[+] " + message)

    os.environ["SYSMONITOR_DASH_CONFIG"] = CONFIG_FILE
    print("\n[+] Запуск графічного інтерфейсу... Зачекайте 5-10 секунд!")

    # Визначаємо точний шлях до dashboard.py (у зібраному .exe він лежить у _MEIPASS)
    if getattr(sys, "frozen", False):
        script_path = os.path.join(sys._MEIPASS, "dashboard.py")
    else:
        script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.py")

    args = [
        "streamlit", "run", script_path,
        "--global.developmentMode=false",
        "--server.headless=false",
        f"--server.address={cfg['listen_address']}",
        f"--server.port={int(cfg['listen_port'])}",
        "--browser.gatherUsageStats=false",
        "--client.toolbarMode=viewer",       # прибирає службове меню розробника
    ]
    if cfg.get("ssl_certfile") and cfg.get("ssl_keyfile"):
        args += [f"--server.sslCertFile={cfg['ssl_certfile']}", f"--server.sslKeyFile={cfg['ssl_keyfile']}"]
    else:
        print("[!] Дашборд працює без HTTPS: логін і пароль передаються відкритим текстом.")
        print("    Задайте ssl_certfile/ssl_keyfile у dashboard_config.json або поставте reverse proxy.")

    import streamlit.web.cli as stcli
    sys.argv = args
    sys.exit(stcli.main())


if __name__ == "__main__":
    main()
