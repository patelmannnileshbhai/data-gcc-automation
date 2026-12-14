import json, os
_p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "industries_gcc.json")
with open(_p, encoding="utf-8") as f:
    CFG = json.load(f)
COUNTRIES = CFG["countries"]
INDUSTRIES = CFG["industries"]
COUNTRY_NAMES = list(COUNTRIES)

# Browsers the discovery engine can drive (key -> label). Real if installed, otherwise the bundled engine with that browser's identity.
BROWSER_LABELS = {"chrome": "Google Chrome", "edge": "Microsoft Edge", "firefox": "Mozilla Firefox", "safari": "Apple Safari (WebKit)",
                  "opera": "Opera", "brave": "Brave", "vivaldi": "Vivaldi", "samsung": "Samsung Internet", "uc": "UC Browser",
                  "iphone": "iPhone Safari (WebKit)", "pixel": "Android Chrome (Pixel)"}
# Web search engines the engine can query (key -> label).
ENGINE_LABELS = {"ddg": "DuckDuckGo", "ddg_lite": "DuckDuckGo Lite", "bing": "Bing", "yahoo": "Yahoo", "brave": "Brave Search",
                 "startpage": "Startpage", "mojeek": "Mojeek", "ecosia": "Ecosia", "yandex": "Yandex", "ask": "Ask.com"}
