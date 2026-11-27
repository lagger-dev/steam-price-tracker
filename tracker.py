import argparse
import html
import json
import sys
import time
from pathlib import Path

import requests

BASE = Path(__file__).parent
CONFIG_FILE = BASE / "config.json"
DATA_FILE = BASE / "games.json"

SEARCH_URL = "https://store.steampowered.com/api/storesearch/"
DETAILS_URL = "https://store.steampowered.com/api/appdetails"


def load_json(path, default):
    if not path.exists():
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_config():
    cfg = load_json(CONFIG_FILE, None)
    if cfg is None:
        sys.exit("Не нашёл config.json. Скопируй config.example.json в config.json и заполни.")
    return cfg


def search(name, country):
    r = requests.get(
        SEARCH_URL,
        params={"term": name, "l": "russian", "cc": country},
        timeout=15,
    )
    r.raise_for_status()
    return r.json().get("items", [])[:5]


def get_price(appid, country):
    r = requests.get(
        DETAILS_URL,
        params={"appids": appid, "cc": country, "filters": "price_overview"},
        timeout=15,
    )
    r.raise_for_status()
    info = r.json().get(str(appid), {})
    if not info.get("success"):
        return None
    data = info.get("data")
    if not isinstance(data, dict):
        return None
    return data.get("price_overview")


def send_telegram(cfg, text):
    url = f"https://api.telegram.org/bot{cfg['token']}/sendMessage"
    try:
        r = requests.post(
            url,
            data={"chat_id": cfg["chat_id"], "text": text, "parse_mode": "HTML"},
            timeout=15,
        )
        if not r.ok:
            print(f"[!] Telegram ответил ошибкой: {r.text}")
            return False
        return True
    except requests.RequestException as e:
        print(f"[!] Не получилось отправить в Telegram: {e}")
        return False


def cmd_add(args, cfg):
    items = search(args.name, cfg.get("country", "ru"))
    if not items:
        print("Ничего не нашёл, попробуй другое название")
        return

    for i, item in enumerate(items, 1):
        print(f"{i}. {item['name']} (id {item['id']})")

    choice = input("Номер игры (Enter чтобы отменить): ").strip()
    if not choice.isdigit() or not 1 <= int(choice) <= len(items):
        print("Отменено")
        return

    item = items[int(choice) - 1]
    games = load_json(DATA_FILE, [])
    if any(g["id"] == item["id"] for g in games):
        print("Эта игра уже в списке")
        return

    games.append(
        {
            "id": item["id"],
            "name": item["name"],
            "target": args.target,
            "min_discount": args.min_discount,
            "notified_price": None,
        }
    )
    save_json(DATA_FILE, games)
    print(f"Добавлено: {item['name']}")


def cmd_list(cfg):
    games = load_json(DATA_FILE, [])
    if not games:
        print("Список пуст. Добавь игру: python tracker.py add \"Hades\"")
        return
    for g in games:
        extra = []
        if g.get("target"):
            extra.append(f"цель: {g['target']}")
        if g.get("min_discount"):
            extra.append(f"скидка от {g['min_discount']}%")
        print(f"{g['id']:>8}  {g['name']}  {'(' + ', '.join(extra) + ')' if extra else ''}")


def cmd_rm(args):
    games = load_json(DATA_FILE, [])
    left = [g for g in games if g["id"] != args.id]
    if len(left) == len(games):
        print("Такого id нет в списке")
        return
    save_json(DATA_FILE, left)
    print("Удалено")


def check_all(cfg):
    games = load_json(DATA_FILE, [])
    if not games:
        print("Список пуст, следить не за чем")
        return

    country = cfg.get("country", "ru")
    default_min = cfg.get("min_discount", 20)

    for g in games:
        try:
            p = get_price(g["id"], country)
        except requests.RequestException as e:
            print(f"[!] {g['name']}: ошибка сети ({e})")
            continue

        if p is None:
            print(f"[-] {g['name']}: цены нет (бесплатная или недоступна в регионе)")
            continue

        final = p["final"] / 100
        discount = p["discount_percent"]
        price_text = p.get("final_formatted", str(final))
        old_text = p.get("initial_formatted") or price_text
        print(f"[ok] {g['name']}: {price_text} (скидка {discount}%)")

        min_discount = g.get("min_discount") or default_min
        by_discount = discount > 0 and discount >= min_discount
        by_target = bool(g.get("target")) and final <= g["target"]

        if by_discount or by_target:
            if g.get("notified_price") != final:
                name = html.escape(g["name"])
                link = f"https://store.steampowered.com/app/{g['id']}"
                text = f"<b>{name}</b>\n"
                if discount > 0:
                    text += f"Скидка {discount}%: <s>{old_text}</s> → <b>{price_text}</b>\n"
                else:
                    text += f"Цена упала до <b>{price_text}</b>\n"
                text += link
                if send_telegram(cfg, text):
                    g["notified_price"] = final
        else:
            g["notified_price"] = None

        time.sleep(1)

    save_json(DATA_FILE, games)


def cmd_run(cfg):
    minutes = cfg.get("interval_minutes", 60)
    print(f"Слежу за ценами, проверка каждые {minutes} мин. Ctrl+C чтобы остановить.")
    try:
        while True:
            check_all(cfg)
            time.sleep(minutes * 60)
    except KeyboardInterrupt:
        print("\nОстановлено")


def main():
    parser = argparse.ArgumentParser(description="Следит за ценами в Steam и пишет в Telegram")
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add", help="найти игру и добавить в список")
    p_add.add_argument("name", help="название игры")
    p_add.add_argument("--target", type=float, help="уведомить, когда цена станет не больше этой")
    p_add.add_argument("--min-discount", type=int, help="уведомить при скидке от N процентов")

    sub.add_parser("list", help="показать список игр")

    p_rm = sub.add_parser("rm", help="удалить игру по id")
    p_rm.add_argument("id", type=int)

    sub.add_parser("check", help="проверить цены один раз")
    sub.add_parser("run", help="проверять постоянно, раз в N минут")
    sub.add_parser("test", help="отправить тестовое сообщение в Telegram")

    args = parser.parse_args()
    cfg = load_config()

    if args.command == "add":
        cmd_add(args, cfg)
    elif args.command == "list":
        cmd_list(cfg)
    elif args.command == "rm":
        cmd_rm(args)
    elif args.command == "check":
        check_all(cfg)
    elif args.command == "run":
        cmd_run(cfg)
    elif args.command == "test":
        ok = send_telegram(cfg, "Steam Price Tracker на связи ✅")
        print("Отправлено" if ok else "Не отправилось, смотри ошибку выше")


if __name__ == "__main__":
    main()
