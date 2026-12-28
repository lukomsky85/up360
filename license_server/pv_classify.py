"""Честный учёт заходов на up-360.ru (ls-pv-honest): кто робот, а кто человек.

Робот — по подписи в User-Agent, по признакам подделки (древний браузер, Chrome без системы, нет языка браузера,
заход по IP сервера). Остальные записываются как «ждёт»: человеком заход станет, только когда в браузере
выполнится скрипт страницы и человек пошевелит мышью, прокрутит, коснётся экрана или пробудет на странице 8 секунд.
Не подтвердился за 30 минут — считается роботом «без JavaScript». Только стандартная библиотека."""
import re

WAIT_MIN = 30

SIGNS = (
    ('bot', 'робот'), ('spider', 'робот'), ('crawl', 'робот'), ('slurp', 'робот'),
    ('curl', 'скрипт'), ('wget', 'скрипт'), ('python', 'скрипт'), ('aiohttp', 'скрипт'), ('httpx', 'скрипт'),
    ('scrapy', 'скрипт'), ('go-http-client', 'скрипт'), ('okhttp', 'скрипт'), ('java/', 'скрипт'), ('libwww', 'скрипт'),
    ('axios', 'скрипт'), ('node-fetch', 'скрипт'), ('undici', 'скрипт'), ('httpclient', 'скрипт'), ('fasthttp', 'скрипт'),
    ('postmanruntime', 'скрипт'), ('ruby', 'скрипт'), ('perl', 'скрипт'), ('php/', 'скрипт'),
    ('headless', 'безголовый браузер'), ('phantomjs', 'безголовый браузер'), ('puppeteer', 'безголовый браузер'),
    ('playwright', 'безголовый браузер'), ('selenium', 'безголовый браузер'), ('lighthouse', 'проверка скорости'),
    ('pagespeed', 'проверка скорости'), ('gtmetrix', 'проверка скорости'),
    ('zgrab', 'сканер'), ('masscan', 'сканер'), ('nmap', 'сканер'), ('nikto', 'сканер'), ('nuclei', 'сканер'),
    ('censys', 'сканер'), ('shodan', 'сканер'), ('cyberok', 'сканер'), ('scan', 'сканер'), ('infrawatch', 'сканер'),
    ('criminalip', 'сканер'), ('leakix', 'сканер'), ('netcraft', 'сканер'), ('expanse', 'сканер'), ('paloalto', 'сканер'),
    ('internet-measurement', 'сканер'), ('census', 'сканер'), ('research', 'сканер'), ('example.com', 'сканер'),
    ('dataprovider', 'сканер'), ('keydrop', 'сканер'),
    ('facebookexternalhit', 'превью ссылки'), ('whatsapp', 'превью ссылки'),
    ('vkshare', 'превью ссылки'), ('skypeuripreview', 'превью ссылки'), ('preview', 'превью ссылки'),
    ('monitor', 'мониторинг'), ('uptime', 'мониторинг'), ('pingdom', 'мониторинг'), ('statuscake', 'мониторинг'),
)
_IP_HOST = re.compile(r'^https?://\d{1,3}(\.\d{1,3}){3}(:\d+)?(/|$)')
_OS = re.compile(r'windows|macintosh|mac os|x11|linux|android|iphone|ipad|cros', re.I)


def classify(ua, referrer='', accept_language=None, host=''):
    """→ (kind, reason): ('bot', причина) или ('wait', '') — ждёт подтверждения из браузера.
    accept_language=None — заголовок неизвестен (старые записи), проверка языка пропускается."""
    ua = (ua or '').strip()
    low = ua.lower()
    if not ua:
        return 'bot', 'без браузера'
    for sign, why in SIGNS:
        if sign in low:
            return 'bot', why
    if not low.startswith('mozilla/'):
        return 'bot', 'не браузер'
    m = re.search(r'(?:iphone|cpu) os (\d+)_', low)
    if m and int(m.group(1)) <= 14:
        return 'bot', 'подделка: старый iPhone'
    m = re.search(r'chrome/(\d+)\.', low)
    if m and (int(m.group(1)) < 100 or int(m.group(1)) > 160):
        return 'bot', 'подделка: странный Chrome'
    m = re.search(r'firefox/(\d+)\.', low)
    if m and int(m.group(1)) < 90:
        return 'bot', 'подделка: старый Firefox'
    if 'msie ' in low or 'trident/' in low:
        return 'bot', 'подделка: Internet Explorer'
    if not _OS.search(low):
        return 'bot', 'подделка: браузер без системы'
    if _IP_HOST.match((referrer or '').strip()) or re.match(r'^\d{1,3}(\.\d{1,3}){3}(:\d+)?$', (host or '').strip()):
        return 'bot', 'заход по IP сервера'
    if accept_language is not None and not accept_language.strip():
        return 'bot', 'без языка браузера'
    return 'wait', ''
