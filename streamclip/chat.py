"""Anonymous Twitch chat reader. No API key or login needed."""
import random
import re
import threading
import time
from collections import Counter, deque

import websocket

from .hub import hub

PRIVMSG = re.compile(r"^:([^!]+)![^ ]+ PRIVMSG #\S+ :(.*)$")


class ChatLog:
    def __init__(self, keep_seconds=1800):
        self.keep = keep_seconds
        self.items = deque()
        self.lock = threading.Lock()

    def add(self, ts, user, text):
        with self.lock:
            self.items.append((ts, user, text))
            while self.items and self.items[0][0] < ts - self.keep:
                self.items.popleft()

    def between(self, a, b):
        with self.lock:
            return [m for m in self.items if a <= m[0] <= b]


def hype_tokens(messages, top=8):
    """Words/emotes that chat is spamming, e.g. 'KEKW' or 'NO WAY'."""
    counts = Counter()
    for _, _, text in messages:
        for tok in set(text.split()):
            if len(tok) >= 2:
                counts[tok] += 1
    return [(t, c) for t, c in counts.most_common(top) if c >= 3]


class TwitchChat(threading.Thread):
    def __init__(self, channel, on_message, log):
        super().__init__(daemon=True, name=f"chat-{channel}")
        self.channel = channel.lower().lstrip("#")
        self.on_message = on_message
        self.log = log
        self.stop_flag = threading.Event()
        self.connected = False
        self.ws = None

    def run(self):
        while not self.stop_flag.is_set():
            self.ws = websocket.WebSocketApp(
                "wss://irc-ws.chat.twitch.tv:443",
                on_open=self._open,
                on_close=self._close,
                on_message=self._message,
                on_error=lambda ws, e: hub.log(f"chat error: {e}", self.channel, "warn"),
            )
            self.ws.run_forever()
            self.connected = False
            if not self.stop_flag.is_set():
                hub.log("chat disconnected, retrying in 5s", self.channel, "warn")
                time.sleep(5)

    def stop(self):
        self.stop_flag.set()
        try:
            if self.ws:
                self.ws.close()
        except Exception:
            pass

    def _open(self, ws):
        ws.send("PASS SCHMOOPIIE")
        ws.send(f"NICK justinfan{random.randint(10000, 99999)}")
        ws.send(f"JOIN #{self.channel}")
        self.connected = True
        hub.log("chat connected", self.channel)

    def _close(self, ws, *args):
        self.connected = False

    def _message(self, ws, data):
        for line in data.split("\r\n"):
            if line.startswith("PING"):
                ws.send("PONG :tmi.twitch.tv")
                continue
            m = PRIVMSG.match(line)
            if m:
                ts = time.time()
                self.log.add(ts, m.group(1), m.group(2))
                self.on_message(ts)
