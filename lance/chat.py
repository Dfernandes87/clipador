"""Leitura do chat ao vivo: YouTube, Twitch e Kick. Tudo em modo leitura, sem login."""
import asyncio
import json
import re
import socket
import threading
import time
import traceback
from urllib.parse import urlparse

KICK_PUSHER = "wss://ws-us2.pusher.com/app/32cbd69e4b950bf97679?protocol=7&client=js&version=8.4.0&flash=false"


UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0.0.0 Safari/537.36")
YT_HEADERS = {"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9",
              "Cookie": "SOCS=CAI; CONSENT=YES+cb"}


def http_get(url):
    try:
        from curl_cffi import requests as creq
        r = creq.get(url, headers=YT_HEADERS, impersonate="chrome", timeout=20)
        return r.text
    except ImportError:
        import urllib.request
        with urllib.request.urlopen(urllib.request.Request(url, headers=YT_HEADERS), timeout=20) as r:
            return r.read().decode("utf-8", "replace")


def http_post_json(url, body):
    h = dict(YT_HEADERS, **{"Content-Type": "application/json", "Origin": "https://www.youtube.com"})
    try:
        from curl_cffi import requests as creq
        r = creq.post(url, headers=h, data=json.dumps(body), impersonate="chrome", timeout=20)
        return r.json()
    except ImportError:
        import urllib.request
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=h)
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.loads(r.read())


def youtube_id(url):
    m = re.search(r"(?:v=|youtu\.be/|/live/|/shorts/|/embed/)([A-Za-z0-9_-]{11})", url)
    return m.group(1) if m else None


def _find_continuation(obj):
    """Primeira continuação do chat dentro do ytInitialData."""
    stack = [obj]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            for k in ("liveChatRenderer", "liveChatContinuation"):
                if k in o:
                    for c in o[k].get("continuations") or []:
                        for v in c.values():
                            if isinstance(v, dict) and v.get("continuation"):
                                return v["continuation"]
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return None


def _messages(actions):
    """Texto das mensagens (normais e Super Chat) de uma lista de ações do chat."""
    out = []
    stack = list(actions)
    while stack:
        o = stack.pop(0)
        if isinstance(o, dict):
            for k in ("liveChatTextMessageRenderer", "liveChatPaidMessageRenderer"):
                r = o.get(k)
                if isinstance(r, dict):
                    parts = []
                    for run in (r.get("message") or {}).get("runs") or []:
                        if "text" in run:
                            parts.append(run["text"])
                        elif "emoji" in run:
                            sc = run["emoji"].get("shortcuts") or []
                            parts.append(sc[0] if sc else run["emoji"].get("emojiId", ""))
                    out.append(("".join(parts), r.get("id") or str(len(out))))
            if "replayChatItemAction" in o:  # não usado ao vivo
                pass
            stack.extend(v for k, v in o.items() if k not in ("liveChatTextMessageRenderer", "liveChatPaidMessageRenderer"))
        elif isinstance(o, list):
            stack.extend(o)
    return out


def platform_of(url: str) -> str:
    host = (urlparse(url).netloc or "").lower()
    if "youtube" in host or "youtu.be" in host:
        return "youtube"
    if "twitch" in host:
        return "twitch"
    if "kick.com" in host:
        return "kick"
    return "outro"


def channel_slug(url: str) -> str:
    parts = [p for p in urlparse(url).path.split("/") if p]
    return parts[0].lower() if parts else ""


class ChatReader:
    """Chama on_message(texto) para cada mensagem. Roda numa thread própria."""

    def __init__(self, url, on_message, log):
        self.url = url
        self.on_message = on_message
        self.log = log
        self.platform = platform_of(url)
        self.stop_flag = threading.Event()
        self.status = "desligado"
        self.thread = None

    def start(self):
        if self.platform == "outro":
            self.status = "sem chat (só áudio)"
            return
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_flag.set()

    def _run(self):
        while not self.stop_flag.is_set():
            try:
                if self.platform == "twitch":
                    self._twitch()
                elif self.platform == "youtube":
                    self._youtube()
                elif self.platform == "kick":
                    asyncio.run(self._kick())
            except Exception as e:  # reconecta
                self.status = f"reconectando ({type(e).__name__})"
                self.log(f"Chat {self.platform}: {e}")
            if self.stop_flag.wait(5):
                break

    # --- Twitch: IRC anônimo -------------------------------------------------
    def _twitch(self):
        ch = channel_slug(self.url)
        s = socket.create_connection(("irc.chat.twitch.tv", 6667), timeout=30)
        s.sendall(b"NICK justinfan%d\r\n" % (int(time.time()) % 90000 + 10000))
        s.sendall(f"JOIN #{ch}\r\n".encode())
        self.status = "conectado"
        self.log(f"Chat da Twitch conectado (#{ch})")
        buf = b""
        while not self.stop_flag.is_set():
            try:
                data = s.recv(8192)
            except socket.timeout:
                s.sendall(b"PING :tmi.twitch.tv\r\n")
                continue
            if not data:
                raise ConnectionError("conexão fechada")
            buf += data
            *lines, buf = buf.split(b"\r\n")
            for line in lines:
                t = line.decode("utf-8", "replace")
                if t.startswith("PING"):
                    s.sendall(b"PONG :tmi.twitch.tv\r\n")
                elif " PRIVMSG " in t:
                    self.on_message(t.split(" :", 1)[-1] if " :" in t else "")
        s.close()

    # --- YouTube: leitura direta do chat ao vivo (innertube) -----------------
    def _youtube(self):
        try:
            self._youtube_direct()
        except Exception as e:
            self.log(f"Leitor próprio do chat falhou ({e}); tentando chat-downloader")
            from chat_downloader import ChatDownloader
            chat = ChatDownloader().get_chat(self.url, message_types=["text_message", "paid_message"])
            self.status = "conectado"
            for m in chat:
                if self.stop_flag.is_set():
                    break
                self.on_message(m.get("message") or "")
            raise ConnectionError("chat do YouTube encerrou")

    def _youtube_direct(self):
        vid = youtube_id(self.url)
        if not vid:
            raise ValueError("não achei o ID do vídeo no link")
        html = http_get(f"https://www.youtube.com/live_chat?is_popout=1&v={vid}")
        key = re.search(r'"INNERTUBE_API_KEY"\s*:\s*"([^"]+)"', html)
        ver = re.search(r'"INNERTUBE_CONTEXT_CLIENT_VERSION"\s*:\s*"([^"]+)"', html)
        m = re.search(r'(?:window\["ytInitialData"\]|var ytInitialData)\s*=\s*(\{.+?\})\s*;\s*</script>', html, re.S)
        if not m:
            raise ValueError("página do chat sem dados (live sem chat ou bloqueio de consentimento)")
        data = json.loads(m.group(1))
        cont = _find_continuation(data)
        if not cont:
            raise ValueError("chat desativado nesta live")
        client = {"clientName": "WEB", "clientVersion": ver.group(1) if ver else "2.20261201.00.00",
                  "hl": "pt", "gl": "BR"}
        url = "https://www.youtube.com/youtubei/v1/live_chat/get_live_chat"
        if key:
            url += "?key=" + key.group(1)
        self.status = "conectado"
        self.log("Chat do YouTube conectado")
        seen = set()
        while not self.stop_flag.is_set():
            resp = http_post_json(url, {"context": {"client": client}, "continuation": cont})
            lc = (resp.get("continuationContents") or {}).get("liveChatContinuation") or {}
            for txt, mid in _messages(lc.get("actions") or []):
                if mid in seen:
                    continue
                seen.add(mid)
                self.on_message(txt)
            if len(seen) > 5000:
                seen = set(list(seen)[-1000:])
            nxt, wait_ms = None, 2000
            for c in lc.get("continuations") or []:
                for v in c.values():
                    if isinstance(v, dict) and v.get("continuation"):
                        nxt = v["continuation"]
                        wait_ms = int(v.get("timeoutMs", wait_ms))
                        break
                if nxt:
                    break
            if not nxt:
                raise ConnectionError("o chat do YouTube encerrou")
            cont = nxt
            self.stop_flag.wait(min(max(wait_ms, 800), 5000) / 1000)

    # --- Kick: Pusher websocket ----------------------------------------------
    def _kick_chatroom_id(self, slug):
        url = f"https://kick.com/api/v2/channels/{slug}"
        try:
            from curl_cffi import requests as creq  # passa pelo Cloudflare da Kick
            r = creq.get(url, impersonate="chrome", timeout=20)
            return r.json()["chatroom"]["id"]
        except ImportError:
            import urllib.request
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())["chatroom"]["id"]

    async def _kick(self):
        import websockets
        slug = channel_slug(self.url)
        room = self._kick_chatroom_id(slug)
        async with websockets.connect(KICK_PUSHER, ping_interval=60) as ws:
            await ws.send(json.dumps({"event": "pusher:subscribe",
                                      "data": {"auth": "", "channel": f"chatrooms.{room}.v2"}}))
            self.status = "conectado"
            self.log(f"Chat da Kick conectado ({slug})")
            while not self.stop_flag.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=30)
                except asyncio.TimeoutError:
                    await ws.send(json.dumps({"event": "pusher:ping", "data": {}}))
                    continue
                ev = json.loads(raw)
                if ev.get("event", "").endswith("ChatMessageEvent"):
                    data = ev.get("data")
                    data = json.loads(data) if isinstance(data, str) else data
                    content = re.sub(r"\[emote:\d+:([^\]]+)\]", r"\1", data.get("content", ""))
                    self.on_message(content)
