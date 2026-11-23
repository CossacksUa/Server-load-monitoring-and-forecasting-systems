# SysMonitor

Моніторинг навантаження серверів (Windows і Linux): агенти збирають метрики → сервер (FastAPI + SQLite) → дашборд (Streamlit).

## Компоненти

| Файл | Призначення |
|---|---|
| `server.py` | API-сервер, база `metrics.db`, черга команд для агентів |
| `agent.py` | Агент на кожному контрольованому вузлі (Windows / Linux) |
| `run_dashboard.py` + `dashboard.py` | Веб-панель |
| `common.py` | Спільні функції (конфіги, введення, нормалізація адрес) |

## Встановлення

```
pip install -r requirements.txt
```

## Запуск

1. **Сервер:** `python server.py`. При першому запуску генеруються два токени й записуються в `server_config.json`:
   - `agent_token` — для агентів (може лише надсилати метрики);
   - `admin_token` — для дашборду (читання й керування).
2. **Агент** (на кожному вузлі): один раз `python agent.py` у консолі — введіть адресу сервера та `agent_token`. Далі можна запускати у фоні через `start_agent.vbs` (Windows) або systemd (Linux).
3. **Дашборд:** `python run_dashboard.py`. Адресу та `admin_token` можна ввести в консолі або у формі на самій сторінці. При першому запуску буде запропоновано створити **першого адміністратора дашборду** (логін і пароль від 8 символів). Далі дашборд відкривається за `http://<IP цього комп'ютера>:8501`, вхід — за логіном і паролем.

Конфіги (`config.json`, `server_config.json`, `dashboard_config.json`) лежать поруч із програмами. Логи: `agent.log`, `server.log`.

## Користувачі дашборду

Дашборд доступний усім у мережі, але тільки після входу. Є дві ролі:

- `admin` — повний доступ: kill, reboot/shutdown, налаштування серверів, видалення даних, користувачі, журнал дій;
- `viewer` — лише перегляд графіків і стану серверів.

Керування: у дашборді (адмін → **Користувачі**) або з консолі:

```
python manage_users.py list
python manage_users.py add ivan --role viewer
python manage_users.py passwd ivan
python manage_users.py role ivan admin
python manage_users.py delete ivan
```

Паролі зберігаються лише як хеші PBKDF2-SHA256 у `dashboard_users.json`. Після 5 невдалих спроб логін блокується на 60 с. Сесія діє `session_max_hours` годин (12). Входи, невдалі спроби й дії користувачів потрапляють у журнал сервера з іменем користувача.

Налаштування в `dashboard_config.json`: `listen_address` (`127.0.0.1` — доступ тільки з цього ПК), `listen_port`, `ssl_certfile` / `ssl_keyfile` (HTTPS), `session_max_hours`.

**Увімкніть HTTPS** (`ssl_certfile` і `ssl_keyfile`), якщо дашборд відкритий не лише у довіреній локальній мережі: без нього логіни й паролі передаються відкритим текстом.

## Налаштування сервера (`server_config.json`)

- `host`, `port` — де слухати (за замовчуванням `0.0.0.0:8000`);
- `retention_days` — скільки днів зберігати метрики (7);
- `command_ttl_sec` — час дії команд kill/reboot/shutdown (60 с);
- `ssl_certfile`, `ssl_keyfile` — шляхи до сертифіката для HTTPS. **Без HTTPS токени ходять мережею відкритим текстом** — у недовіреній мережі увімкніть HTTPS (або поставте reverse proxy: Caddy/nginx). Тоді в агентах і дашборді вказуйте `https://...`.

## Керування з Linux без пароля

Агент не отримує пароль sudo. Для reboot/shutdown на Linux або запускайте агента від root (systemd-сервіс), або дозвольте тільки ці команди окремому користувачеві. Шляхи перевірте через `command -v shutdown`:

```
# /etc/sudoers.d/sysmonitor
sysmonitor ALL=(root) NOPASSWD: /usr/sbin/shutdown
```

## Температури на Windows

Запустіть `LibreHardwareMonitor` від імені адміністратора з увімкненим *Options → Remote Web Server* (порт 8085). Якщо датчика материнської плати немає, у дашборді буде N/A.

## Збірка .exe

```
pyinstaller SysMonitorServer.spec
pyinstaller SysMonitorAgent.spec
pyinstaller SysMonitorDashboard.spec
```

## Безпека — коротко

- Усі запити до API (крім `/health`) вимагають токен.
- Дашборд вимагає вхід; ролі admin/viewer перевіряються на кожну дію.
- Команди керування діють лише обмежений час і записуються в журнал дій (`/api/audit`, також у дашборді: Управління серверами → Журнал дій).
- Агент не завершує системні PID (≤4 на Windows, 1 на Linux) і власний процес.
