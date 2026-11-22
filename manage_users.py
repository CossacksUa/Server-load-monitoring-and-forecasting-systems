"""Керування користувачами дашборду з командного рядка.

  python manage_users.py list
  python manage_users.py add <логін> [--role admin|viewer]
  python manage_users.py passwd <логін>
  python manage_users.py role <логін> <admin|viewer>
  python manage_users.py delete <логін>
"""
import argparse
import getpass
import sys

import auth


def ask_password(confirm=True):
    pw = getpass.getpass(f"Пароль (мін. {auth.MIN_PASSWORD_LEN} символів): ")
    if confirm and getpass.getpass("Повторіть пароль: ") != pw:
        raise ValueError("Паролі не збігаються")
    return pw


def main():
    parser = argparse.ArgumentParser(description="Користувачі дашборду SysMonitor")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p = sub.add_parser("add"); p.add_argument("username"); p.add_argument("--role", choices=auth.ROLES, default="viewer")
    p = sub.add_parser("passwd"); p.add_argument("username")
    p = sub.add_parser("role"); p.add_argument("username"); p.add_argument("role", choices=auth.ROLES)
    p = sub.add_parser("delete"); p.add_argument("username")
    args = parser.parse_args()

    try:
        if args.cmd == "list":
            users = auth.load_users()
            if not users:
                print("Користувачів немає.")
            for name in sorted(users):
                print(f"{name:32} {users[name].get('role')}")
        elif args.cmd == "add":
            auth.add_user(args.username, ask_password(), args.role)
            print(f"Користувача '{args.username}' ({args.role}) створено.")
        elif args.cmd == "passwd":
            auth.set_password(args.username, ask_password())
            print("Пароль змінено.")
        elif args.cmd == "role":
            auth.set_role(args.username, args.role)
            print("Роль змінено.")
        elif args.cmd == "delete":
            auth.delete_user(args.username)
            print("Користувача видалено.")
    except ValueError as e:
        print(f"Помилка: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
