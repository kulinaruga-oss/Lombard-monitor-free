import os
import re
import json
import time
import html
from urllib.parse import urljoin, urlparse, parse_qs, urlencode, urlunparse
from collections import deque

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://xn--80aalwqglfe.komissionki.ru"
STATE_FILE = "seen_products.json"
CRAWL_FILE = "crawl_state.json"
BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
CHAT_ID = os.environ["CHAT_ID"].strip()

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; LombardMonitor/1.0)"}
PRODUCT_RE = re.compile(r"-\d+-\d+/?$")
PRICE_RE = re.compile(r"[\d\s\u00a0]+(?:₽|руб\.?|р\.?)(?!\w)", re.I)
CATALOG_PREFIX = "/catalog/"
ROOT_DEPTH = 2  # /catalog/<category>
FAST_ROOTS_PER_RUN = 8
FAST_ROOTS_PINNED = 4
NEW_QUEUE_PAGES = 24
ROTATION_PAGES = 32
NORMAL_MAX_PAGES = 48
BASELINE_MAX_PAGES = 150
NORMAL_TIME_BUDGET = 240
BASELINE_TIME_BUDGET = 900
REQUEST_PAUSE = 0.35

session = requests.Session()
session.headers.update(HEADERS)


def canonical_url(url):
    parsed = urlparse(url)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path.rstrip("/") + "/", "", parsed.query, ""))


def get_page(url):
    last_error = None
    delays = (3, 8, 15, 25)
    for attempt in range(len(delays) + 1):
        try:
            print(f"Загружаем: {url} (попытка {attempt + 1}/{len(delays) + 1})")
            response = session.get(url, timeout=(12, 30))
            response.raise_for_status()
            response.encoding = response.apparent_encoding
            return BeautifulSoup(response.text, "html.parser")
        except requests.RequestException as error:
            last_error = error
            status = getattr(getattr(error, "response", None), "status_code", None)
            print(f"Ошибка загрузки (HTTP {status or 'network'}): {error}")
            if attempt < len(delays):
                time.sleep(delays[attempt])
    raise RuntimeError(f"Не удалось загрузить страницу после {len(delays) + 1} попыток: {last_error}")


def is_catalog_url(url):
    parsed = urlparse(url)
    return parsed.netloc == urlparse(BASE_URL).netloc and parsed.path.startswith(CATALOG_PREFIX)


def is_product_url(url):
    return bool(PRODUCT_RE.search(urlparse(url).path))


def catalog_depth(url):
    parts = [p for p in urlparse(url).path.split("/") if p]
    return len(parts)


def is_deep_page(url):
    query = parse_qs(urlparse(url).query)
    return catalog_depth(url) > ROOT_DEPTH or any(k in query for k in ("page", "paged", "offset"))


def category_links(soup):
    links = set()
    for a in soup.select("a[href]"):
        url = canonical_url(urljoin(BASE_URL, a["href"]).split("#")[0])
        if not is_catalog_url(url) or is_product_url(url):
            continue
        depth = catalog_depth(url)
        if ROOT_DEPTH <= depth <= 5:
            links.add(url)
    return sorted(links)


def pagination_links(soup, current_url):
    """Collect only explicit next-page links inside this catalogue."""
    candidates = []
    for a in soup.select('a[rel="next"][href], a[href]'):
        label = " ".join(a.get_text(" ", strip=True).lower().split())
        rel = " ".join(a.get("rel", [])).lower()
        if "next" not in rel and label not in {"следующая", "далее", "›", "»", "next"}:
            continue
        url = canonical_url(urljoin(current_url, a["href"]))
        if is_catalog_url(url) and not is_product_url(url) and url != canonical_url(current_url):
            candidates.append(url)
    return list(dict.fromkeys(candidates))


def extract_products(soup):
    products = {}
    for a in soup.select("a[href]"):
        url = canonical_url(urljoin(BASE_URL, a["href"]).split("#")[0])
        if not is_product_url(url):
            continue

        card = None
        for parent in a.parents:
            if parent.name not in ("div", "article", "li"):
                continue
            text = parent.get_text(" ", strip=True)
            if PRICE_RE.search(text) and parent.find("img") and len(text) < 1200:
                card = parent
                break
        if card is None:
            continue

        card_text = card.get_text(" ", strip=True)
        price_match = PRICE_RE.search(card_text)
        raw_price = price_match.group().strip() if price_match else "Цена не указана"
        price = format_price(raw_price)

        img = card.find("img")
        image = ""
        if img:
            image = img.get("data-src") or img.get("data-original") or img.get("src") or ""
            if image.startswith("data:"):
                image = img.get("data-src", "")
            if image:
                image = urljoin(BASE_URL, image)

        title = a.get("title") or (img.get("alt", "") if img else "") or a.get_text(" ", strip=True)
        title = clean_title(title)
        if not title:
            title = urlparse(url).path.rstrip("/").split("/")[-1].replace("-", " ")
        products[url] = {"title": title[:220], "price": price, "url": url, "image": image}
    return products


def clean_title(title):
    title = html.unescape(str(title or ""))
    title = re.sub(r"\s+", " ", title).strip()
    title = PRICE_RE.sub("", title)
    title = re.sub(r"\b(?:в кредит|кредит|состояние|новый товар|купить)\b", "", title, flags=re.I)
    title = re.sub(r"[|•·—–-]+$", "", title).strip(" |•·—–-")
    title = re.sub(r"\s+", " ", title).strip()
    return title


def price_number(price):
    digits = re.sub(r"[^\d]", "", str(price or ""))
    return int(digits) if digits else None


def format_price(price):
    number = price_number(price)
    if number is None:
        return "Цена не указана"
    return f"{number:,}".replace(",", " ") + " ₽"


def telegram_send(item, message_type="new"):
    title = html.escape(clean_title(item.get("title"))[:220])
    price = html.escape(format_price(item.get("price")))
    url = html.escape(item["url"], quote=True)

    if message_type == "drop":
        old_price = price_number(item.get("old_price"))
        current_price = price_number(item.get("price"))
        old_formatted = html.escape(format_price(item.get("old_price")))
        savings = old_price - current_price if old_price and current_price else None
        percent = (savings / old_price * 100) if savings and old_price else None
        change_line = f"\n⬇️ Снижение: {html.escape(format_price(savings))}" if savings else ""
        percent_line = f" ({percent:.1f}%)" if percent is not None else ""
        text = (
            "📉 <b>СНИЖЕНИЕ ЦЕНЫ</b>\n\n"
            f"<b>{title}</b>\n"
            f"Было: <s>{old_formatted}</s>\n"
            f"Стало: <b>{price}</b>{change_line}{percent_line}\n\n"
            f'<a href="{url}">Открыть товар</a>'
        )
    else:
        text = (
            "🆕 <b>НОВЫЙ ЛОТ · КРАСНОДАР</b>\n\n"
            f"<b>{title}</b>\n"
            f"💰 <b>{price}</b>\n\n"
            f'<a href="{url}">Открыть товар</a>'
        )

    api = f"https://api.telegram.org/bot{BOT_TOKEN}/"
    if item.get("image"):
        try:
            response = session.post(api + "sendPhoto", data={
                "chat_id": CHAT_ID, "photo": item["image"],
                "caption": text, "parse_mode": "HTML"
            }, timeout=30)
            if response.ok and response.json().get("ok"):
                return True
        except Exception as error:
            print(f"Фото не отправлено, fallback на текст: {error}")

    response = session.post(api + "sendMessage", json={
        "chat_id": CHAT_ID, "text": text, "parse_mode": "HTML",
        "disable_web_page_preview": False
    }, timeout=30)
    response.raise_for_status()
    if not response.json().get("ok"):
        raise RuntimeError(response.text)
    return True


def atomic_save(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def save_state(data):
    atomic_save(STATE_FILE, data)


def load_state():
    if not os.path.exists(STATE_FILE):
        return {}
    with open(STATE_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise RuntimeError("Файл истории имеет неправильный формат!")
    return data


def default_crawl_state():
    return {
        "roots": [], "queue": [], "deep_pages": [], "deep_cursor": 0,
        "baseline_pending": True, "baseline_roots_remaining": [],
        "baseline_deep_remaining": [], "baseline_roots_seen": [],
        "baseline_deep_seen": [], "inflight": [], "root_cursor": 0,
        "updated_at": None,
    }


def load_crawl_state():
    if not os.path.exists(CRAWL_FILE):
        return default_crawl_state()
    with open(CRAWL_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict):
        raise RuntimeError("Файл crawl_state.json повреждён; обход остановлен.")
    state = default_crawl_state()
    state.update(data)
    list_keys = ("roots", "queue", "deep_pages", "baseline_roots_remaining",
                 "baseline_deep_remaining", "baseline_roots_seen",
                 "baseline_deep_seen", "inflight")
    for key in list_keys:
        if not isinstance(state.get(key), list):
            state[key] = []
    return state

def add_unique(target, urls):
    known = set(target)
    for url in urls:
        url = canonical_url(url)
        if url not in known:
            target.append(url)
            known.add(url)


def recover_inflight(state):
    interrupted = list(state.get("inflight") or [])
    for url in interrupted:
        if is_deep_page(url):
            add_unique(state["queue"], [url])
            if state["baseline_pending"]:
                add_unique(state["baseline_deep_remaining"], [url])
        else:
            add_unique(state["queue"], [url])
            if state["baseline_pending"]:
                add_unique(state["baseline_roots_remaining"], [url])
    state["inflight"] = []
    return interrupted


def persist_crawl(state):
    state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    atomic_save(CRAWL_FILE, state)


def update_discovery(state, links):
    roots = [u for u in links if catalog_depth(u) == ROOT_DEPTH and not is_deep_page(u)]
    deep = [u for u in links if is_deep_page(u)]
    add_unique(state["roots"], roots)
    unscanned_deep = [u for u in deep if u not in state["baseline_deep_seen"]]
    add_unique(state["queue"], unscanned_deep)
    add_unique(state["deep_pages"], deep)
    if state["baseline_pending"]:
        add_unique(state["baseline_roots_remaining"],
                   [u for u in roots if u not in state["baseline_roots_seen"]])
        add_unique(state["baseline_deep_remaining"],
                   [u for u in deep if u not in state["baseline_deep_seen"]])


def recover_inflight(state):
    interrupted = list(state.get("inflight") or [])
    for url in interrupted:
        add_unique(state["queue"], [url])
        if state["baseline_pending"]:
            if is_deep_page(url):
                add_unique(state["baseline_deep_remaining"], [url])
            else:
                add_unique(state["baseline_roots_remaining"], [url])
    state["inflight"] = []
    return interrupted

def scan_one(url, old, crawl, baseline_mode, failed_this_run):
    soup = get_page(url)
    found = extract_products(soup)
    links = category_links(soup)
    pages = pagination_links(soup, url)
    if is_deep_page(url):
        add_unique(crawl["baseline_deep_seen"], [url])
        crawl["baseline_deep_remaining"] = [u for u in crawl["baseline_deep_remaining"] if u != url]
    else:
        add_unique(crawl["baseline_roots_seen"], [url])
        crawl["baseline_roots_remaining"] = [u for u in crawl["baseline_roots_remaining"] if u != url]
    # Do not enqueue the page currently being scanned (some catalogues link\n    # their current category/page in the breadcrumb or pager).\n    current = canonical_url(url)\n    update_discovery(crawl, [u for u in links + pages if canonical_url(u) != current])

    sent = errors = 0
    for item_url, item in found.items():
        if item_url in failed_this_run:
            continue
        previous = old.get(item_url)
        kind, candidate = "new", item
        if previous:
            before, current = price_number(previous.get("price")), price_number(item.get("price"))
            if before is not None and current is not None and current < before:
                candidate = dict(item)
                candidate["old_price"] = previous.get("price", "")
                kind = "drop"
            else:
                old[item_url] = item
                continue
        if baseline_mode:
            old[item_url] = item
            continue
        try:
            telegram_send(candidate, kind)
            old[item_url] = item
            save_state(old)
            sent += 1
            print(f"УВЕДОМЛЕНИЕ {sent}: {item['title']} | {item['price']}")
            time.sleep(0.25)
        except Exception as error:
            failed_this_run.add(item_url)
            errors += 1
            print(f"Ошибка Telegram; товар будет повторно обработан: {item['title']} — {error}")

    for item_url, item in found.items():
        if item_url in old:
            previous = old[item_url]
            before, current = price_number(previous.get("price")), price_number(item.get("price"))
            if before is None or current is None or current >= before:
                old[item_url] = item
    save_state(old)
    return len(found), sent, errors

def select_roots(roots, cursor, limit=FAST_ROOTS_PER_RUN):
    roots = sorted(set(roots))
    if not roots:
        return [], 0
    pinned = roots[:FAST_ROOTS_PINNED]
    rotating = roots[FAST_ROOTS_PINNED:]
    if not rotating:
        return pinned, 0
    count = min(limit - len(pinned), len(rotating))
    cursor = cursor % len(rotating)
    selected = rotating[cursor:cursor + count]
    if len(selected) < count:
        selected += rotating[:count - len(selected)]
    next_cursor = (cursor + count) % len(rotating)
    return list(dict.fromkeys(pinned + selected)), next_cursor


def main():
    print("=" * 48)
    print("LOMBARD MONITOR — PERSISTENT QUEUE + ROTATING CATALOG")
    print("=" * 48)
    old = load_state()
    crawl = load_crawl_state()
    recovered = recover_inflight(crawl)
    if recovered:
        print(f"Восстановлены прерванные страницы: {len(recovered)}")
    baseline_mode = crawl["baseline_pending"] or not old

    home = get_page(BASE_URL)
    update_discovery(crawl, category_links(home))
    persist_crawl(crawl)
    save_state(old)

    started = time.monotonic()
    max_pages = BASELINE_MAX_PAGES if baseline_mode else NORMAL_MAX_PAGES
    time_budget = BASELINE_TIME_BUDGET if baseline_mode else NORMAL_TIME_BUDGET
    visited = set()
    total_found = sent = errors = 0
    failed_this_run = set()

    if baseline_mode:
        roots_batch = crawl["baseline_roots_remaining"][:FAST_ROOTS_PER_RUN]
        crawl["baseline_roots_remaining"] = crawl["baseline_roots_remaining"][len(roots_batch):]
        deep_batch = crawl["baseline_deep_remaining"][:NEW_QUEUE_PAGES]
        crawl["baseline_deep_remaining"] = crawl["baseline_deep_remaining"][len(deep_batch):]
    else:
        roots_batch, crawl["root_cursor"] = select_roots(
            crawl["roots"], crawl["root_cursor"], FAST_ROOTS_PER_RUN
        )
        deep_batch = []

    work = deque(roots_batch)
    queue_batch = crawl["queue"][:NEW_QUEUE_PAGES]
    crawl["queue"] = crawl["queue"][len(queue_batch):]
    work.extend(queue_batch)
    work.extend(deep_batch)

    if not baseline_mode and crawl["deep_pages"]:
        rotation = crawl["deep_pages"]
        cursor = crawl["deep_cursor"] % len(rotation)
        batch = rotation[cursor:cursor + ROTATION_PAGES]
        if len(batch) < ROTATION_PAGES:
            batch += rotation[:ROTATION_PAGES - len(batch)]
        crawl["deep_cursor"] = (cursor + len(batch)) % len(rotation)
        work.extend(batch)

    crawl["inflight"] = list(work)
    persist_crawl(crawl)
    while work and len(visited) < max_pages and time.monotonic() - started < time_budget:
        url = canonical_url(work.popleft())
        if url in visited:
            crawl["inflight"] = [u for u in crawl["inflight"] if u != url]
            persist_crawl(crawl)
            continue
        visited.add(url)
        try:
            found, sent_now, errors_now = scan_one(url, old, crawl, baseline_mode, failed_this_run)
            total_found += found
            sent += sent_now
            errors += errors_now
            crawl["inflight"] = [u for u in crawl["inflight"] if u != url]
            persist_crawl(crawl)
            print(f"Pages={len(visited)} products={total_found} alerts={sent} queue={len(crawl['queue'])} deep={len(crawl['deep_pages'])}")
            time.sleep(REQUEST_PAUSE)
        except Exception as error:
            print(f"Ошибка страницы ({url}): {error}")
            crawl["inflight"] = [u for u in crawl["inflight"] if u != url]
            add_unique(crawl["queue"], [url])
            if baseline_mode:
                if is_deep_page(url):
                    add_unique(crawl["baseline_deep_remaining"], [url])
                else:
                    add_unique(crawl["baseline_roots_remaining"], [url])
            persist_crawl(crawl)

    # Work left in memory is persisted back to the queue before exiting.
    for url in work:
        if url not in visited:
            add_unique(crawl["queue"], [url])
    crawl["inflight"] = []

    if baseline_mode:
        if not crawl["baseline_roots_remaining"] and not crawl["baseline_deep_remaining"] and not crawl["queue"]:
            crawl["baseline_pending"] = False
            print("Первичный обход завершён; уведомления включатся со следующего запуска.")
        else:
            print("Первичная база ещё собирается; уведомления пока отключены.")
    persist_crawl(crawl)
    save_state(old)
    elapsed = int(time.monotonic() - started)
    print("-" * 48)
    print(f"Найдено={total_found} страниц={len(visited)} время={elapsed}с уведомлений={sent} ошибок={errors}")
    print(f"Очередь={len(crawl['queue'])}, ротация={len(crawl['deep_pages'])}, baseline={crawl['baseline_pending']}")
    print("Монитор завершил работу.")

if __name__ == "__main__":
    main()
