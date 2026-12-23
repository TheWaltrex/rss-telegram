import os, json, time, html, re
import feedparser, requests
from urllib.parse import urlsplit, parse_qsl, urlencode

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
API = f"https://api.telegram.org/bot{TOKEN}"
FEEDS_FILE = "feeds.txt"
STATE_FILE = "seen.json"
LINKS_KEY = "_enlaces"   # enlaces ya publicados, comunes a todos los feeds
MAX_LINKS = 1000
MAX_IDS = 300        # noticias recordadas por feed
MAX_PER_FEED = 10    # máximo que se publica por feed en cada pasada

def load_feeds():
    with open(FEEDS_FILE, encoding="utf-8") as f:
        return [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]

def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}

def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)

def entry_id(e):
    return e.get("id") or e.get("link") or e.get("title", "")

def norm(link):
    """Enlace sin http/https, www, barra final ni parámetros de seguimiento, para comparar."""
    p = urlsplit(link.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(p.query) if not k.lower().startswith("utm_")])
    host = p.netloc.lower().removeprefix("www.")
    return host + p.path.rstrip("/") + (f"?{query}" if query else "")

def channel_links():
    """Enlaces de los últimos mensajes del canal (vista web pública). None si no se puede leer."""
    try:
        r = requests.get(f"https://t.me/s/{CHAT_ID.lstrip('@')}", timeout=20,
                         headers={"User-Agent": "Mozilla/5.0", "Cache-Control": "no-cache"})
        r.raise_for_status()
    except requests.RequestException as ex:
        print("No se pudo leer el historial del canal:", type(ex).__name__)
        return None
    if "tgme_widget_message_text" not in r.text:
        print("El historial del canal no muestra mensajes")
        return None
    return {norm(html.unescape(h)) for h in re.findall(r'href="(https?://[^"]+)"', r.text)}

def send(title, link):
    """True si la noticia está en el canal; False si queda pendiente para la próxima pasada."""
    payload = {
        "chat_id": CHAT_ID,
        "text": f"{html.escape(title)}\n{link}",   # misma estructura que IFTTT
        "parse_mode": "HTML",
    }
    for intento in range(5):
        try:
            r = requests.post(f"{API}/sendMessage", json=payload, timeout=30)
        except requests.RequestException as ex:
            # Corte de red: el mensaje puede haber llegado o no. Se mira en el canal.
            # Solo se imprime el tipo de error: el texto completo podría incluir el token.
            print("Corte al enviar:", type(ex).__name__)
            time.sleep(5 * (intento + 1))
            publicados = channel_links()
            if publicados is not None:
                if norm(link) in publicados:
                    print("Ya estaba en el canal, no se repite:", title)
                    return True
                continue  # no llegó: se reintenta
            # Sin historial: si Telegram recibió la petición, se da por enviada
            return isinstance(ex, requests.ReadTimeout)
        if r.ok:
            return True
        if r.status_code == 429:  # Telegram pide esperar
            time.sleep(r.json().get("parameters", {}).get("retry_after", 10) + 1)
            continue
        print("Error de Telegram:", r.status_code, r.text)
        return False
    return False

def main():
    state = load_state()
    enlaces = state.setdefault(LINKS_KEY, [])
    en_canal = channel_links()
    print("Enlaces leídos del historial del canal:", "ninguno" if en_canal is None else len(en_canal))
    publicados = set(enlaces) | (en_canal or set())

    for url in load_feeds():
        try:
            d = feedparser.parse(url, agent="Mozilla/5.0 (RSS a Telegram)")
        except Exception as ex:  # un feed caído no debe parar a los demás
            print(f"No se pudo leer {url}: {type(ex).__name__}")
            continue
        if not d.entries:
            print(f"No se pudo leer {url}: {d.get('bozo_exception', 'sin entradas')}")
            continue

        ids = [entry_id(e) for e in d.entries]
        if url not in state:
            # Feed nuevo: se marca todo como leído para no inundar el canal
            state[url] = ids[:MAX_IDS]
            save_state(state)
            print(f"Feed registrado: {url}")
            continue

        seen = state[url]
        seen_set = set(seen)
        nuevas = [e for e in d.entries if entry_id(e) not in seen_set]

        # Las que superan el límite se marcan como leídas sin publicarse
        for e in nuevas[MAX_PER_FEED:]:
            seen.insert(0, entry_id(e))

        # Se publican de la más antigua a la más reciente
        for e in reversed(nuevas[:MAX_PER_FEED]):
            title = re.sub(r"\s+", " ", e.get("title", "(sin título)")).strip()
            link = e.get("link", "")
            clave = norm(link) if link else ""
            if clave and clave in publicados:
                print("Ya publicada, se omite:", title)
            elif send(title, link):
                print("Publicada:", title)
                time.sleep(3)
            else:
                continue  # pendiente para la próxima pasada
            seen.insert(0, entry_id(e))
            if clave:
                publicados.add(clave)
                if clave not in enlaces:
                    enlaces.insert(0, clave)
            del seen[MAX_IDS:], enlaces[MAX_LINKS:]
            save_state(state)  # se guarda tras cada noticia, no solo al final

        del seen[MAX_IDS:]
    save_state(state)

if __name__ == "__main__":
    main()
