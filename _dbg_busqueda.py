import requests, feedparser
from scraper import HEADERS
for url in ["https://www.bing.com/news/search?q=%22Real+Madrid%22&format=rss&setlang=es&cc=AR",
            "https://www.bing.com/news/search?q=Real+Madrid&format=RSS",
            "https://news.google.com/rss/search?q=%22Real+Madrid%22&hl=es-419&gl=AR&ceid=AR:es-419"]:
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        f = feedparser.parse(r.content)
        print("DBG", r.status_code, r.headers.get("content-type"), len(r.content), "entries", len(f.entries), url)
        for e in f.entries[:2]:
            print("DBG  ", e.get("title"), "|", e.get("link")[:150], "|", e.get("published"))
        if not f.entries: print("DBG  body:", r.text[:300].replace("\n"," "))
    except Exception as ex:
        print("DBG ERR", url, ex)
try:
    from googlenewsdecoder import gnewsdecoder
    f = feedparser.parse(requests.get("https://news.google.com/rss/search?q=Real+Madrid&hl=es-419&gl=AR&ceid=AR:es-419", headers=HEADERS, timeout=15).content)
    print("DBG decode", gnewsdecoder(f.entries[0].link, interval=1))
except Exception as ex:
    print("DBG decode ERR", ex)
