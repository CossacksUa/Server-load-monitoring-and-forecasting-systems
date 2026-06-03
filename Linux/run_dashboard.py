import os
import sys
import time
import platform
import json
import streamlit.web.cli as stcli

CONFIG_FILE = "dashboard_config.json"
DEFAULT_API_URL = "http://127.0.0.1:8000/api"

def format_dashboard_url(raw_url):
    url = raw_url.strip().rstrip('/')
    if not url.startswith("http"): url = f"http://{url}"
    if ":" not in url.split("://")[1]: url = f"{url}:8000"
    if url.endswith("/api/metrics"): url = url.replace("/api/metrics", "/api")
    elif not url.endswith("/api"): url = f"{url}/api"
    return url

def get_url_with_timeout(timeout=60):
    print("\n" + "="*55)
    print("🚀 ПЕРШИЙ ЗАПУСК ПАНЕЛІ КЕРУВАННЯ (DASHBOARD)")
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
                    try: user_input += char.decode('utf-8')
                    except: pass
            time.sleep(0.05)
    else:
        return DEFAULT_API_URL

def init_config():
    if not os.path.exists(CONFIG_FILE):
        url = get_url_with_timeout(60)
        url = format_dashboard_url(url)
        try:
            with open(CONFIG_FILE, "w", encoding="utf-8") as f:
                json.dump({"api_url": url}, f, indent=4)
        except: pass

def main():
    init_config()
    print("\n[+] Запуск графічного інтерфейсу... Зачекайте 5-10 секунд!")
    
    # Визначаємо точний шлях до dashboard.py у розпакованій папці
    if getattr(sys, 'frozen', False):
        script_path = os.path.join(sys._MEIPASS, "dashboard.py")
    else:
        script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.py")
        
    # Бронебійний запуск
    sys.argv = ["streamlit", "run", script_path, "--global.developmentMode=false", "--server.headless=false"]
    sys.exit(stcli.main())

if __name__ == "__main__":
    main()