#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
화두 (Hwadu) — 90년대 레트로 워드 감성 채팅형 메모장 (chat_memo.py)
====================================================
채팅처럼 한 줄씩 메모하고, Tab 한 번으로 화자를 바꿔 '반문(상대방)' 말풍선까지
번갈아 쓰는 셀프 대화형 메모장입니다.

실행:
    python3 chat_memo.py

- pywebview 네이티브 창(Hwadu)으로 열립니다. 화면은 로컬 HTTP 서버
  (127.0.0.1의 빈 포트)에서 만들어지고 이 맥 안에서만 동작합니다.
- 메모는 ~/Documents/Hwadu/hwadu_data.json 에 자동 저장됩니다.
  (PyInstaller .app 번들 안에서도 쓸 수 있도록 번들 밖의 문서 폴더에 저장합니다.)
- .md 저장은 네이티브 저장 대화상자(창이 없으면 ~/Downloads)로 저장합니다.
- 끄려면 창을 닫거나 화면의 종료 버튼(툴바의 전원 아이콘 또는 창 오른쪽 위 ×)을 누릅니다.
- 옵션:
    --port N          사용할 포트 (기본: 빈 포트 자동)
    --no-window       네이티브 창 없이 로컬 HTTP 서버만 실행 (--headless 동일)
    --no-browser      브라우저를 자동으로 열지 않음
    --data 파일경로   데이터 JSON 파일 경로
  pywebview가 설치돼 있지 않으면 기본 브라우저로 같은 화면을 엽니다(기본 포트 18765).
"""

from __future__ import annotations

import argparse
import copy
import http.client
import json
import os
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

APP_ID = "hwadu"
DEFAULT_DATA = Path.home() / "Documents" / "Hwadu" / "hwadu_data.json"
HOST = "127.0.0.1"
DEFAULT_PORT = 18765
PORT_TRIES = 5  # 기본 포트가 막혀 있으면 18765~18769를 차례로 시도
MAX_BODY = 2 * 1024 * 1024
MAX_MESSAGE_LEN = 100_000


def say(*parts) -> None:
    """콘솔 창이 없는 --windowed 앱에서도 오류 없이 출력한다."""
    try:
        print(*parts, flush=True)
    except Exception:
        pass


def probe_existing(port: int, timeout: float = 0.4) -> bool:
    """그 포트에 화두 서버가 이미 떠 있는지 확인한다."""
    conn = None
    try:
        conn = http.client.HTTPConnection(HOST, port, timeout=timeout)
        conn.request("GET", "/api/ping")
        res = conn.getresponse()
        body = res.read(512)
        if res.status != 200:
            return False
        data = json.loads(body.decode("utf-8"))
        return isinstance(data, dict) and data.get("app") == APP_ID
    except Exception:
        return False
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# --------------------------------------------------------------------------
# 데이터 저장소 (JSON 파일)
# --------------------------------------------------------------------------
class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.RLock()
        self.data: dict = {}
        self._init()

    # ----- 생성 / 불러오기 -----
    def _init(self) -> None:
        try:
            os.makedirs(self.path.parent, exist_ok=True)
        except OSError:
            pass
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                self.data = self._normalize(raw)
                return
            except Exception:
                # 깨진 파일은 백업해 두고 새로 시작한다.
                try:
                    backup = self.path.with_name(
                        self.path.name + ".broken-" + time.strftime("%Y%m%d-%H%M%S")
                    )
                    os.replace(self.path, backup)
                except OSError:
                    pass
        self.data = {
            "version": 1,
            "settings": {"theme": None, "sidebar_collapsed": None},
            "active_room": None,
            "rooms": [],
        }
        first = self._make_guide_room()
        self.data["rooms"].append(first)
        self.data["active_room"] = first["id"]
        with self.lock:
            self._save_locked()

    def _new_message(self, speaker: str, text: str, ts: str | None = None) -> dict:
        return {
            "id": new_id(),
            "speaker": speaker,
            "text": text,
            "created_at": ts or now_iso(),
        }

    def _make_room(self, name: str) -> dict:
        ts = now_iso()
        return {
            "id": new_id(),
            "name": name,
            "created_at": ts,
            "updated_at": ts,
            "labels": {"me": "나", "other": "반문"},
            "messages": [],
        }

    def _make_guide_room(self) -> dict:
        """처음 실행할 때(데이터 파일이 없을 때) 들어 있는 '사용 가이드' 방."""
        room = self._make_room("사용 가이드")
        ts = now_iso()
        guide = [
            ("other", "엔터 누르면 메모 저장"),
            ("me", "탭 누르면 화자 전환"),
            ("other", "새 메모는 툴바의 새 문서 아이콘"),
            ("me", ".md 파일 저장은 저장 아이콘"),
        ]
        room["messages"] = [self._new_message(sp, text, ts) for sp, text in guide]
        return room

    def _normalize(self, raw) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("bad data")
        rooms_in = raw.get("rooms")
        if not isinstance(rooms_in, list):
            rooms_in = []
        rooms = []
        for r in rooms_in:
            if not isinstance(r, dict):
                continue
            labels_in = r.get("labels") if isinstance(r.get("labels"), dict) else {}
            me_label = labels_in.get("me")
            other_label = labels_in.get("other")
            if not isinstance(me_label, str) or not me_label.strip():
                me_label = "나"
            if not isinstance(other_label, str) or not other_label.strip():
                other_label = "반문"
            msgs = []
            for m in r.get("messages") or []:
                if not isinstance(m, dict):
                    continue
                text = m.get("text")
                if not isinstance(text, str):
                    continue
                speaker = "other" if m.get("speaker") == "other" else "me"
                msgs.append(
                    {
                        "id": str(m.get("id") or new_id()),
                        "speaker": speaker,
                        "text": text,
                        "created_at": str(m.get("created_at") or now_iso()),
                    }
                )
            created = str(r.get("created_at") or now_iso())
            rooms.append(
                {
                    "id": str(r.get("id") or new_id()),
                    "name": str(r.get("name") or "새 메모")[:80],
                    "created_at": created,
                    "updated_at": str(r.get("updated_at") or created),
                    "labels": {"me": me_label.strip()[:24], "other": other_label.strip()[:24]},
                    "messages": msgs,
                }
            )
        if not rooms:
            rooms.append(self._make_room("새 메모"))
        settings_in = raw.get("settings") if isinstance(raw.get("settings"), dict) else {}
        theme = settings_in.get("theme")
        if theme not in ("light", "dark"):
            theme = None
        sidebar = settings_in.get("sidebar_collapsed")
        if not isinstance(sidebar, bool):
            sidebar = None
        active = raw.get("active_room")
        ids = [r["id"] for r in rooms]
        if active not in ids:
            active = rooms[0]["id"]
        return {
            "version": 1,
            "settings": {"theme": theme, "sidebar_collapsed": sidebar},
            "active_room": active,
            "rooms": rooms,
        }

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    # ----- 내부 도우미 -----
    def _room_locked(self, room_id: str) -> dict:
        for room in self.data["rooms"]:
            if room["id"] == room_id:
                return room
        raise ApiError(404, "방을 찾을 수 없어요")

    def _msg_locked(self, room: dict, msg_id: str) -> dict:
        for msg in room["messages"]:
            if msg["id"] == msg_id:
                return msg
        raise ApiError(404, "메시지를 찾을 수 없어요")

    # ----- API -----
    def state(self) -> dict:
        with self.lock:
            return copy.deepcopy(self.data)

    def create_room(self, name=None) -> dict:
        with self.lock:
            if isinstance(name, str) and name.strip():
                room_name = name.strip()[:80]
            else:
                existing = {r["name"] for r in self.data["rooms"]}
                room_name = "새 메모"
                n = 2
                while room_name in existing:
                    room_name = f"새 메모 {n}"
                    n += 1
            room = self._make_room(room_name)
            self.data["rooms"].append(room)
            self.data["active_room"] = room["id"]
            self._save_locked()
            return copy.deepcopy(self.data)

    def update_room(self, room_id: str, body: dict) -> dict:
        with self.lock:
            room = self._room_locked(room_id)
            changed = False
            if "name" in body:
                name = body.get("name")
                if not isinstance(name, str) or not name.strip():
                    raise ApiError(400, "방 이름을 입력해 주세요")
                name = name.strip()[:80]
                if name != room["name"]:
                    room["name"] = name
                    changed = True
            if "labels" in body:
                labels = body.get("labels")
                if isinstance(labels, dict):
                    me_in = labels.get("me")
                    other_in = labels.get("other")
                    new_me = me_in.strip()[:24] if isinstance(me_in, str) and me_in.strip() else room["labels"]["me"]
                    new_other = other_in.strip()[:24] if isinstance(other_in, str) and other_in.strip() else room["labels"]["other"]
                    if new_me != room["labels"]["me"] or new_other != room["labels"]["other"]:
                        room["labels"] = {"me": new_me, "other": new_other}
                        changed = True
            if body.get("active") is True:
                self.data["active_room"] = room_id
            if changed:
                room["updated_at"] = now_iso()
            self._save_locked()
            return copy.deepcopy(self.data)

    def delete_room(self, room_id: str) -> dict:
        with self.lock:
            self._room_locked(room_id)
            self.data["rooms"] = [r for r in self.data["rooms"] if r["id"] != room_id]
            if not self.data["rooms"]:
                fresh = self._make_room("새 메모")
                self.data["rooms"].append(fresh)
            if self.data.get("active_room") == room_id:
                latest = max(self.data["rooms"], key=lambda r: r.get("updated_at") or "")
                self.data["active_room"] = latest["id"]
            self._save_locked()
            return copy.deepcopy(self.data)

    def add_message(self, room_id: str, speaker, text) -> dict:
        with self.lock:
            room = self._room_locked(room_id)
            if speaker not in ("me", "other"):
                raise ApiError(400, "화자는 me 또는 other 여야 해요")
            if not isinstance(text, str):
                raise ApiError(400, "메모 내용이 필요해요")
            text = text.strip()
            if not text:
                raise ApiError(400, "빈 메모는 보낼 수 없어요")
            if len(text) > MAX_MESSAGE_LEN:
                raise ApiError(400, "메모가 너무 길어요 (10만 자 이하)")
            ts = now_iso()
            room["messages"].append(self._new_message(speaker, text, ts))
            room["updated_at"] = ts
            self._save_locked()
            return copy.deepcopy(self.data)

    def update_message(self, room_id: str, msg_id: str, body: dict) -> dict:
        with self.lock:
            room = self._room_locked(room_id)
            msg = self._msg_locked(room, msg_id)
            changed = False
            if "text" in body:
                text = body.get("text")
                if not isinstance(text, str) or not text.strip():
                    raise ApiError(400, "메모 내용을 입력해 주세요")
                text = text.strip()
                if len(text) > MAX_MESSAGE_LEN:
                    raise ApiError(400, "메모가 너무 길어요 (10만 자 이하)")
                if text != msg["text"]:
                    msg["text"] = text
                    changed = True
            if "speaker" in body:
                speaker = body.get("speaker")
                if speaker not in ("me", "other"):
                    raise ApiError(400, "화자는 me 또는 other 여야 해요")
                if speaker != msg["speaker"]:
                    msg["speaker"] = speaker
                    changed = True
            if changed:
                room["updated_at"] = now_iso()
            self._save_locked()
            return copy.deepcopy(self.data)

    def delete_message(self, room_id: str, msg_id: str) -> dict:
        with self.lock:
            room = self._room_locked(room_id)
            msg = self._msg_locked(room, msg_id)
            room["messages"] = [m for m in room["messages"] if m["id"] != msg["id"]]
            room["updated_at"] = now_iso()
            self._save_locked()
            return copy.deepcopy(self.data)

    def update_settings(self, body: dict) -> dict:
        with self.lock:
            settings = self.data.setdefault(
                "settings", {"theme": None, "sidebar_collapsed": None}
            )
            if "theme" in body:
                theme = body.get("theme")
                if theme not in ("light", "dark", None):
                    raise ApiError(400, "테마 값이 올바르지 않아요")
                settings["theme"] = theme
            if "sidebar_collapsed" in body:
                value = body.get("sidebar_collapsed")
                if not (isinstance(value, bool) or value is None):
                    raise ApiError(400, "사이드바 값이 올바르지 않아요")
                settings["sidebar_collapsed"] = value
            self._save_locked()
            return copy.deepcopy(self.data)

    def markdown(self, room_id: str) -> str:
        with self.lock:
            room = self._room_locked(room_id)
            labels = room["labels"]
            lines = [f"# {room['name']}", ""]
            for msg in room["messages"]:
                label = labels["me"] if msg["speaker"] == "me" else labels["other"]
                lines.append(f"**{label}**")
                lines.append(msg["text"])
                lines.append("")
            return "\n".join(lines).rstrip() + "\n"

    def room_name(self, room_id: str) -> str:
        with self.lock:
            return self._room_locked(room_id)["name"]


# --------------------------------------------------------------------------
# HTML 페이지 (인라인 CSS/JS, 외부 파일 없음)
# --------------------------------------------------------------------------
HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="ko" data-theme="light">

<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">

    <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16' shape-rendering='crispEdges'%3E%3Crect width='16' height='16' fill='%23000080'/%3E%3Cg fill='%238a5a14'%3E%3Crect x='10' y='2' width='3' height='1'/%3E%3Crect x='9' y='3' width='1' height='1'/%3E%3Crect x='13' y='3' width='1' height='1'/%3E%3Crect x='8' y='4' width='1' height='1'/%3E%3Crect x='14' y='4' width='1' height='1'/%3E%3Crect x='7' y='5' width='1' height='1'/%3E%3Crect x='15' y='5' width='1' height='1'/%3E%3Crect x='7' y='6' width='1' height='1'/%3E%3Crect x='15' y='6' width='1' height='1'/%3E%3Crect x='7' y='7' width='1' height='1'/%3E%3Crect x='15' y='7' width='1' height='1'/%3E%3Crect x='7' y='8' width='1' height='1'/%3E%3Crect x='15' y='8' width='1' height='1'/%3E%3Crect x='8' y='9' width='1' height='1'/%3E%3Crect x='14' y='9' width='1' height='1'/%3E%3Crect x='9' y='10' width='5' height='1'/%3E%3C/g%3E%3Cg fill='%23f0c040'%3E%3Crect x='10' y='3' width='3' height='1'/%3E%3Crect x='9' y='4' width='1' height='1'/%3E%3Crect x='11' y='4' width='3' height='1'/%3E%3Crect x='8' y='5' width='1' height='1'/%3E%3Crect x='14' y='5' width='1' height='1'/%3E%3Crect x='8' y='6' width='1' height='1'/%3E%3Crect x='10' y='6' width='3' height='1'/%3E%3Crect x='14' y='6' width='1' height='1'/%3E%3Crect x='8' y='7' width='1' height='1'/%3E%3Crect x='10' y='7' width='1' height='1'/%3E%3Crect x='12' y='7' width='3' height='1'/%3E%3Crect x='8' y='8' width='1' height='1'/%3E%3Crect x='12' y='8' width='3' height='1'/%3E%3Crect x='9' y='9' width='5' height='1'/%3E%3C/g%3E%3Cg fill='%23c98a1e'%3E%3Crect x='9' y='5' width='5' height='1'/%3E%3Crect x='9' y='6' width='1' height='1'/%3E%3Crect x='13' y='6' width='1' height='1'/%3E%3Crect x='9' y='7' width='1' height='1'/%3E%3Crect x='11' y='7' width='1' height='1'/%3E%3Crect x='9' y='8' width='3' height='1'/%3E%3C/g%3E%3Cg fill='%23fff0a8'%3E%3Crect x='10' y='4' width='1' height='1'/%3E%3C/g%3E%3Cg fill='%23101820'%3E%3Crect x='1' y='4' width='1' height='1'/%3E%3Crect x='5' y='4' width='1' height='1'/%3E%3Crect x='0' y='5' width='1' height='1'/%3E%3Crect x='2' y='5' width='1' height='1'/%3E%3Crect x='4' y='5' width='1' height='1'/%3E%3Crect x='6' y='5' width='1' height='1'/%3E%3Crect x='1' y='6' width='1' height='1'/%3E%3Crect x='5' y='6' width='1' height='1'/%3E%3Crect x='0' y='7' width='1' height='1'/%3E%3Crect x='6' y='7' width='1' height='1'/%3E%3Crect x='0' y='8' width='1' height='1'/%3E%3Crect x='2' y='8' width='1' height='1'/%3E%3Crect x='4' y='8' width='1' height='1'/%3E%3Crect x='6' y='8' width='1' height='1'/%3E%3Crect x='0' y='9' width='1' height='1'/%3E%3Crect x='6' y='9' width='1' height='1'/%3E%3Crect x='1' y='10' width='1' height='1'/%3E%3Crect x='5' y='10' width='1' height='1'/%3E%3Crect x='14' y='10' width='1' height='1'/%3E%3Crect x='2' y='11' width='3' height='1'/%3E%3Crect x='14' y='11' width='1' height='1'/%3E%3Crect x='1' y='13' width='1' height='1'/%3E%3Crect x='15' y='13' width='1' height='1'/%3E%3Crect x='1' y='14' width='1' height='1'/%3E%3Crect x='15' y='14' width='1' height='1'/%3E%3Crect x='2' y='15' width='14' height='1'/%3E%3C/g%3E%3Cg fill='%23ffffff'%3E%3Crect x='1' y='5' width='1' height='1'/%3E%3Crect x='5' y='5' width='1' height='1'/%3E%3Crect x='2' y='6' width='3' height='1'/%3E%3Crect x='1' y='7' width='5' height='1'/%3E%3Crect x='1' y='8' width='1' height='1'/%3E%3Crect x='3' y='8' width='1' height='1'/%3E%3Crect x='5' y='8' width='1' height='1'/%3E%3Crect x='2' y='9' width='4' height='1'/%3E%3Crect x='5' y='11' width='9' height='1'/%3E%3Crect x='2' y='12' width='13' height='1'/%3E%3Crect x='2' y='13' width='13' height='1'/%3E%3C/g%3E%3Cg fill='%23f4a6b0'%3E%3Crect x='1' y='9' width='1' height='1'/%3E%3C/g%3E%3Cg fill='%23cfd6e4'%3E%3Crect x='2' y='10' width='3' height='1'/%3E%3Crect x='15' y='10' width='1' height='1'/%3E%3Crect x='15' y='11' width='1' height='1'/%3E%3Crect x='15' y='12' width='1' height='1'/%3E%3Crect x='2' y='14' width='13' height='1'/%3E%3C/g%3E%3C/svg%3E">

    <title>화두</title>

    <script>
      try {
        if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) {
          document.documentElement.dataset.theme = 'dark';
        }
      } catch (e) {}
    </script>

    <style>
/* =========================================================
   화두 (Hwadu) — 90년대 레트로 워드(화두 97) 감성 로컬 앱
   화두 97 top chrome on a floating program window:
   navy title bar, gray menu bar, pixel toolbars, white ruler.
   The room sidebar, message log, composer and status bar stay in the
   retro Windows 2000 style, centered on pure #ffffff space.
   Text uses a crisp Korean UI sans stack so Hangul stays sharp on screen.
   ========================================================= */

:root, [data-theme="light"] {
  color-scheme: light;

  /* typography */
  --font-ui: "Apple SD Gothic Neo", "Pretendard", "Malgun Gothic", "Noto Sans CJK KR", "Noto Sans KR", "NanumGothic", sans-serif;
  --font-mono: "Courier New", Consolas, "SF Mono", monospace;
  --sidebar-w: 236px;

  /* chrome / bevels */
  --bg: #d4d0c8;
  --bg-sidebar: #d4d0c8;
  --btn-face: #d4d0c8;
  --bevel-hi: #ffffff;
  --bevel-soft: #ece9d8;
  --bevel-mid: #808080;
  --bevel-dark: #404040;
  --sunken-dark: #404040;
  --sunken-light: #ffffff;
  --sunken-shadow: rgba(0, 0, 0, .12);

  /* surfaces / text */
  --surface: #ffffff;
  --surface-2: #d4d0c8;
  --field-bg: #ffffff;
  --text: #181818;
  --muted: #4f4f4f;
  --border: #808080;
  --border-strong: #404040;
  --hover: rgba(10, 36, 106, .10);
  --hover-strong: rgba(10, 36, 106, .18);
  --focus: #000000;
  --rule: #a8a49c;
  --rule-hi: #ffffff;

  /* retro messenger accents */
  --accent: #0a246a;
  --accent-on: #ffffff;
  --accent-soft: #c3d5f2;
  --me-label: #003399;
  --other-label: #8b0000;
  --me-bg: #edf3ff;
  --me-text: #181818;
  --me-border: #7a9cc9;
  --other-bg: #ffffff;
  --other-text: #181818;
  --other-border: #a2a2a2;
  --me-strong: #0a246a;
  --other-strong: #8b0000;
  --me-sel-bg: #003399;
  --me-sel-text: #ffffff;
  --danger: #8b0000;
  --ink-btn: #d4d0c8;
  --ink-btn-text: #111111;

  /* messages */
  --notice-bg: #ffffe1;
  --notice-text: #000000;
  --toast-bg: #ffffe1;
  --toast-text: #000000;
  --shadow-hard: rgba(64, 64, 64, .20);
  --shadow-pop: rgba(0, 0, 0, .28);

  /* 화두 97 chrome */
  --hwp-title-bg: #000080;
  --hwp-title-text: #ffffff;
  --hwp-ruler-bg: #ffffff;
  --hwp-ruler-ink: #1a1a1a;
  --hwp-ruler-line: #808080;
  --hwp-pill-bg: #ffffff;
  --hwp-blue: #0000c0;
  --hwp-format-ico: #6a6a6a;
}

[data-theme="dark"] {
  color-scheme: dark;

  --bg: #2b2b2b;
  --bg-sidebar: #2b2b2b;
  --btn-face: #3a3a3a;
  --bevel-hi: #8a8a8a;
  --bevel-soft: #4a4a4a;
  --bevel-mid: #191919;
  --bevel-dark: #101010;
  --sunken-dark: #101010;
  --sunken-light: #777777;
  --sunken-shadow: rgba(0, 0, 0, .45);

  --surface: #1c1c1c;
  --surface-2: #333333;
  --field-bg: #151515;
  --text: #f2f2f2;
  --muted: #c6c6c6;
  --border: #6e6e6e;
  --border-strong: #b8b8b8;
  --hover: rgba(160, 195, 255, .12);
  --hover-strong: rgba(160, 195, 255, .22);
  --focus: #ffffff;
  --rule: #505050;
  --rule-hi: #242424;

  --accent: #4d7bc0;
  --accent-on: #ffffff;
  --accent-soft: #304766;
  --me-label: #8fb8ff;
  --other-label: #ff9c9c;
  --me-bg: #24344f;
  --me-text: #f5f5f5;
  --me-border: #587aa8;
  --other-bg: #202020;
  --other-text: #f5f5f5;
  --other-border: #6e6e6e;
  --me-strong: #24508f;
  --other-strong: #8b1a1a;
  --me-sel-bg: #4d7bc0;
  --me-sel-text: #ffffff;
  --danger: #c94a4a;
  --ink-btn: #3a3a3a;
  --ink-btn-text: #f0f0f0;

  --notice-bg: #2c2c2c;
  --notice-text: #f0f0f0;
  --toast-bg: #ffffe1;
  --toast-text: #000000;
  --shadow-hard: rgba(0, 0, 0, .50);
  --shadow-pop: rgba(0, 0, 0, .55);

  --hwp-title-bg: #000080;
  --hwp-title-text: #ffffff;
  --hwp-ruler-bg: #1c1c1c;
  --hwp-ruler-ink: #c8c8c8;
  --hwp-ruler-line: #6e6e6e;
  --hwp-pill-bg: #151515;
  --hwp-blue: #8fb8ff;
  --hwp-format-ico: #9a9a9a;
}

* { box-sizing: border-box; border-radius: 0; }
[hidden] { display: none !important; }
html, body { height: 100%; }
html { background: var(--bg); }
body {
  margin: 0;
  padding: 0;
  height: 100vh;
  height: 100dvh;
  display: grid;
  place-items: center;
  background: var(--bg);
  color: var(--text);
  font-family: var(--font-ui);
  font-size: 13px;
  font-kerning: normal;
  -webkit-font-smoothing: antialiased;
  -moz-osx-font-smoothing: grayscale;
  text-rendering: optimizeLegibility;
  overflow: hidden;
}
button, input, textarea { font-family: inherit; border-radius: 0; }
button { cursor: pointer; }
button:focus-visible, [tabindex]:focus-visible, input:focus-visible, textarea:focus-visible, a:focus-visible {
  outline: 1px dotted var(--focus);
  outline-offset: 1px;
}
::selection { background: var(--accent-soft); color: var(--text); }
.msg.me .bubble::selection { background: var(--me-sel-bg); color: var(--me-sel-text); }
.msg.other .bubble::selection { background: var(--other-strong); color: #ffffff; }

.hwp-sprite { position: absolute; width: 0; height: 0; overflow: hidden; }
.titlebar-logo, .hwp-tool svg, .ruler-corner svg {
  display: block;
  image-rendering: pixelated;
  shape-rendering: crispEdges;
}

/* ---------- classic scrollbars ---------- */
.messages, .room-list {
  scrollbar-width: auto;
  scrollbar-color: var(--btn-face) var(--bg);
}
*::-webkit-scrollbar { width: 12px; height: 12px; }
*::-webkit-scrollbar-track { background: var(--bg); border-left: 1px solid var(--bevel-mid); }
*::-webkit-scrollbar-thumb {
  background: var(--btn-face);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  border-radius: 0;
}
*::-webkit-scrollbar-corner { background: var(--bg); }

/* ---------- 편집자 / 방문자 표시 ---------- */
body:not(.editor) .editor-only { display: none !important; }
body:not(.visitor) .visitor-only { display: none !important; }

/* =========================================================
   Edge-to-edge window + title bar (frameless)
   ========================================================= */
.window {
  width: 100%;
  height: 100vh;
  height: 100dvh;
  max-width: none;
  max-height: none;
  margin: 0;
  border-radius: 0;
  position: relative;
  display: flex;
  flex-direction: column;
  box-sizing: border-box;
  padding: 5px 6px;
  background: var(--bg);
  border: 0;
  box-shadow: none;
  overflow: hidden;
}

/* 화두 97 title bar: solid Windows 95/98 navy #000080, pixel snail-cat logo */
.titlebar {
  flex: 0 0 auto;
  height: 22px;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 1px 4px;
  background: var(--hwp-title-bg);
  border-bottom: 1px solid #404040;
  color: var(--hwp-title-text);
  user-select: none;
}
.titlebar.pywebview-drag-region {
  cursor: default;
  -webkit-app-region: drag;
}
.titlebar-logo { flex: 0 0 auto; width: 16px; height: 16px; }
.titlebar-title {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  font-size: 12.5px;
  font-weight: 700;
  letter-spacing: 0;
  line-height: 1;
}
.window-controls { flex: 0 0 auto; display: flex; align-items: center; gap: 2px; -webkit-app-region: no-drag; }
.win-btn {
  width: 17px;
  height: 16px;
  display: grid;
  place-items: center;
  padding: 0 0 1px;
  background: var(--btn-face);
  color: var(--ink-btn-text);
  border: 1px solid;
  border-color: #ffffff #404040 #404040 #ffffff;
  box-shadow: inset 1px 1px 0 rgba(255, 255, 255, .35);
  font-family: var(--font-ui);
  font-size: 11px;
  font-weight: 700;
  line-height: 1;
  text-decoration: none;
}
.win-btn { -webkit-app-region: no-drag; }
.win-min:hover, .win-max:hover { background: var(--bevel-soft); }
.win-min:active, .win-max:active { border-color: #404040 #ffffff #ffffff #404040; box-shadow: none; padding: 1px 1px 0 0; }
.win-min:focus-visible, .win-max:focus-visible { outline: 1px dotted #ffffff; outline-offset: 1px; }
.win-close { cursor: pointer; }
.win-close:hover { background: #e6b8b8; color: #111111; }
.win-close:active { border-color: #404040 #ffffff #ffffff #404040; box-shadow: none; padding: 1px 1px 0 0; }
.win-close:focus-visible { outline: 1px dotted #ffffff; outline-offset: 1px; }

/* =========================================================
   화두 97 chrome — menu bar · icon toolbar · format bar
   ========================================================= */
.menubar {
  flex: 0 0 auto;
  height: 23px;
  display: flex;
  align-items: stretch;
  padding: 0 1px;
  background: var(--bg);
  border-bottom: 1px solid var(--bevel-mid);
  box-shadow: 0 1px 0 var(--bevel-hi);
  position: relative;
  z-index: 30;
  user-select: none;
  overflow-x: auto;
  overflow-y: hidden;
  scrollbar-width: none;
}
.menubar::-webkit-scrollbar { display: none; }
.menu-item {
  flex: 0 0 auto;
  height: 21px;
  margin: 1px 0;
  padding: 0 7px;
  display: inline-flex;
  align-items: center;
  background: transparent;
  color: var(--text);
  border: 1px solid transparent;
  font-size: 12px;
  font-weight: 500;
  letter-spacing: 0;
  white-space: nowrap;
  cursor: default;
}

.hwp-toolbar {
  flex: 0 0 auto;
  min-height: 28px;
  display: flex;
  align-items: center;
  gap: 0;
  padding: 2px 4px;
  background: var(--bg);
  border-bottom: 1px solid var(--bevel-mid);
  box-shadow: 0 1px 0 var(--bevel-hi);
  overflow: hidden;
}
.tb-grip {
  flex: 0 0 auto;
  width: 6px;
  height: 20px;
  margin-right: 3px;
  background: linear-gradient(90deg,
    transparent 0 1px, var(--bevel-hi) 1px 2px, transparent 2px 3px,
    var(--bevel-mid) 3px 4px, transparent 4px 5px, var(--bevel-dark) 5px 6px);
}
.tb-sep {
  flex: 0 0 auto;
  width: 2px;
  height: 19px;
  margin: 0 3px;
  border-left: 1px solid var(--bevel-mid);
  border-right: 1px solid var(--bevel-hi);
}
.hwp-tool {
  flex: 0 0 auto;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  padding: 0;
  background: transparent;
  color: var(--text);
  border: 1px solid transparent;
  cursor: default;
}
.hwp-tool svg { width: 16px; height: 16px; }
.hwp-tool:hover {
  background: var(--btn-face);
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
}
.hwp-tool:active {
  border-color: var(--bevel-dark) var(--bevel-hi) var(--bevel-hi) var(--bevel-dark);
  padding: 1px 0 0 1px;
}
.hwp-tool.dec { pointer-events: none; }

.hwp-formatbar {
  flex: 0 0 auto;
  height: 28px;
  display: flex;
  align-items: center;
  gap: 2px;
  padding: 2px 5px;
  background: var(--bg);
  border-bottom: 1px solid var(--bevel-dark);
  box-shadow: 0 1px 0 var(--bevel-hi);
  color: var(--text);
  font-size: 11.5px;
  white-space: nowrap;
  overflow: hidden;
  user-select: none;
}
.fmt-pill {
  flex: 0 0 auto;
  height: 19px;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 0 4px;
  background: var(--hwp-pill-bg);
  color: var(--text);
  border: 1px solid;
  border-color: var(--bevel-mid) var(--bevel-hi) var(--bevel-hi) var(--bevel-mid);
  font-size: 11.5px;
  line-height: 1;
  white-space: nowrap;
}
.fmt-style-ico { font-weight: 900; color: var(--hwp-format-ico); font-size: 11px; line-height: 1; }
.fmt-g { font-weight: 800; color: var(--hwp-blue); font-size: 11px; line-height: 1; }
.fmt-T { font-family: Georgia, "Times New Roman", serif; font-size: 12px; font-weight: 700; }
.fmt-caret {
  width: 0;
  height: 0;
  margin-left: 1px;
  border-left: 3px solid transparent;
  border-right: 3px solid transparent;
  border-top: 4px solid var(--text);
}
.fmt-item {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 0 3px;
  font-size: 11.5px;
  line-height: 1;
  white-space: nowrap;
}
.fmt-item svg { width: 12px; height: 12px; display: block; }
.fmt-chars { flex: 0 0 auto; display: inline-flex; align-items: center; gap: 1px; }
.fmt-ch {
  width: 18px;
  height: 19px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  line-height: 1;
  color: var(--text);
}
.fc-b { font-weight: 900; }
.fc-i { font-style: italic; font-family: Georgia, "Times New Roman", serif; font-weight: 700; }
.fc-u { text-decoration: underline; text-underline-offset: 2px; }
.fc-c { gap: 2px; }
.fc-c i { display: inline-block; width: 6px; height: 6px; background: var(--text); }
.fmt-aligns { flex: 0 0 auto; display: inline-flex; align-items: center; gap: 1px; }
.fmt-align {
  width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  border: 1px solid transparent;
  color: var(--text);
}
.fmt-align svg { width: 12px; height: 12px; display: block; }
.fmt-align.on {
  background: var(--hwp-pill-bg);
  border-color: var(--bevel-mid) var(--bevel-hi) var(--bevel-hi) var(--bevel-mid);
}

/* 화두 97 horizontal ruler — white track, ticks, 0 · 5 · 10 · 15 */
.hwp-ruler {
  flex: 0 0 auto;
  height: 18px;
  display: flex;
  align-items: stretch;
  background: var(--hwp-ruler-bg);
  border-top: 1px solid var(--hwp-ruler-line);
  border-bottom: 1px solid var(--hwp-ruler-ink);
  overflow: hidden;
  user-select: none;
}
.ruler-corner {
  flex: 0 0 auto;
  width: 22px;
  display: grid;
  place-items: center;
  background: var(--bg);
  border-right: 1px solid var(--hwp-ruler-line);
  box-shadow: inset 1px 1px 0 var(--bevel-hi), inset -1px -1px 0 var(--bevel-mid);
}
.ruler-corner svg { width: 12px; height: 12px; }
.ruler-track {
  position: relative;
  flex: 1 1 auto;
  min-width: 0;
  height: 100%;
  background-color: var(--hwp-ruler-bg);
  background-image:
    repeating-linear-gradient(90deg, var(--hwp-ruler-ink) 0 1px, transparent 1px 50px),
    repeating-linear-gradient(90deg, var(--hwp-ruler-ink) 0 1px, transparent 1px 25px),
    repeating-linear-gradient(90deg, var(--hwp-ruler-ink) 0 1px, transparent 1px 5px);
  background-size: 100% 11px, 100% 8px, 100% 5px;
  background-position: left bottom, left bottom, left bottom;
  background-repeat: no-repeat;
}
.ruler-num {
  position: absolute;
  top: 0;
  transform: translateX(-50%);
  font-family: "Tahoma", "Apple SD Gothic Neo", "Malgun Gothic", sans-serif;
  font-size: 8.5px;
  line-height: 9px;
  font-weight: 700;
  letter-spacing: 0;
  color: var(--hwp-ruler-ink);
}
.ruler-tri {
  position: absolute;
  top: 1px;
  width: 0;
  height: 0;
  border-left: 3px solid transparent;
  border-right: 3px solid transparent;
  border-top: 4px solid var(--hwp-ruler-ink);
}
.ruler-indent { position: absolute; top: 0; width: 7px; height: 17px; }
.ruler-indent::before, .ruler-indent::after {
  content: "";
  position: absolute;
  left: 0;
  border-left: 3.5px solid transparent;
  border-right: 3.5px solid transparent;
}
.ruler-indent::before { top: 1px; border-top: 8px solid var(--hwp-ruler-ink); }
.ruler-indent::after { bottom: 0; border-bottom: 8px solid var(--hwp-ruler-ink); }

.app {
  position: relative;
  flex: 1 1 auto;
  min-height: 0;
  display: flex;
  overflow: hidden;
  background: var(--bg);
}

/* ---------- classic status bar ---------- */
.statusbar {
  flex: 0 0 auto;
  height: 24px;
  display: flex;
  align-items: stretch;
  gap: 3px;
  padding: 2px 2px 0;
  background: var(--bg);
  border-top: 1px solid var(--bevel-hi);
  box-shadow: 0 -1px 0 var(--bevel-mid);
  color: var(--text);
  font-size: 11.5px;
  line-height: 1;
}
.status-item {
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 0 7px;
  background: var(--bg);
  border: 1px solid;
  border-color: var(--sunken-dark) var(--sunken-light) var(--sunken-light) var(--sunken-dark);
  white-space: nowrap;
}
.status-online { flex: 0 0 auto; font-weight: 700; }
.status-dot {
  width: 7px;
  height: 7px;
  flex: 0 0 auto;
  display: inline-block;
  background: #12a516;
  border: 1px solid #075b0a;
  box-shadow: inset 1px 1px 0 #7dff7d;
}
.status-message { flex: 1 1 auto; overflow: hidden; text-overflow: ellipsis; color: var(--muted); }
.status-clock { flex: 0 0 auto; font-family: var(--font-ui); font-weight: 700; letter-spacing: .02em; }

/* =========================================================
   Sidebar — memo room list only (create/import live in the toolbar)
   ========================================================= */
.sidebar {
  flex: 0 0 var(--sidebar-w);
  width: var(--sidebar-w);
  height: 100%;
  position: relative;
  z-index: 2;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--bg-sidebar);
  border-right: 1px solid var(--bevel-dark);
  box-shadow: 1px 0 0 var(--bevel-hi);
  transition: margin-left .12s linear;
}
.app.collapsed .sidebar { margin-left: calc(var(--sidebar-w) * -1); }

.icon-btn {
  width: 26px;
  height: 26px;
  flex: 0 0 auto;
  display: grid;
  place-items: center;
  padding: 0;
  background: var(--btn-face);
  color: var(--text);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  box-shadow: inset 1px 1px 0 var(--bevel-soft);
  cursor: pointer;
}
.icon-btn:hover { background: var(--bevel-soft); }
.icon-btn:active {
  border-color: var(--bevel-dark) var(--bevel-hi) var(--bevel-hi) var(--bevel-dark);
  box-shadow: none;
  padding: 1px 0 0 1px;
}
.icon-btn svg { width: 15px; height: 15px; display: block; }

.room-list {
  flex: 1 1 auto;
  min-height: 0;
  margin: 7px 7px 5px;
  padding: 3px;
  overflow-y: auto;
  background: var(--surface);
  border: 2px solid;
  border-color: var(--sunken-dark) var(--sunken-light) var(--sunken-light) var(--sunken-dark);
  box-shadow: inset 1px 1px 0 var(--sunken-shadow);
}
.room-item {
  display: flex;
  align-items: center;
  gap: 5px;
  margin: 0 0 2px;
  padding: 7px 6px;
  background: transparent;
  color: var(--text);
  border: 1px solid transparent;
  cursor: pointer;
  transition: none;
}
.room-item:hover { background: #e8eefc; color: #181818; }
.room-item.active {
  background: #0a246a;
  color: #ffffff;
  border-color: #0a246a;
}
.room-item:focus-visible { outline: 1px dotted var(--focus); outline-offset: -3px; }
.room-item.active:focus-visible { outline-color: #ffffff; }
.room-item-main { flex: 1 1 auto; min-width: 0; }
.room-name {
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  color: inherit;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0;
  line-height: 1.35;
}
.room-sub {
  margin-top: 2px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  color: var(--muted);
  font-size: 11.5px;
  letter-spacing: 0;
}
.room-item:hover .room-sub { color: #3b4b6b; }
.room-item.active .room-name { color: #ffffff; }
.room-item.active .room-sub { color: #dce6fb; }
.room-tools { flex: 0 0 auto; display: flex; gap: 2px; opacity: 0; transition: none; }
.room-item:hover .room-tools, .room-item:focus-within .room-tools { opacity: 1; }
.room-item.active .room-tools { opacity: .65; }
.room-item.active:hover .room-tools { opacity: 1; }
.room-empty {
  padding: 12px 9px;
  color: var(--text);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-line;
}
.mini-btn {
  width: 21px;
  height: 21px;
  display: grid;
  place-items: center;
  padding: 0;
  background: var(--btn-face);
  color: var(--ink-btn-text);
  border: 1px solid;
  border-color: #ffffff #404040 #404040 #ffffff;
  box-shadow: none;
  cursor: pointer;
}
.mini-btn:hover { background: var(--bevel-soft); }
.mini-btn:active { border-color: #404040 #ffffff #ffffff #404040; }
.mini-btn.danger:hover { background: #f2d2d2; color: #8b0000; }
.mini-btn svg { width: 11px; height: 11px; display: block; }
.room-rename {
  flex: 1 1 auto;
  width: auto;
  min-width: 0;
  padding: 3px 5px;
  background: #ffffff;
  color: #181818;
  border: 2px solid;
  border-color: #404040 #ffffff #ffffff #404040;
  outline: none;
  font-size: 13px;
  font-weight: 600;
}

.backdrop { display: none; }

/* =========================================================
   Main / toolbar
   ========================================================= */
.main {
  flex: 1 1 auto;
  min-width: 0;
  min-height: 0;
  height: 100%;
  position: relative;
  display: flex;
  flex-direction: column;
  background: var(--bg);
}
.topbar {
  flex: 0 0 auto;
  min-height: 36px;
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 3px 6px 3px 5px;
  background: var(--bg);
}
.room-head { flex: 1 1 auto; min-width: 0; padding: 0 2px; }
.room-title {
  max-width: min(32vw, 260px);
  padding: 1px 3px;
  margin-left: -3px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  color: var(--text);
  font-size: 14px;
  font-weight: 700;
  letter-spacing: 0;
  line-height: 1.3;
  cursor: text;
}
.room-title:hover { background: var(--hover); }
body:not(.editor) .room-title { cursor: default; }
body:not(.editor) .room-title:hover { background: transparent; }
.room-title-input {
  width: min(32vw, 240px);
  margin-left: -3px;
  padding: 1px 3px;
  background: var(--field-bg);
  color: var(--text);
  border: 2px solid;
  border-color: var(--sunken-dark) var(--sunken-light) var(--sunken-light) var(--sunken-dark);
  outline: none;
  font-size: 14px;
  font-weight: 700;
}
.room-meta {
  margin-top: 1px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  color: var(--muted);
  font-size: 11.5px;
  letter-spacing: 0;
  line-height: 1.25;
}
.ghost-btn, .solid-btn {
  min-height: 28px;
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 7px;
  background: var(--btn-face);
  color: var(--text);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  box-shadow: inset 1px 1px 0 var(--bevel-soft);
  font-size: 12px;
  font-weight: 700;
  white-space: nowrap;
  cursor: pointer;
}
.ghost-btn:hover, .solid-btn:hover { background: var(--bevel-soft); }
.ghost-btn:active, .solid-btn:active {
  border-color: var(--bevel-dark) var(--bevel-hi) var(--bevel-hi) var(--bevel-dark);
  box-shadow: none;
  padding: 3px 5px 1px 7px;
}
.ghost-btn svg, .solid-btn svg { width: 12px; height: 12px; display: block; flex: 0 0 auto; }
.solid-btn { font-weight: 800; }

/* ---------- 권한 / 오류 안내 ---------- */
.notice-wrap { flex: 0 0 auto; padding: 4px 5px 0; }
.notice {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 6px 7px;
  background: var(--notice-bg);
  color: var(--notice-text);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  border-left: 4px solid var(--other-strong);
  box-shadow: 1px 1px 0 var(--shadow-hard);
}
.notice-text { flex: 1 1 auto; min-width: 0; }
.notice-title { display: block; margin-bottom: 3px; font-size: 13px; font-weight: 700; }
.notice-body { margin: 0; font-size: 12px; line-height: 1.6; word-break: keep-all; }
.notice-code {
  margin: 5px 0 0;
  padding: 5px 6px;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  background: var(--field-bg);
  color: var(--text);
  border: 2px solid;
  border-color: var(--sunken-dark) var(--sunken-light) var(--sunken-light) var(--sunken-dark);
  font-family: var(--font-mono);
  font-size: 11px;
  line-height: 1.55;
}
.notice-actions { flex: 0 0 auto; display: flex; flex-direction: column; gap: 3px; }

/* =========================================================
   Message log — sunken white classic messenger area
   ========================================================= */
.messages {
  flex: 1 1 auto;
  min-height: 0;
  margin: 0 5px 0;
  padding: 8px 10px 72px;
  overflow-y: auto;
  background: var(--surface);
  border: 2px solid;
  border-color: var(--sunken-dark) var(--sunken-light) var(--sunken-light) var(--sunken-dark);
  box-shadow: inset 1px 1px 0 var(--sunken-shadow);
}
.messages-inner { min-height: 100%; display: flex; flex-direction: column; }

.date-chip {
  align-self: stretch;
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 10px 0 6px;
  padding: 0;
  background: none;
  color: var(--muted);
  border: 0;
  font-size: 11.5px;
  font-weight: 600;
  letter-spacing: .01em;
  white-space: nowrap;
}
.date-chip::before, .date-chip::after {
  content: "";
  flex: 1 1 auto;
  height: 1px;
  background: var(--rule);
  box-shadow: 0 1px 0 var(--rule-hi);
}
.empty-state {
  margin: auto;
  padding: 18px 0 36px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
  color: var(--muted);
  text-align: center;
}
.empty-title { color: var(--text); font-size: 13.5px; font-weight: 700; }
.empty-note { color: var(--muted); font-size: 12.5px; line-height: 1.6; }
.empty-keys { display: flex; flex-wrap: wrap; justify-content: center; gap: 6px 12px; font-size: 11.5px; }
kbd {
  display: inline-block;
  margin: 0 2px;
  padding: 1px 4px;
  background: var(--btn-face);
  color: var(--text);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 700;
  line-height: 1.15;
}

.msg { display: flex; margin-top: 2px; }
.msg.me { justify-content: flex-end; }
.msg.other { justify-content: flex-start; }
.msg.group-start { margin-top: 11px; }
.msg-inner { position: relative; max-width: 84%; min-width: 0; display: flex; flex-direction: column; }
.msg.me .msg-inner { align-items: flex-end; }
.msg.other .msg-inner { align-items: flex-start; }
.msg-label {
  margin: 0 1px 3px;
  color: var(--other-label);
  font-size: 12px;
  font-weight: 700;
  letter-spacing: 0;
  line-height: 1.25;
}
.msg.me .msg-label { color: var(--me-label); text-align: right; }
.msg.other .msg-label { color: var(--other-label); }

/* crisp 1px-bordered message blocks — no rounded SaaS bubbles */
.bubble {
  position: relative;
  max-width: 100%;
  padding: 7px 10px 8px;
  color: var(--other-text);
  background: var(--other-bg);
  border: 1px solid var(--other-border);
  font-size: 14px;
  line-height: 1.65;
  letter-spacing: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: break-word;
  box-shadow: 1px 1px 0 rgba(0, 0, 0, .10);
}
.msg.me .bubble {
  background: var(--me-bg);
  color: var(--me-text);
  border-color: var(--me-border);
  border-left: 3px solid var(--me-label);
}
.msg.other .bubble {
  background: var(--other-bg);
  color: var(--other-text);
  border-color: var(--other-border);
  border-left: 3px solid var(--other-label);
}
.bubble-text { white-space: pre-wrap; }

.msg-actions {
  position: absolute;
  top: 100%;
  z-index: 5;
  display: flex;
  padding-top: 2px;
  opacity: 0;
  pointer-events: none;
  transition: none;
}
.msg.me .msg-actions { right: 0; justify-content: flex-end; }
.msg.other .msg-actions { left: 0; justify-content: flex-start; }
.msg-actions-inner {
  display: flex;
  gap: 0;
  padding: 1px;
  background: var(--btn-face);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  box-shadow: 1px 1px 0 var(--shadow-hard);
  white-space: nowrap;
}
.msg:hover .msg-actions, .msg:focus-within .msg-actions, .msg.show-actions .msg-actions { opacity: 1; pointer-events: auto; }
.act {
  padding: 3px 7px;
  background: transparent;
  color: var(--text);
  border: 0;
  font-size: 11px;
  font-weight: 700;
  white-space: nowrap;
  cursor: pointer;
}
.act:hover { background: #0a246a; color: #ffffff; }
.act.danger:hover { background: var(--other-strong); color: #ffffff; }

.msg.editing .msg-inner { width: 82%; }
.bubble.editing {
  width: 100%;
  padding: 4px;
  background: var(--surface) !important;
  color: var(--text) !important;
  border: 2px solid var(--accent) !important;
  box-shadow: none;
}
.edit-input {
  display: block;
  width: 100%;
  min-height: 24px;
  max-height: 220px;
  padding: 2px 4px;
  overflow-y: auto;
  resize: none;
  background: transparent;
  color: var(--text);
  border: 0;
  outline: none;
  font-size: 14px;
  line-height: 1.65;
  letter-spacing: 0;
}
.edit-bar { display: flex; align-items: center; justify-content: flex-end; gap: 4px; padding: 4px 1px 1px; }
.edit-hint { margin-right: auto; padding-left: 3px; color: var(--muted); font-size: 11px; white-space: nowrap; }
.edit-btn {
  padding: 3px 9px;
  background: var(--btn-face);
  color: var(--text);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  box-shadow: inset 1px 1px 0 var(--bevel-soft);
  font-size: 11.5px;
  font-weight: 700;
  cursor: pointer;
}
.edit-btn:hover { background: var(--bevel-soft); }
.edit-btn:active { border-color: var(--bevel-dark) var(--bevel-hi) var(--bevel-hi) var(--bevel-dark); box-shadow: none; }
.edit-btn.primary { background: var(--accent); color: var(--accent-on); }
.edit-btn.primary:hover { filter: brightness(1.08); }

/* =========================================================
   Composer — sunken textarea + chunky beveled controls
   ========================================================= */
.composer-wrap {
  flex: 0 0 auto;
  padding: 5px;
  background: var(--bg);
  border-top: 1px solid var(--bevel-dark);
  box-shadow: inset 0 1px 0 var(--bevel-hi);
}
.composer {
  padding: 0;
  background: transparent;
  border: 0;
  box-shadow: none;
}
#input {
  display: block;
  width: 100%;
  min-height: 34px;
  max-height: 220px;
  padding: 4px 6px;
  overflow-y: hidden;
  resize: none;
  background: var(--field-bg);
  color: var(--text);
  border: 2px solid;
  border-color: var(--sunken-dark) var(--sunken-light) var(--sunken-light) var(--sunken-dark);
  box-shadow: inset 1px 1px 0 var(--sunken-shadow);
  outline: none;
  font-size: 14px;
  line-height: 1.6;
  letter-spacing: 0;
}
#input::placeholder { color: var(--muted); opacity: .85; }
#input:focus { box-shadow: inset 1px 1px 0 var(--sunken-shadow), 0 0 0 1px var(--accent); }
.composer-bar { display: flex; align-items: center; gap: 5px; margin-top: 4px; }
.speaker-switch {
  flex: 0 0 auto;
  display: inline-flex;
  gap: 0;
  padding: 1px;
  background: var(--bg);
  border: 2px solid;
  border-color: var(--sunken-dark) var(--sunken-light) var(--sunken-light) var(--sunken-dark);
}
.spk {
  max-width: 104px;
  padding: 3px 9px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  background: transparent;
  color: var(--text);
  border: 2px solid transparent;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.spk:hover { background: var(--hover); }
.spk.me[aria-selected="true"] {
  background: var(--me-strong);
  color: #ffffff;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
}
.spk.other[aria-selected="true"] {
  background: var(--other-strong);
  color: #ffffff;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
}
.hint {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
  color: var(--muted);
  font-size: 10.5px;
  letter-spacing: 0;
  text-align: center;
}
.send-btn {
  flex: 0 0 auto;
  min-height: 28px;
  margin-left: auto;
  padding: 2px 10px;
  white-space: nowrap;
  background: var(--btn-face);
  color: var(--text);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  box-shadow: inset 1px 1px 0 var(--bevel-soft);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.send-btn:hover { background: var(--bevel-soft); }
.send-btn.other { color: var(--other-label); }
.send-btn:active {
  border-color: var(--bevel-dark) var(--bevel-hi) var(--bevel-hi) var(--bevel-dark);
  box-shadow: none;
  padding: 3px 9px 1px 11px;
}
.send-btn:disabled { color: var(--muted); opacity: .62; cursor: default; }

/* ---------- 읽기 전용 안내 (방문자) ---------- */
.readonly-wrap {
  flex: 0 0 auto;
  padding: 5px;
  background: var(--bg);
  border-top: 1px solid var(--bevel-dark);
  box-shadow: inset 0 1px 0 var(--bevel-hi);
}
.readonly-bar {
  padding: 7px 8px;
  background: var(--notice-bg);
  color: var(--notice-text);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  text-align: center;
  font-size: 12.5px;
  letter-spacing: 0;
}
.readonly-bar a { color: #000080; font-weight: 700; text-decoration: underline; }
[data-theme="dark"] .readonly-bar a { color: #a9c8ff; }

/* ---------- 토스트 / 모달 ---------- */
.toast {
  position: fixed;
  left: 50%;
  bottom: 70px;
  z-index: 200;
  padding: 5px 9px;
  background: var(--toast-bg);
  color: var(--toast-text);
  border: 1px solid #000000;
  box-shadow: 2px 2px 0 rgba(0, 0, 0, .35);
  font-size: 12.5px;
  font-weight: 700;
  white-space: nowrap;
  opacity: 0;
  pointer-events: none;
  transform: translate(-50%, 6px);
  transition: opacity .12s linear, transform .12s linear;
}
.toast.show { opacity: 1; transform: translate(-50%, 0); }
.modal-layer {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: grid;
  place-items: center;
  padding: 18px;
  background: rgba(0, 0, 0, .42);
}
.modal {
  width: min(100%, 340px);
  padding: 12px;
  background: var(--bg);
  color: var(--text);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  box-shadow: 3px 3px 0 rgba(0, 0, 0, .38);
}
.modal h3 { margin: 0 0 6px; font-size: 14px; font-weight: 700; letter-spacing: 0; }
.modal p { margin: 0 0 10px; color: var(--text); font-size: 12.5px; line-height: 1.6; word-break: keep-all; }
.modal label { display: block; margin: 8px 0 3px; color: var(--muted); font-size: 12px; }
.modal input[type="text"] {
  width: 100%;
  padding: 4px 6px;
  background: var(--field-bg);
  color: var(--text);
  border: 2px solid;
  border-color: var(--sunken-dark) var(--sunken-light) var(--sunken-light) var(--sunken-dark);
  outline: none;
  font-size: 13px;
}
.modal input[type="text"]:focus { box-shadow: 0 0 0 1px var(--accent); }
.modal-actions { display: flex; justify-content: flex-end; gap: 5px; margin-top: 12px; }
.btn {
  padding: 4px 11px;
  background: var(--btn-face);
  color: var(--text);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  box-shadow: inset 1px 1px 0 var(--bevel-soft);
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}
.btn:hover { background: var(--bevel-soft); }
.btn:active { border-color: var(--bevel-dark) var(--bevel-hi) var(--bevel-hi) var(--bevel-dark); box-shadow: none; }
.btn.primary { background: var(--accent); color: var(--accent-on); }
.btn.primary:hover { filter: brightness(1.08); }
.btn.danger { background: var(--other-strong); color: #ffffff; }
.btn.danger:hover { filter: brightness(1.1); }

/* =========================================================
   Responsive — edge-to-edge window
   ========================================================= */
@media (max-width: 900px) {
  .ghost-btn .btn-label { display: none; }
  .ghost-btn { padding: 3px 5px; }
  .hint { display: none; }
}
@media (max-width: 760px) {
  .window { padding: 4px 5px; }
  .sidebar {
    position: absolute;
    top: 4px;
    bottom: 4px;
    left: 5px;
    width: min(280px, calc(100% - 44px));
    height: 100%;
    z-index: 50;
    margin-left: 0;
    transform: translateX(0);
    transition: transform .16s linear;
    box-shadow: 3px 0 0 rgba(0, 0, 0, .25);
  }
  .app.collapsed .sidebar { margin-left: 0; transform: translateX(-110%); box-shadow: none; }
  .backdrop {
    display: block;
    position: absolute;
    inset: 4px 5px;
    z-index: 45;
    background: rgba(0, 0, 0, .34);
    opacity: 0;
    pointer-events: none;
    transition: opacity .15s linear;
  }
  .app:not(.collapsed) .backdrop { opacity: 1; pointer-events: auto; }
  .hwp-toolbar { flex-wrap: wrap; row-gap: 1px; padding: 2px 3px; }
  .hwp-tool { width: 25px; height: 25px; }
  .hwp-tool svg { width: 16px; height: 16px; }
  .hwp-formatbar { display: none; }
  .topbar { min-height: 34px; padding: 2px 4px; gap: 4px; }
  .room-title { max-width: 44vw; font-size: 14px; }
  .room-title-input { width: 44vw; font-size: 14px; }
  .notice-wrap { padding: 4px 4px 0; }
  .notice { flex-direction: column; gap: 5px; }
  .notice-actions { flex-direction: row; justify-content: flex-end; }
  .messages { margin: 0 4px 0; padding: 8px 8px 68px; }
  .msg-inner { max-width: 90%; }
  .msg.editing .msg-inner { width: 90%; }
  .composer-wrap, .readonly-wrap { padding: 4px; }
  .room-tools { opacity: 1; }
  .statusbar { font-size: 11px; }
  .spk { max-width: 86px; }
}
@media (hover: none) {
  .room-tools { opacity: 1; }
}

/* =========================================================
   로컬 앱 전용 — 종료 화면 / 창 닫기 버튼
   ========================================================= */
.win-close { appearance: none; -webkit-appearance: none; font-family: var(--font-ui); }
.goodbye {
  width: min(420px, 100%);
  padding: 16px 18px;
  background: var(--bg);
  color: var(--text);
  border: 2px solid;
  border-color: var(--bevel-hi) var(--bevel-dark) var(--bevel-dark) var(--bevel-hi);
  box-shadow: 3px 3px 0 rgba(0, 0, 0, .38);
}
.goodbye-title {
  margin-bottom: 8px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--bevel-mid);
  box-shadow: 0 1px 0 var(--bevel-hi);
  font-size: 14px;
  font-weight: 700;
}
.goodbye-note { font-size: 12.5px; line-height: 1.65; white-space: pre-line; word-break: keep-all; }

    </style>
</head>

<body class="editor">

<!-- pixel sprites: 화두 97 pixel snail-cat logo + ruler corner -->
<svg class="hwp-sprite" width="0" height="0" aria-hidden="true" focusable="false">
  <symbol id="hwp-logo" viewBox="0 0 16 16">
    <!-- 16×16 pixel cat-snail: white cat head facing left + golden spiral shell + curly tail -->
    <g fill="#8a5a14"><rect x="10" y="2" width="3" height="1"/><rect x="9" y="3" width="1" height="1"/><rect x="13" y="3" width="1" height="1"/><rect x="8" y="4" width="1" height="1"/><rect x="14" y="4" width="1" height="1"/><rect x="7" y="5" width="1" height="1"/><rect x="15" y="5" width="1" height="1"/><rect x="7" y="6" width="1" height="1"/><rect x="15" y="6" width="1" height="1"/><rect x="7" y="7" width="1" height="1"/><rect x="15" y="7" width="1" height="1"/><rect x="7" y="8" width="1" height="1"/><rect x="15" y="8" width="1" height="1"/><rect x="8" y="9" width="1" height="1"/><rect x="14" y="9" width="1" height="1"/><rect x="9" y="10" width="5" height="1"/></g>
    <g fill="#f0c040"><rect x="10" y="3" width="3" height="1"/><rect x="9" y="4" width="1" height="1"/><rect x="11" y="4" width="3" height="1"/><rect x="8" y="5" width="1" height="1"/><rect x="14" y="5" width="1" height="1"/><rect x="8" y="6" width="1" height="1"/><rect x="10" y="6" width="3" height="1"/><rect x="14" y="6" width="1" height="1"/><rect x="8" y="7" width="1" height="1"/><rect x="10" y="7" width="1" height="1"/><rect x="12" y="7" width="3" height="1"/><rect x="8" y="8" width="1" height="1"/><rect x="12" y="8" width="3" height="1"/><rect x="9" y="9" width="5" height="1"/></g>
    <g fill="#c98a1e"><rect x="9" y="5" width="5" height="1"/><rect x="9" y="6" width="1" height="1"/><rect x="13" y="6" width="1" height="1"/><rect x="9" y="7" width="1" height="1"/><rect x="11" y="7" width="1" height="1"/><rect x="9" y="8" width="3" height="1"/></g>
    <g fill="#fff0a8"><rect x="10" y="4" width="1" height="1"/></g>
    <g fill="#101820"><rect x="1" y="4" width="1" height="1"/><rect x="5" y="4" width="1" height="1"/><rect x="0" y="5" width="1" height="1"/><rect x="2" y="5" width="1" height="1"/><rect x="4" y="5" width="1" height="1"/><rect x="6" y="5" width="1" height="1"/><rect x="1" y="6" width="1" height="1"/><rect x="5" y="6" width="1" height="1"/><rect x="0" y="7" width="1" height="1"/><rect x="6" y="7" width="1" height="1"/><rect x="0" y="8" width="1" height="1"/><rect x="2" y="8" width="1" height="1"/><rect x="4" y="8" width="1" height="1"/><rect x="6" y="8" width="1" height="1"/><rect x="0" y="9" width="1" height="1"/><rect x="6" y="9" width="1" height="1"/><rect x="1" y="10" width="1" height="1"/><rect x="5" y="10" width="1" height="1"/><rect x="14" y="10" width="1" height="1"/><rect x="2" y="11" width="3" height="1"/><rect x="14" y="11" width="1" height="1"/><rect x="1" y="13" width="1" height="1"/><rect x="15" y="13" width="1" height="1"/><rect x="1" y="14" width="1" height="1"/><rect x="15" y="14" width="1" height="1"/><rect x="2" y="15" width="14" height="1"/></g>
    <g fill="#ffffff"><rect x="1" y="5" width="1" height="1"/><rect x="5" y="5" width="1" height="1"/><rect x="2" y="6" width="3" height="1"/><rect x="1" y="7" width="5" height="1"/><rect x="1" y="8" width="1" height="1"/><rect x="3" y="8" width="1" height="1"/><rect x="5" y="8" width="1" height="1"/><rect x="2" y="9" width="4" height="1"/><rect x="5" y="11" width="9" height="1"/><rect x="2" y="12" width="13" height="1"/><rect x="2" y="13" width="13" height="1"/></g>
    <g fill="#f4a6b0"><rect x="1" y="9" width="1" height="1"/></g>
    <g fill="#cfd6e4"><rect x="2" y="10" width="3" height="1"/><rect x="15" y="10" width="1" height="1"/><rect x="15" y="11" width="1" height="1"/><rect x="15" y="12" width="1" height="1"/><rect x="2" y="14" width="13" height="1"/></g>
  </symbol>
  <symbol id="hwp-ruler-corner" viewBox="0 0 12 12">
    <path fill="#0000a0" d="M1 1h6l2 2v7h-2v1H1z"/>
    <path fill="#ffffff" d="M2 2h4l2 2v6H2z"/>
    <path fill="#0000a0" d="M2 2h4v2H4v5H2z"/>
  </symbol>
</svg>

<div class="window" id="icqWindow">
  <!-- 화두 97 title bar -->
  <div class="titlebar pywebview-drag-region" id="hwpTitlebar">
    <svg class="titlebar-logo" viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true" focusable="false"><use href="#hwp-logo"></use></svg>
    <span class="titlebar-title" id="hwpFilename">noname01.hwp</span>
    <div class="window-controls">
      <button class="win-btn win-min" id="winMinBtn" type="button" title="최소화" aria-label="최소화">_</button>
      <button class="win-btn win-max" id="winMaxBtn" type="button" title="최대화·되돌리기" aria-label="최대화·되돌리기">□</button>
      <button class="win-btn win-close" id="winCloseBtn" type="button" title="화두 종료" aria-label="화두 종료">×</button>
    </div>
  </div>

  <!-- 화두 97 menu bar (decorative labels only, no dropdowns) -->
  <div class="menubar" id="hwpMenubar" aria-hidden="true">
    <span class="menu-item">파일</span>
    <span class="menu-item">편집</span>
    <span class="menu-item">보기</span>
    <span class="menu-item">입력</span>
    <span class="menu-item">모양</span>
    <span class="menu-item">도구</span>
    <span class="menu-item">표</span>
    <span class="menu-item">창</span>
    <span class="menu-item">도움말</span>
  </div>

  <!-- 화두 97 icon toolbar -->
  <div class="hwp-toolbar" role="toolbar" aria-label="화두 97 도구 상자">
    <span class="tb-grip" aria-hidden="true"></span>
    <button class="hwp-tool editor-only" id="newDocBtn" type="button" title="새 메모" aria-label="새 메모"></button>
    <button class="hwp-tool" id="exportBtn" type="button" title=".md 저장" aria-label=".md 저장"></button>
    <span class="tb-sep" aria-hidden="true"></span>
    <span class="hwp-tool dec" aria-hidden="true" title="프린터">
      <svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true">
        <path fill="#000" d="M4 1h8v4H4z"/>
        <path fill="#fff" d="M5 2h6v3H5z"/>
        <rect x="1" y="5" width="14" height="6" fill="#000"/>
        <rect x="2" y="6" width="12" height="4" fill="#c0c0c0"/>
        <rect x="10" y="7" width="2" height="1" fill="#008000"/>
        <path fill="#000" d="M4 10h8v5H4z"/>
        <path fill="#fff" d="M5 11h6v3H5z"/>
        <rect x="6" y="12" width="4" height="1" fill="#000080"/>
      </svg>
    </span>
    <span class="hwp-tool dec" aria-hidden="true" title="인쇄 미리보기">
      <svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true">
        <path fill="#000" d="M1 2h14v10H1z"/>
        <rect x="2" y="3" width="12" height="8" fill="#000080"/>
        <rect x="4" y="4" width="6" height="1" fill="#fff"/>
        <rect x="4" y="6" width="5" height="1" fill="#fff"/>
        <rect x="4" y="8" width="7" height="1" fill="#fff"/>
        <rect x="5" y="12" width="6" height="2" fill="#000"/>
        <rect x="3" y="14" width="10" height="1" fill="#000"/>
      </svg>
    </span>
    <span class="hwp-tool dec" aria-hidden="true" title="차트">
      <svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true">
        <rect x="1" y="1" width="1" height="14" fill="#000"/>
        <rect x="1" y="14" width="14" height="1" fill="#000"/>
        <rect x="3" y="9" width="2" height="5" fill="#0000c0"/>
        <rect x="6" y="6" width="2" height="8" fill="#ff0000"/>
        <rect x="9" y="3" width="2" height="11" fill="#0000c0"/>
        <rect x="12" y="7" width="2" height="7" fill="#ff0000"/>
      </svg>
    </span>
    <span class="tb-sep" aria-hidden="true"></span>
    <button class="hwp-tool" id="copyBtn" type="button" title="마크다운 복사" aria-label="마크다운 복사"></button>
    <button class="hwp-tool editor-only" id="labelsBtn" type="button" title="화자 이름" aria-label="화자 이름"></button>
    <button class="hwp-tool" id="themeBtn" type="button" title="다크 모드로" aria-label="테마 바꾸기"></button>
    <span class="tb-sep" aria-hidden="true"></span>
    <span class="hwp-tool dec" aria-hidden="true" title="찾기">
      <svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true">
        <circle cx="6.5" cy="6.5" r="4.6" fill="#ffffff" stroke="#000000" stroke-width="1.6"/>
        <path d="M10 10l4.5 4.5" stroke="#000000" stroke-width="2.4"/>
        <text x="4.2" y="8.6" font-size="5.6" font-weight="700" font-family="'Gulim','Apple SD Gothic Neo','Malgun Gothic','Noto Sans CJK KR',sans-serif" fill="#000000">가</text>
      </svg>
    </span>
    <span class="hwp-tool dec" aria-hidden="true" title="표">
      <svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true">
        <path fill="#000" d="M1 2h14v12H1z"/>
        <rect x="2" y="3" width="12" height="2" fill="#000080"/>
        <rect x="2" y="5" width="12" height="8" fill="#fff"/>
        <rect x="2" y="7" width="12" height="1" fill="#000"/>
        <rect x="2" y="10" width="12" height="1" fill="#000"/>
        <rect x="5" y="3" width="1" height="10" fill="#000"/>
        <rect x="10" y="3" width="1" height="10" fill="#000"/>
      </svg>
    </span>
    <span class="tb-sep" aria-hidden="true"></span>
    <button class="hwp-tool" id="quitBtn" type="button" title="종료 (화두 끄기)" aria-label="종료"></button>
  </div>

  <!-- 화두 97 formatting bar (desktop) -->
  <div class="hwp-formatbar" role="toolbar" aria-label="화두 97 서식 도구" aria-hidden="true">
    <span class="fmt-pill fmt-style"><span class="fmt-style-ico">스</span><span>바탕글</span><span class="fmt-caret"></span></span>
    <span class="tb-sep"></span>
    <span class="fmt-item fmt-t"><b class="fmt-T">T</b><span>대표</span></span>
    <span class="fmt-pill"><span class="fmt-g">가</span><span>신명조</span><span class="fmt-caret"></span></span>
    <span class="fmt-pill fmt-size"><span class="fmt-g">가</span><span>10</span><span class="fmt-caret"></span></span>
    <span class="tb-sep"></span>
    <span class="fmt-chars">
      <span class="fmt-ch fc-b">가</span>
      <span class="fmt-ch fc-i">가</span>
      <span class="fmt-ch fc-u">가</span>
      <span class="fmt-ch fc-c"><i></i>가</span>
    </span>
    <span class="tb-sep"></span>
    <span class="fmt-aligns">
      <span class="fmt-align on">
        <svg viewBox="0 0 14 14" shape-rendering="crispEdges"><rect x="1" y="1" width="12" height="2" fill="currentColor"/><rect x="1" y="4" width="7" height="2" fill="currentColor"/><rect x="1" y="7" width="12" height="2" fill="currentColor"/><rect x="1" y="10" width="7" height="2" fill="currentColor"/></svg>
      </span>
      <span class="fmt-align">
        <svg viewBox="0 0 14 14" shape-rendering="crispEdges"><rect x="1" y="1" width="12" height="2" fill="currentColor"/><rect x="3.5" y="4" width="7" height="2" fill="currentColor"/><rect x="1" y="7" width="12" height="2" fill="currentColor"/><rect x="3.5" y="10" width="7" height="2" fill="currentColor"/></svg>
      </span>
      <span class="fmt-align">
        <svg viewBox="0 0 14 14" shape-rendering="crispEdges"><rect x="1" y="1" width="12" height="2" fill="currentColor"/><rect x="6" y="4" width="7" height="2" fill="currentColor"/><rect x="1" y="7" width="12" height="2" fill="currentColor"/><rect x="6" y="10" width="7" height="2" fill="currentColor"/></svg>
      </span>
      <span class="fmt-align">
        <svg viewBox="0 0 14 14" shape-rendering="crispEdges"><rect x="1" y="1" width="12" height="2" fill="currentColor"/><rect x="1" y="4" width="12" height="2" fill="currentColor"/><rect x="1" y="7" width="12" height="2" fill="currentColor"/><rect x="1" y="10" width="12" height="2" fill="currentColor"/></svg>
      </span>
    </span>
    <span class="tb-sep"></span>
    <span class="fmt-item fmt-zoom">
      <svg viewBox="0 0 12 14" shape-rendering="crispEdges"><path d="M6 1l3 4H3z" fill="var(--hwp-blue)"/><path d="M6 13l3-4H3z" fill="var(--hwp-blue)"/></svg>
      160%
    </span>
    <span class="tb-sep"></span>
    <span class="fmt-item fmt-zoom">
      <svg viewBox="0 0 12 14" shape-rendering="crispEdges"><rect x="1" y="2" width="10" height="2" fill="currentColor"/><rect x="1" y="6" width="10" height="2" fill="currentColor"/><rect x="1" y="10" width="10" height="2" fill="currentColor"/></svg>
      1
    </span>
    <span class="fmt-item fmt-zoom">
      <svg viewBox="0 0 14 14" shape-rendering="crispEdges"><circle cx="6" cy="6" r="4" fill="#ffffff" stroke="var(--hwp-blue)" stroke-width="1.6"/><path d="M9 9l3.5 3.5" stroke="var(--hwp-blue)" stroke-width="2"/><rect x="4" y="4" width="4" height="1" fill="var(--hwp-blue)"/><rect x="4" y="6" width="3" height="1" fill="var(--hwp-blue)"/></svg>
      100%
    </span>
  </div>

  <div class="app" id="app">
    <aside class="sidebar" id="sidebar" aria-label="메모 방 목록">
      <div class="room-list" id="roomList"></div>
    </aside>
    <div class="backdrop" id="backdrop"></div>
    <main class="main">
      <header class="topbar" aria-label="현재 메모 방">
        <button class="icon-btn" id="sidebarToggle" type="button" title="사이드바 열기·접기" aria-label="사이드바 열기·접기"></button>
        <div class="room-head">
          <div class="room-title" id="roomTitle"></div>
          <div class="room-meta" id="roomMeta"></div>
        </div>
      </header>

      <!-- 화두 97 horizontal ruler -->
      <div class="hwp-ruler" aria-hidden="true">
        <span class="ruler-corner"><svg viewBox="0 0 12 12" shape-rendering="crispEdges"><use href="#hwp-ruler-corner"></use></svg></span>
        <div class="ruler-track">
          <span class="ruler-num" style="left:1.5%">0</span>
          <span class="ruler-num" style="left:32.5%">5</span>
          <span class="ruler-num" style="left:63.5%">10</span>
          <span class="ruler-num" style="left:94.5%">15</span>
          <span class="ruler-tri" style="left:16.5%"></span>
          <span class="ruler-tri" style="left:47.5%"></span>
          <span class="ruler-tri" style="left:78.5%"></span>
          <span class="ruler-indent" style="left:3.2%"></span>
        </div>
      </div>

      <div class="notice-wrap" id="noticeWrap" hidden>
        <div class="notice" role="alert">
          <div class="notice-text">
            <strong class="notice-title" id="noticeTitle"></strong>
            <p class="notice-body" id="noticeBody"></p>
            <pre class="notice-code" id="noticeCode"></pre>
          </div>
          <div class="notice-actions">
            <button class="edit-btn" id="noticeRetry" type="button">다시 시도</button>
            <button class="edit-btn" id="noticeClose" type="button">닫기</button>
          </div>
        </div>
      </div>

      <section class="messages" id="messages" aria-label="메모 목록">
        <div class="messages-inner" id="messagesInner"></div>
      </section>

      <footer class="composer-wrap editor-only" id="composerWrap">
        <div class="composer" id="composer" data-speaker="me">
          <textarea id="input" rows="1" placeholder="나로 메모…" autocomplete="off" autocapitalize="off" spellcheck="false" aria-label="메모 입력"></textarea>
          <div class="composer-bar">
            <div class="speaker-switch" role="tablist" aria-label="화자 전환">
              <button class="spk me" id="spkMe" type="button" role="tab" aria-selected="true">나</button>
              <button class="spk other" id="spkOther" type="button" role="tab" aria-selected="false">반문</button>
            </div>
            <div class="hint">Tab 화자 전환 · Enter 전송 · Shift+Enter 줄바꿈</div>
            <button class="send-btn" id="sendBtn" type="button">나로 전송</button>
          </div>
        </div>
      </footer>
    </main>
  </div>

  <div class="statusbar" role="status" aria-label="화두 97 상태">
    <span class="status-item status-online">
      <span class="status-dot" aria-hidden="true"></span>
      <span>Online</span>
    </span>
    <span class="status-item status-message">화두 · 자동 저장됨</span>
    <span class="status-item status-clock">화두 97</span>
  </div>
</div>

<div class="toast" id="toast" role="status" aria-live="polite"></div>
<div class="modal-layer" id="modalLayer" hidden></div>

<script>
/* =========================================================
   화두 (Hwadu) — 로컬 앱 화면
   화두 97(90년대 레트로 워드) 스타일 껍데기 + 로컬 서버(127.0.0.1) API
   - 방/메시지는 서버의 hwadu_data.json 한 파일에 자동 저장
   - Tab으로 화자(나 ↔ 반문) 전환, Enter 전송, Shift+Enter 줄바꿈
   ========================================================= */

const INITIAL_STATE = /*__INITIAL_STATE__*/null;

const DEFAULT_LABELS = { me: '나', other: '반문' };
const MAX_NAME_LEN = 80;
const MAX_LABEL_LEN = 24;
const MAX_MESSAGE_LEN = 100000;

const ICONS = {
  panel: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true"><rect x="1" y="2" width="14" height="12" fill="#ffffff"/><path fill="#000" d="M1 2h14v1H1zM1 13h14v1H1zM1 2h1v12H1zM14 2h1v12h-1z"/><rect x="2" y="3" width="5" height="10" fill="#000080"/><rect x="8" y="4" width="6" height="1" fill="#000"/><rect x="8" y="7" width="6" height="1" fill="#000"/><rect x="8" y="10" width="4" height="1" fill="#000"/></svg>',
  edit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>',
  trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6M14 11v6"/></svg>',
  /* 화두 97 pixel toolbar icons (16×16, crisp edges) */
  sun: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true"><g fill="#000000"><rect x="7" y="1" width="2" height="1"/><rect x="7" y="2" width="2" height="1"/><rect x="3" y="3" width="2" height="1"/><rect x="11" y="3" width="2" height="1"/><rect x="3" y="4" width="2" height="1"/><rect x="6" y="4" width="4" height="1"/><rect x="11" y="4" width="2" height="1"/><rect x="5" y="5" width="1" height="1"/><rect x="10" y="5" width="1" height="1"/><rect x="4" y="6" width="1" height="1"/><rect x="11" y="6" width="1" height="1"/><rect x="1" y="7" width="2" height="1"/><rect x="4" y="7" width="1" height="1"/><rect x="11" y="7" width="1" height="1"/><rect x="13" y="7" width="2" height="1"/><rect x="1" y="8" width="2" height="1"/><rect x="4" y="8" width="1" height="1"/><rect x="11" y="8" width="1" height="1"/><rect x="13" y="8" width="2" height="1"/><rect x="4" y="9" width="1" height="1"/><rect x="11" y="9" width="1" height="1"/><rect x="5" y="10" width="1" height="1"/><rect x="10" y="10" width="1" height="1"/><rect x="3" y="11" width="2" height="1"/><rect x="6" y="11" width="4" height="1"/><rect x="11" y="11" width="2" height="1"/><rect x="3" y="12" width="2" height="1"/><rect x="11" y="12" width="2" height="1"/><rect x="7" y="13" width="2" height="1"/><rect x="7" y="14" width="2" height="1"/></g><g fill="#ffd84d"><rect x="6" y="5" width="4" height="1"/><rect x="5" y="6" width="6" height="1"/><rect x="5" y="7" width="6" height="1"/><rect x="5" y="8" width="6" height="1"/><rect x="5" y="9" width="6" height="1"/><rect x="6" y="10" width="4" height="1"/></g></svg>',
  moon: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true"><g fill="#000000"><rect x="5" y="3" width="2" height="1"/><rect x="4" y="4" width="2" height="1"/><rect x="7" y="4" width="1" height="1"/><rect x="3" y="5" width="2" height="1"/><rect x="6" y="5" width="2" height="1"/><rect x="3" y="6" width="1" height="1"/><rect x="6" y="6" width="1" height="1"/><rect x="2" y="7" width="2" height="1"/><rect x="6" y="7" width="1" height="1"/><rect x="2" y="8" width="1" height="1"/><rect x="6" y="8" width="1" height="1"/><rect x="2" y="9" width="1" height="1"/><rect x="6" y="9" width="1" height="1"/><rect x="2" y="10" width="2" height="1"/><rect x="6" y="10" width="1" height="1"/><rect x="3" y="11" width="1" height="1"/><rect x="6" y="11" width="1" height="1"/><rect x="3" y="12" width="2" height="1"/><rect x="6" y="12" width="2" height="1"/><rect x="4" y="13" width="2" height="1"/><rect x="7" y="13" width="1" height="1"/><rect x="5" y="14" width="3" height="1"/></g><g fill="#ffd84d"><rect x="6" y="4" width="1" height="1"/><rect x="5" y="5" width="1" height="1"/><rect x="4" y="6" width="2" height="1"/><rect x="4" y="7" width="2" height="1"/><rect x="3" y="8" width="3" height="1"/><rect x="3" y="9" width="3" height="1"/><rect x="4" y="10" width="2" height="1"/><rect x="4" y="11" width="2" height="1"/><rect x="5" y="12" width="1" height="1"/><rect x="6" y="13" width="1" height="1"/></g></svg>',
  newDoc: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true"><path fill="#000" d="M3 1h8l4 4v10H3z"/><path fill="#fff" d="M4 2h6l4 4v8H4z"/><path fill="#c0c0c0" d="M10 2v4h4z"/><path fill="#808080" d="M10 2l4 4h-1.5L10 3.5z"/></svg>',
  copy: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true"><path fill="#000" d="M2 1h8v11H2z"/><path fill="#fff" d="M3 2h6v9H3z"/><path fill="#808080" d="M4 4h4v1H4zM4 6h4v1H4z"/><path fill="#000" d="M6 4h8v11H6z"/><path fill="#fff" d="M7 5h6v9H7z"/><path fill="#000080" d="M8 7h4v1H8zM8 9h4v1H8zM8 11h3v1H8z"/></svg>',
  save: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true"><path fill="#000" d="M1 1h11l3 3v11H1z"/><path fill="#c0c0c0" d="M4 2h7v5H4z"/><path fill="#404040" d="M8 2h2v4H8z"/><path fill="#fff" d="M4 9h8v6H4z"/><path fill="#000080" d="M5 10h6v1H5z"/><path fill="#808080" d="M5 12h6v1H5z"/></svg>',
  gadada: '<svg viewBox="0 0 16 16" aria-hidden="true"><text x="0" y="7.5" font-size="7.5" font-weight="800" font-family="Apple SD Gothic Neo, Malgun Gothic, Noto Sans CJK KR, Noto Sans KR, sans-serif" fill="#0000d0">가</text><text x="7.5" y="7.5" font-size="7.5" font-weight="800" font-family="Apple SD Gothic Neo, Malgun Gothic, Noto Sans CJK KR, Noto Sans KR, sans-serif" fill="#008080">나</text><text x="3.5" y="14.5" font-size="7.5" font-weight="800" font-family="Apple SD Gothic Neo, Malgun Gothic, Noto Sans CJK KR, Noto Sans KR, sans-serif" fill="#111111">다</text></svg>',
  power: '<svg viewBox="0 0 16 16" shape-rendering="crispEdges" aria-hidden="true"><g fill="#000000"><rect x="4" y="2" width="2" height="2"/><rect x="10" y="2" width="2" height="2"/><rect x="2" y="5" width="2" height="3"/><rect x="12" y="5" width="2" height="3"/><rect x="2" y="9" width="2" height="3"/><rect x="12" y="9" width="2" height="3"/><rect x="4" y="12" width="2" height="2"/><rect x="10" y="12" width="2" height="2"/><rect x="6" y="14" width="4" height="1"/></g><rect x="7" y="1" width="2" height="6" fill="#c00000"/></svg>'
};

/* ---------- 상태 ---------- */
let state = INITIAL_STATE;
let ready = false;
let theme = 'light';
let sidebarCollapsed = false;
let currentSpeaker = 'me';
const speakerByRoom = {};
let editingMsgId = null;
let editingRoomId = null;
let editingTitle = false;
let editingTitleDraft = '';
let sending = false;
let quitting = false;
let toastTimer = null;
let modalCancel = null;

const isTouch = window.matchMedia ? window.matchMedia('(hover: none)').matches : false;

const $ = (id) => document.getElementById(id);
const appEl = $('app');
const messagesEl = $('messages');
const inputEl = $('input');
const composerEl = $('composer');
const modalLayer = $('modalLayer');

/* ---------- API ---------- */
async function api(method, path, body) {
  const opts = { method: method, headers: {} };
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(path, opts);
  const text = await res.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch (e) { data = null; }
  }
  if (!res.ok) throw new Error((data && data.error) || '요청에 실패했어요');
  return data;
}
async function apiText(path) {
  const res = await fetch(path);
  if (!res.ok) throw new Error('내보내기에 실패했어요');
  return res.text();
}
function enc(s) { return encodeURIComponent(s); }

/* ---------- 작은 도우미 ---------- */
function labelsOf(room) {
  const labels = (room && room.labels) || {};
  const me = typeof labels.me === 'string' && labels.me.trim() ? labels.me.trim() : DEFAULT_LABELS.me;
  const other = typeof labels.other === 'string' && labels.other.trim() ? labels.other.trim() : DEFAULT_LABELS.other;
  return { me, other };
}
function roomsSorted() {
  return state.rooms.slice().sort((a, b) => {
    const tb = Date.parse(b.updated_at || '') || 0;
    const ta = Date.parse(a.updated_at || '') || 0;
    return tb - ta;
  });
}
function activeRoom() {
  if (!state || !state.rooms) return null;
  return state.rooms.find((r) => r.id === state.active_room) || state.rooms[0] || null;
}
function roomCount(room) {
  return room && Array.isArray(room.messages) ? room.messages.length : 0;
}
function isMobile() { return window.matchMedia('(max-width: 760px)').matches; }

/* ---------- 시간 표시 ---------- */
const pad2 = (n) => String(n).padStart(2, '0');
function toDate(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  return isNaN(d.getTime()) ? null : d;
}
function formatShortTime(iso) {
  const d = toDate(iso);
  if (!d) return '';
  const now = new Date();
  if (d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate()) {
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  if (d.getFullYear() === now.getFullYear()) return (d.getMonth() + 1) + '월 ' + d.getDate() + '일';
  return d.getFullYear() + '.' + (d.getMonth() + 1) + '.' + d.getDate();
}
function formatDateChip(iso) {
  const d = toDate(iso);
  if (!d) return '';
  return d.getFullYear() + '년 ' + (d.getMonth() + 1) + '월 ' + d.getDate() + '일';
}
function formatFullTime(iso) {
  const d = toDate(iso);
  if (!d) return '';
  return d.getFullYear() + '년 ' + (d.getMonth() + 1) + '월 ' + d.getDate() + '일 ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
}
function dayKey(iso) {
  const d = toDate(iso);
  if (!d) return '';
  return d.getFullYear() + '-' + d.getMonth() + '-' + d.getDate();
}

/* ---------- 안내 / 토스트 ---------- */
function showNotice(info) {
  $('noticeTitle').textContent = info.title || '';
  $('noticeBody').textContent = info.body || '';
  const codeEl = $('noticeCode');
  if (info.code) {
    codeEl.textContent = info.code;
    codeEl.hidden = false;
  } else {
    codeEl.textContent = '';
    codeEl.hidden = true;
  }
  $('noticeWrap').hidden = false;
}
function hideNotice() { $('noticeWrap').hidden = true; }

function showToast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 1900);
}

/* ---------- 테마 / 사이드바 ---------- */
function updateThemeButton() {
  const btn = $('themeBtn');
  if (!btn) return;
  btn.innerHTML = theme === 'dark' ? ICONS.sun : ICONS.moon;
  btn.title = theme === 'dark' ? '라이트 모드로' : '다크 모드로';
  btn.setAttribute('aria-label', theme === 'dark' ? '라이트 모드로' : '다크 모드로');
}
function applyTheme() {
  document.documentElement.dataset.theme = theme;
  updateThemeButton();
}
async function toggleTheme() {
  theme = theme === 'dark' ? 'light' : 'dark';
  applyTheme();
  try {
    const next = await api('POST', '/api/settings', { theme: theme });
    state.settings = next.settings;
  } catch (e) { /* 화면 테마는 그대로 둔다 */ }
}
function applySidebar() {
  appEl.classList.toggle('collapsed', !!sidebarCollapsed);
}
async function setSidebarCollapsed(value) {
  sidebarCollapsed = !!value;
  applySidebar();
  try {
    const next = await api('POST', '/api/settings', { sidebar_collapsed: sidebarCollapsed });
    state.settings = next.settings;
  } catch (e) { /* 무시 */ }
}

/* ---------- 렌더링 ---------- */
function render(opts) {
  opts = opts || {};
  renderSidebar();
  renderHeader();
  renderMessages(opts);
  renderComposer();
  updateSendDisabled();
}

function appendRoomEmpty(list, text) {
  const empty = document.createElement('div');
  empty.className = 'room-empty';
  empty.textContent = text;
  list.appendChild(empty);
}

function renderSidebar() {
  const list = $('roomList');
  list.textContent = '';
  if (!ready) {
    appendRoomEmpty(list, '불러오는 중…');
    return;
  }
  const rooms = roomsSorted();
  if (!rooms.length) {
    appendRoomEmpty(list, '아직 메모 방이 없어요.\n위쪽 툴바의 새 문서 아이콘으로 시작해 보세요.');
    return;
  }
  for (const room of rooms) {
    const item = document.createElement('div');
    item.className = 'room-item' + (room.id === state.active_room ? ' active' : '');
    item.dataset.id = room.id;
    item.setAttribute('role', 'button');
    item.tabIndex = 0;
    if (editingRoomId === room.id) {
      const input = document.createElement('input');
      input.className = 'room-rename';
      input.value = room.name;
      input.maxLength = MAX_NAME_LEN;
      input.setAttribute('aria-label', '방 이름');
      input.addEventListener('click', (e) => e.stopPropagation());
      input.addEventListener('keydown', (e) => {
        e.stopPropagation();
        if (e.isComposing || e.keyCode === 229) return;
        if (e.key === 'Enter') { e.preventDefault(); commitRoomRename(room.id, input.value); }
        else if (e.key === 'Escape') { e.preventDefault(); editingRoomId = null; renderSidebar(); }
      });
      input.addEventListener('blur', () => { if (editingRoomId === room.id) commitRoomRename(room.id, input.value); });
      item.appendChild(input);
      list.appendChild(item);
      input.focus();
      input.select();
      continue;
    }
    const main = document.createElement('div');
    main.className = 'room-item-main';
    const name = document.createElement('div');
    name.className = 'room-name';
    name.textContent = room.name;
    name.title = room.name;
    const sub = document.createElement('div');
    sub.className = 'room-sub';
    const t = formatShortTime(room.updated_at);
    sub.textContent = '메시지 ' + roomCount(room) + (t ? ' · ' + t : '');
    main.append(name, sub);

    const tools = document.createElement('div');
    tools.className = 'room-tools';
    const renameBtn = document.createElement('button');
    renameBtn.type = 'button';
    renameBtn.className = 'mini-btn';
    renameBtn.title = '이름 바꾸기';
    renameBtn.setAttribute('aria-label', '방 이름 바꾸기');
    renameBtn.innerHTML = ICONS.edit;
    renameBtn.addEventListener('click', (e) => { e.stopPropagation(); editingRoomId = room.id; renderSidebar(); });
    const delBtn = document.createElement('button');
    delBtn.type = 'button';
    delBtn.className = 'mini-btn danger';
    delBtn.title = '방 삭제';
    delBtn.setAttribute('aria-label', '방 삭제');
    delBtn.innerHTML = ICONS.trash;
    delBtn.addEventListener('click', (e) => { e.stopPropagation(); askDeleteRoom(room); });
    tools.append(renameBtn, delBtn);
    item.append(main, tools);

    item.addEventListener('click', () => selectRoom(room.id));
    item.addEventListener('keydown', (e) => {
      if (e.target !== item) return;
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectRoom(room.id); }
    });
    list.appendChild(item);
  }
}

/* ---------- 화두 97 제목 표시줄 파일 이름 ---------- */
// 현재 방 이름을 화두 97 문서 이름으로 보여준다. 방이 없거나 기본 이름('새 메모')이면 noname01.hwp.
function hwpFileName(room) {
  const name = room && typeof room.name === 'string' ? room.name.trim() : '';
  if (!name || /^새 메모(\s*\d+)?$/.test(name)) return 'noname01.hwp';
  return name + '.hwp';
}
function updateHwpTitle(room) {
  const el = $('hwpFilename');
  if (!el) return;
  el.textContent = hwpFileName(room);
  el.title = room ? '현재 방: ' + room.name : '화두';
}

function renderHeader() {
  const room = activeRoom();
  const titleEl = $('roomTitle');
  updateHwpTitle(room);
  titleEl.textContent = '';
  if (!room) {
    $('roomMeta').textContent = '';
    return;
  }
  if (editingTitle) {
    const input = document.createElement('input');
    input.className = 'room-title-input';
    input.value = editingTitleDraft;
    input.maxLength = MAX_NAME_LEN;
    input.setAttribute('aria-label', '방 이름');
    input.addEventListener('input', () => { editingTitleDraft = input.value; });
    input.addEventListener('keydown', (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter') { e.preventDefault(); commitTitle(); }
      else if (e.key === 'Escape') { e.preventDefault(); editingTitle = false; renderHeader(); focusInput(); }
    });
    input.addEventListener('blur', () => { if (editingTitle) commitTitle(); });
    titleEl.appendChild(input);
    input.focus();
    input.select();
  } else {
    titleEl.textContent = room.name;
    titleEl.title = '클릭해서 이름 바꾸기';
  }
  const labels = labelsOf(room);
  $('roomMeta').textContent = '메시지 ' + roomCount(room) + '개 · 화자 ' + labels.me + ' / ' + labels.other;
}

function appendEmpty(title, opts) {
  opts = opts || {};
  const wrap = $('messagesInner');
  const empty = document.createElement('div');
  empty.className = 'empty-state';
  const titleEl = document.createElement('div');
  titleEl.className = 'empty-title';
  titleEl.textContent = title;
  empty.appendChild(titleEl);
  if (opts.note) {
    const note = document.createElement('div');
    note.className = 'empty-note';
    note.textContent = opts.note;
    empty.appendChild(note);
  }
  if (opts.keys) {
    const keys = document.createElement('div');
    keys.className = 'empty-keys';
    keys.innerHTML = '<span><kbd>Tab</kbd> 화자 전환</span><span><kbd>Enter</kbd> 전송</span><span><kbd>Shift</kbd>+<kbd>Enter</kbd> 줄바꿈</span>';
    empty.appendChild(keys);
  }
  wrap.appendChild(empty);
}

function renderMessages(opts) {
  opts = opts || {};
  const room = activeRoom();
  const wrap = $('messagesInner');
  const prevTop = messagesEl.scrollTop;
  wrap.textContent = '';

  if (!room) {
    appendEmpty(ready ? '아직 메모 방이 없어요' : '불러오는 중…', ready ? { keys: true } : {});
    return;
  }

  const messages = room.messages || [];
  if (messages.length === 0) {
    appendEmpty('아직 메모가 없어요', { keys: true });
    return;
  }

  const labels = labelsOf(room);
  let prevSpeaker = null;
  let prevDay = null;
  for (const m of messages) {
    const dk = dayKey(m.created_at);
    if (dk !== prevDay) {
      const chip = document.createElement('div');
      chip.className = 'date-chip';
      chip.textContent = formatDateChip(m.created_at);
      wrap.appendChild(chip);
      prevDay = dk;
      prevSpeaker = null;
    }
    const groupStart = m.speaker !== prevSpeaker;
    prevSpeaker = m.speaker;
    const el = buildMessageEl(room, m, groupStart, labels);
    wrap.appendChild(el);
    if (el._editFocus) el._editFocus();
  }

  if (opts.scroll === 'bottom') {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  } else {
    messagesEl.scrollTop = prevTop;
  }
}

function buildMessageEl(room, m, groupStart, labels) {
  const isMe = m.speaker === 'me';
  const label = isMe ? labels.me : labels.other;
  const msg = document.createElement('div');
  msg.className = 'msg ' + (isMe ? 'me' : 'other') + (groupStart ? ' group-start' : '');
  msg.dataset.id = m.id;
  const inner = document.createElement('div');
  inner.className = 'msg-inner';

  if (editingMsgId === m.id) {
    msg.classList.add('editing');
    const lbl = document.createElement('div');
    lbl.className = 'msg-label';
    lbl.textContent = label;
    const bubble = document.createElement('div');
    bubble.className = 'bubble editing';
    const ta = document.createElement('textarea');
    ta.className = 'edit-input';
    ta.value = m.text;
    ta.rows = 1;
    ta.setAttribute('aria-label', '메모 수정');
    const autoGrow = () => {
      ta.style.height = 'auto';
      ta.style.height = Math.min(Math.max(ta.scrollHeight, 26), 220) + 'px';
    };
    ta.addEventListener('input', autoGrow);
    ta.addEventListener('keydown', (e) => {
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter' && !e.shiftKey && !e.altKey) { e.preventDefault(); saveEdit(room, m, ta.value); }
      else if (e.key === 'Escape') { e.preventDefault(); editingMsgId = null; renderMessages(); focusInput(); }
    });
    const bar = document.createElement('div');
    bar.className = 'edit-bar';
    const hint = document.createElement('span');
    hint.className = 'edit-hint';
    hint.textContent = 'Enter 저장 · Esc 취소';
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'edit-btn';
    cancel.textContent = '취소';
    cancel.addEventListener('click', () => { editingMsgId = null; renderMessages(); focusInput(); });
    const save = document.createElement('button');
    save.type = 'button';
    save.className = 'edit-btn primary';
    save.textContent = '저장';
    save.addEventListener('click', () => saveEdit(room, m, ta.value));
    bar.append(hint, cancel, save);
    bubble.append(ta, bar);
    if (groupStart) inner.appendChild(lbl);
    inner.appendChild(bubble);
    msg.appendChild(inner);
    msg._editFocus = () => {
      ta.focus();
      try { ta.setSelectionRange(ta.value.length, ta.value.length); } catch (err) { /* 무시 */ }
      autoGrow();
    };
    return msg;
  }

  if (groupStart) {
    const lbl = document.createElement('div');
    lbl.className = 'msg-label';
    lbl.textContent = label;
    inner.appendChild(lbl);
  }
  const bubble = document.createElement('div');
  bubble.className = 'bubble';
  bubble.title = formatFullTime(m.created_at);
  const text = document.createElement('div');
  text.className = 'bubble-text';
  text.textContent = m.text;
  bubble.appendChild(text);

  const actions = document.createElement('div');
  actions.className = 'msg-actions';
  const actionsInner = document.createElement('div');
  actionsInner.className = 'msg-actions-inner';
  const mkAct = (textLabel, cls, fn, title) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'act' + (cls ? ' ' + cls : '');
    b.textContent = textLabel;
    if (title) b.title = title;
    b.addEventListener('click', (e) => { e.stopPropagation(); fn(); });
    return b;
  };
  actionsInner.append(
    mkAct('편집', '', () => { editingMsgId = m.id; renderMessages(); }),
    mkAct('반대로', '', () => flipMessage(room.id, m.id), '화자 바꾸기'),
    mkAct('복사', '', () => copyMessageText(m.text)),
    mkAct('삭제', 'danger', () => askDeleteMessage(room, m))
  );
  actions.appendChild(actionsInner);
  inner.append(bubble, actions);
  msg.appendChild(inner);

  if (isTouch) {
    bubble.addEventListener('click', () => {
      document.querySelectorAll('.msg.show-actions').forEach((x) => { if (x !== msg) x.classList.remove('show-actions'); });
      msg.classList.toggle('show-actions');
    });
  }
  return msg;
}

function renderComposer() {
  const room = activeRoom();
  const spkMe = $('spkMe');
  const spkOther = $('spkOther');
  const sendBtn = $('sendBtn');
  composerEl.dataset.speaker = currentSpeaker;
  if (!room) {
    spkMe.textContent = DEFAULT_LABELS.me;
    spkOther.textContent = DEFAULT_LABELS.other;
    spkMe.setAttribute('aria-selected', String(currentSpeaker === 'me'));
    spkOther.setAttribute('aria-selected', String(currentSpeaker === 'other'));
    inputEl.placeholder = '메모…';
    sendBtn.textContent = '전송';
    sendBtn.classList.toggle('other', currentSpeaker === 'other');
    return;
  }
  const labels = labelsOf(room);
  const meLabel = labels.me;
  const otherLabel = labels.other;
  spkMe.textContent = meLabel;
  spkOther.textContent = otherLabel;
  spkMe.setAttribute('aria-selected', String(currentSpeaker === 'me'));
  spkOther.setAttribute('aria-selected', String(currentSpeaker === 'other'));
  if (currentSpeaker === 'me') {
    inputEl.placeholder = meLabel + josaRo(meLabel) + ' 메모…';
  } else {
    const shown = (otherLabel === '반문') ? '반문(상대방)' : otherLabel;
    inputEl.placeholder = shown + josaRo(shown) + ' 메모…';
  }
  sendBtn.textContent = currentSpeaker === 'me'
    ? (meLabel + josaRo(meLabel) + ' 전송')
    : (otherLabel + josaRo(otherLabel) + ' 전송');
  sendBtn.classList.toggle('other', currentSpeaker === 'other');
}

// 받침 유무에 따라 '로' / '으로'를 고른다. (나→나로, 반문→반문으로, 작가→작가로)
function josaRo(word) {
  if (!word) return '로';
  for (let i = word.length - 1; i >= 0; i--) {
    const code = word.charCodeAt(i);
    if (code >= 0xAC00 && code <= 0xD7A3) {
      return ((code - 0xAC00) % 28) !== 0 ? '으로' : '로';
    }
  }
  return '로';
}

function updateSendDisabled() {
  const btn = $('sendBtn');
  if (!btn) return;
  btn.disabled = sending || !activeRoom() || inputEl.value.trim().length === 0;
}

/* ---------- 입력 / 전송 ---------- */
function focusInput() {
  try { inputEl.focus({ preventScroll: true }); } catch (e) { inputEl.focus(); }
}
function autoResizeInput() {
  inputEl.style.height = 'auto';
  const h = Math.min(Math.max(inputEl.scrollHeight, 34), 220);
  inputEl.style.height = h + 'px';
  inputEl.style.overflowY = inputEl.scrollHeight > 220 ? 'auto' : 'hidden';
}
function setSpeaker(sp) {
  if (sp !== 'me' && sp !== 'other') return;
  if (sp !== currentSpeaker) {
    currentSpeaker = sp;
    const room = activeRoom();
    if (room) speakerByRoom[room.id] = sp;
  }
  renderComposer();
  updateSendDisabled();
  focusInput();
}
function toggleSpeaker() { setSpeaker(currentSpeaker === 'me' ? 'other' : 'me'); }

async function sendMessage() {
  if (sending) return;
  const room = activeRoom();
  if (!room) return;
  const text = inputEl.value.trim();
  if (!text) return;
  if (text.length > MAX_MESSAGE_LEN) { showToast('메모가 너무 길어요 (10만 자 이하)'); return; }
  sending = true;
  updateSendDisabled();
  try {
    const next = await api('POST', '/api/rooms/' + enc(room.id) + '/messages', { speaker: currentSpeaker, text: text });
    state = next;
    inputEl.value = '';
    autoResizeInput();
    render({ scroll: 'bottom' });
  } catch (e) {
    showToast(e.message || '전송에 실패했어요');
  } finally {
    sending = false;
    updateSendDisabled();
    focusInput();
  }
}

/* ---------- 방 관리 ---------- */
async function createRoom() {
  try {
    const next = await api('POST', '/api/rooms', {});
    state = next;
    editingMsgId = null;
    editingTitle = false;
    editingRoomId = null;
    currentSpeaker = 'me';
    inputEl.value = '';
    autoResizeInput();
    if (isMobile()) { sidebarCollapsed = true; applySidebar(); }
    render({ scroll: 'bottom' });
    focusInput();
  } catch (e) { showToast(e.message || '방을 만들지 못했어요'); }
}

async function selectRoom(id) {
  if (!state || id === state.active_room) {
    if (isMobile() && !sidebarCollapsed) setSidebarCollapsed(true);
    return;
  }
  editingMsgId = null;
  editingTitle = false;
  const prev = activeRoom();
  if (prev) speakerByRoom[prev.id] = currentSpeaker;
  try {
    const next = await api('PATCH', '/api/rooms/' + enc(id), { active: true });
    state = next;
  } catch (e) { showToast(e.message || '방을 열지 못했어요'); return; }
  currentSpeaker = speakerByRoom[id] || 'me';
  inputEl.value = '';
  autoResizeInput();
  if (isMobile()) { sidebarCollapsed = true; applySidebar(); }
  render({ scroll: 'bottom' });
  focusInput();
}

async function commitRoomRename(id, value) {
  if (editingRoomId !== id) return;
  editingRoomId = null;
  const name = (value || '').trim().slice(0, MAX_NAME_LEN);
  const room = state.rooms.find((r) => r.id === id);
  if (!name || !room || name === room.name) { renderSidebar(); return; }
  try {
    state = await api('PATCH', '/api/rooms/' + enc(id), { name: name });
    render();
  } catch (e) { showToast(e.message || '이름을 바꾸지 못했어요'); renderSidebar(); }
}

function beginTitleEdit() {
  const room = activeRoom();
  if (!room || editingTitle) return;
  editingTitle = true;
  editingTitleDraft = room.name;
  renderHeader();
}
async function commitTitle() {
  if (!editingTitle) return;
  editingTitle = false;
  const room = activeRoom();
  if (!room) { renderHeader(); return; }
  const name = (editingTitleDraft || '').trim().slice(0, MAX_NAME_LEN);
  if (!name || name === room.name) { renderHeader(); focusInput(); return; }
  try {
    state = await api('PATCH', '/api/rooms/' + enc(room.id), { name: name });
    render();
    focusInput();
  } catch (e) { showToast(e.message || '이름을 바꾸지 못했어요'); renderHeader(); }
}

async function askDeleteRoom(room) {
  const n = roomCount(room);
  const ok = await confirmDialog(
    '방 삭제',
    '‘' + room.name + '’ 방과 메모 ' + n + '개가 모두 지워져요. 되돌릴 수 없어요.',
    '삭제'
  );
  if (!ok) return;
  const wasActive = room.id === state.active_room;
  try {
    const next = await api('DELETE', '/api/rooms/' + enc(room.id));
    state = next;
    if (wasActive) {
      editingMsgId = null;
      editingTitle = false;
      inputEl.value = '';
      autoResizeInput();
      currentSpeaker = speakerByRoom[state.active_room] || 'me';
    }
    render({ scroll: wasActive ? 'bottom' : undefined });
    showToast('방을 지웠어요');
  } catch (e) { showToast(e.message || '방을 지우지 못했어요'); }
}

/* ---------- 메시지 편집 / 삭제 / 화자 뒤집기 ---------- */
async function saveEdit(room, m, value) {
  if (editingMsgId !== m.id) return;
  const text = (value || '').trim();
  if (!text) { showToast('내용을 입력해 주세요'); return; }
  if (text.length > MAX_MESSAGE_LEN) { showToast('메모가 너무 길어요 (10만 자 이하)'); return; }
  if (text === m.text) { editingMsgId = null; renderMessages(); focusInput(); return; }
  editingMsgId = null;
  try {
    state = await api('PATCH', '/api/rooms/' + enc(room.id) + '/messages/' + enc(m.id), { text: text });
    render();
    focusInput();
  } catch (e) { showToast(e.message || '수정하지 못했어요'); render(); }
}

async function flipMessage(roomId, msgId) {
  const room = state.rooms.find((r) => r.id === roomId);
  if (!room) return;
  const m = (room.messages || []).find((x) => x.id === msgId);
  if (!m) return;
  try {
    state = await api('PATCH', '/api/rooms/' + enc(roomId) + '/messages/' + enc(msgId), { speaker: m.speaker === 'me' ? 'other' : 'me' });
    render();
    const labels = labelsOf(room);
    showToast((m.speaker === 'me' ? labels.other : labels.me) + ' 쪽으로 바꿨어요');
  } catch (e) { showToast(e.message || '화자를 바꾸지 못했어요'); }
}

async function askDeleteMessage(room, m) {
  const ok = await confirmDialog('메시지 삭제', '이 메모를 지울까요? 되돌릴 수 없어요.', '삭제');
  if (!ok) return;
  try {
    state = await api('DELETE', '/api/rooms/' + enc(room.id) + '/messages/' + enc(m.id));
    if (editingMsgId === m.id) editingMsgId = null;
    render();
    showToast('메시지를 지웠어요');
  } catch (e) { showToast(e.message || '지우지 못했어요'); }
}

/* ---------- 복사 / 내보내기 ---------- */
function writeClipboard(text) {
  if (navigator.clipboard && window.isSecureContext) {
    return navigator.clipboard.writeText(text);
  }
  return new Promise((resolve, reject) => {
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.top = '0';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      const ok = document.execCommand('copy');
      ta.remove();
      if (ok) resolve(); else reject(new Error('copy failed'));
    } catch (err) { reject(err); }
  });
}
async function copyMessageText(text) {
  try { await writeClipboard(text); showToast('메시지를 복사했어요'); }
  catch (e) { showToast('복사에 실패했어요'); }
}
async function copyMarkdown() {
  const room = activeRoom();
  if (!room) return;
  try {
    const text = await apiText('/api/rooms/' + enc(room.id) + '/export.md');
    await writeClipboard(text);
    showToast('마크다운으로 복사했어요');
  } catch (e) { showToast(e.message || '복사에 실패했어요'); }
}
function safeFileName(name) {
  const cleaned = (name || '메모')
    .replace(/[\\/:*?"<>|\u0000-\u001f]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 80);
  return cleaned || '메모';
}
function nativeApi() {
  try {
    if (window.pywebview && window.pywebview.api) return window.pywebview.api;
  } catch (e) { /* 브라우저 모드 */ }
  return null;
}
async function callNative(bridge, method, ...args) {
  const fn = bridge && bridge[method];
  if (typeof fn !== 'function') return null;
  let res = await fn(...args);
  if (typeof res === 'string') {
    try { res = JSON.parse(res); } catch (e) { /* 문자열 그대로 */ }
  }
  return res;
}
async function exportMarkdown() {
  const room = activeRoom();
  if (!room) return;
  try {
    const text = await apiText('/api/rooms/' + enc(room.id) + '/export.md');
    const filename = safeFileName(room.name) + '.md';
    const bridge = nativeApi();
    if (bridge && typeof bridge.save_markdown === 'function') {
      // 네이티브(pywebview) 앱: macOS 저장 대화상자로 저장
      const res = await callNative(bridge, 'save_markdown', filename, text);
      if (res && res.ok) showToast('.md 파일로 저장했어요');
      else if (res && res.error) showToast(res.error);
      // 취소(cancelled)면 아무것도 하지 않아요
      return;
    }
    // 브라우저/헤드리스: 브라우저 다운로드로 저장
    const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showToast('.md 파일로 저장했어요');
  } catch (e) { showToast(e.message || '저장에 실패했어요'); }
}

/* ---------- 창 최소화 / 최대화 ---------- */
async function minimizeWindow() {
  const bridge = nativeApi();
  if (bridge && typeof bridge.minimize_app === 'function') {
    try { await callNative(bridge, 'minimize_app'); } catch (e) { /* 무시 */ }
  }
}
async function toggleMaximizeWindow() {
  const bridge = nativeApi();
  if (bridge && typeof bridge.toggle_maximize_app === 'function') {
    try {
      const res = await callNative(bridge, 'toggle_maximize_app');
      const btn = $('winMaxBtn');
      if (btn && res && typeof res === 'object' && typeof res.maximized === 'boolean') {
        btn.textContent = res.maximized ? '❐' : '□';
        btn.title = res.maximized ? '되돌리기' : '최대화';
      }
    } catch (e) { /* 무시 */ }
  }
}

/* ---------- 종료 ---------- */
async function askQuit() {
  if (quitting) return;
  const ok = await confirmDialog('종료', '화두를 종료할까요? 메모는 이미 저장돼 있어요.', '종료');
  if (!ok) return;
  quitting = true;
  const bridge = nativeApi();
  if (bridge && typeof bridge.quit_app === 'function') {
    // 네이티브(pywebview) 앱: 창을 닫고 서버도 함께 종료
    try {
      await callNative(bridge, 'quit_app');
      return;
    } catch (e) { /* 아래 HTTP 종료로 대체 */ }
  }
  try { await api('POST', '/api/quit', {}); } catch (e) { /* 이미 꺼져 있을 수 있어요 */ }
  showGoodbye();
}
function showGoodbye() {
  document.body.textContent = '';
  document.body.className = '';
  const box = document.createElement('div');
  box.className = 'goodbye';
  const h = document.createElement('div');
  h.className = 'goodbye-title';
  h.textContent = '화두를 종료했어요';
  const p = document.createElement('div');
  p.className = 'goodbye-note';
  p.textContent = '메모는 문서(Documents)/Hwadu/hwadu_data.json에 자동 저장돼 있어요.\n이 창은 닫아도 됩니다. 다시 열려면 Hwadu 앱을 실행해 주세요.';
  box.append(h, p);
  document.body.appendChild(box);
}

/* ---------- 모달 ---------- */
function openModal(contentEl) {
  modalLayer.textContent = '';
  const box = document.createElement('div');
  box.className = 'modal';
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-modal', 'true');
  box.appendChild(contentEl);
  modalLayer.appendChild(box);
  modalLayer.hidden = false;
}
function closeModal() {
  modalLayer.hidden = true;
  modalLayer.textContent = '';
}
function confirmDialog(title, body, confirmLabel) {
  return new Promise((resolve) => {
    const frag = document.createElement('div');
    const h = document.createElement('h3'); h.textContent = title;
    const p = document.createElement('p'); p.textContent = body;
    const actions = document.createElement('div'); actions.className = 'modal-actions';
    const cancel = document.createElement('button'); cancel.type = 'button'; cancel.className = 'btn'; cancel.textContent = '취소';
    const ok = document.createElement('button'); ok.type = 'button'; ok.className = 'btn primary'; ok.textContent = confirmLabel || '확인';
    actions.append(cancel, ok);
    frag.append(h, p, actions);
    openModal(frag);
    const finish = (val) => { modalCancel = null; closeModal(); resolve(val); };
    modalCancel = () => finish(false);
    cancel.addEventListener('click', () => finish(false));
    ok.addEventListener('click', () => finish(true));
    setTimeout(() => cancel.focus(), 30);
  });
}
function openLabelsModal() {
  const room = activeRoom();
  if (!room) return;
  const labels = labelsOf(room);
  const frag = document.createElement('div');
  const h = document.createElement('h3'); h.textContent = '화자 이름';
  const p = document.createElement('p'); p.textContent = '이 방에서 오른쪽·왼쪽 말풍선에 쓰는 두 화자의 이름이에요.';
  const l1 = document.createElement('label'); l1.textContent = '오른쪽 말풍선 (나)'; l1.htmlFor = 'labelMeInput';
  const i1 = document.createElement('input'); i1.type = 'text'; i1.id = 'labelMeInput'; i1.value = labels.me; i1.maxLength = MAX_LABEL_LEN; i1.placeholder = '나';
  const l2 = document.createElement('label'); l2.textContent = '왼쪽 말풍선 (반문·상대방)'; l2.htmlFor = 'labelOtherInput';
  const i2 = document.createElement('input'); i2.type = 'text'; i2.id = 'labelOtherInput'; i2.value = labels.other; i2.maxLength = MAX_LABEL_LEN; i2.placeholder = '반문';
  const actions = document.createElement('div'); actions.className = 'modal-actions';
  const cancel = document.createElement('button'); cancel.type = 'button'; cancel.className = 'btn'; cancel.textContent = '취소';
  const ok = document.createElement('button'); ok.type = 'button'; ok.className = 'btn primary'; ok.textContent = '저장';
  const submit = async () => {
    const me = i1.value.trim().slice(0, MAX_LABEL_LEN) || DEFAULT_LABELS.me;
    const other = i2.value.trim().slice(0, MAX_LABEL_LEN) || DEFAULT_LABELS.other;
    modalCancel = null;
    closeModal();
    try {
      state = await api('PATCH', '/api/rooms/' + enc(room.id), { labels: { me: me, other: other } });
      render();
      showToast('화자 이름을 바꿨어요');
    } catch (e) { showToast(e.message || '저장하지 못했어요'); }
    focusInput();
  };
  ok.addEventListener('click', submit);
  cancel.addEventListener('click', () => { modalCancel = null; closeModal(); focusInput(); });
  [i1, i2].forEach((inp) => inp.addEventListener('keydown', (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === 'Enter') { e.preventDefault(); submit(); }
  }));
  modalCancel = () => { modalCancel = null; closeModal(); focusInput(); };
  frag.append(h, p, l1, i1, l2, i2, actions);
  actions.append(cancel, ok);
  openModal(frag);
  setTimeout(() => { i1.focus(); i1.select(); }, 30);
}

/* ---------- 이벤트 연결 ---------- */
function bindEvents() {
  const setHTML = (id, html) => { const el = $(id); if (el) el.innerHTML = html; };
  const on = (id, ev, fn) => { const el = $(id); if (el) el.addEventListener(ev, fn); };

  setHTML('sidebarToggle', ICONS.panel);
  setHTML('newDocBtn', ICONS.newDoc);
  setHTML('labelsBtn', ICONS.gadada);
  setHTML('copyBtn', ICONS.copy);
  setHTML('exportBtn', ICONS.save);
  setHTML('quitBtn', ICONS.power);
  updateThemeButton();

  on('newDocBtn', 'click', createRoom);
  on('sidebarToggle', 'click', () => setSidebarCollapsed(!sidebarCollapsed));
  on('backdrop', 'click', () => setSidebarCollapsed(true));
  on('themeBtn', 'click', toggleTheme);
  on('labelsBtn', 'click', openLabelsModal);
  on('copyBtn', 'click', copyMarkdown);
  on('exportBtn', 'click', exportMarkdown);
  on('quitBtn', 'click', askQuit);
  on('winMinBtn', 'click', minimizeWindow);
  on('winMaxBtn', 'click', toggleMaximizeWindow);
  on('winCloseBtn', 'click', askQuit);
  // 제목 표시줄의 창 버튼을 누를 때는 창 끌기(drag)가 시작되지 않게 한다.
  const winControls = document.querySelector('.window-controls');
  if (winControls) {
    const stopDrag = (e) => { e.stopPropagation(); };
    winControls.addEventListener('mousedown', stopDrag, true);
    winControls.addEventListener('pointerdown', stopDrag, true);
  }
  on('spkMe', 'click', () => setSpeaker('me'));
  on('spkOther', 'click', () => setSpeaker('other'));
  on('sendBtn', 'click', sendMessage);
  on('noticeClose', 'click', hideNotice);
  on('noticeRetry', 'click', () => window.location.reload());

  const titleEl = $('roomTitle');
  if (titleEl) {
    titleEl.addEventListener('click', (e) => {
      if (e.target && e.target.tagName === 'INPUT') return;
      beginTitleEdit();
    });
    titleEl.addEventListener('keydown', (e) => {
      if (e.target !== titleEl || editingTitle) return;
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); beginTitleEdit(); }
    });
  }

  let isComposingLocal = false;
  if (inputEl) {
    inputEl.addEventListener('input', () => { autoResizeInput(); updateSendDisabled(); });
    inputEl.addEventListener('keydown', (e) => {
      const isTab = (e.key === 'Tab' || e.code === 'Tab');
      if (isTab && !e.shiftKey && !e.metaKey && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        if (isComposingLocal) {
          // 한글 조합 중에 Tab을 누르면 조합 중인 글자를 먼저 확정한다.
          try { inputEl.blur(); } catch (err) { /* 무시 */ }
          isComposingLocal = false;
          toggleSpeaker();
          try { inputEl.setSelectionRange(inputEl.value.length, inputEl.value.length); } catch (err) { /* 무시 */ }
        } else {
          toggleSpeaker();
        }
        return;
      }
      // 한글·일본어 등 IME 조합 중 Enter는 '글자 확정'용이므로 전송하지 않는다.
      // (Safari는 compositionend가 먼저 와서 isComposing이 false이고 keyCode가 229로 온다.)
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === 'Enter' && !e.shiftKey && !e.altKey) {
        e.preventDefault();
        sendMessage();
      }
    });
    inputEl.addEventListener('compositionstart', () => { isComposingLocal = true; });
    inputEl.addEventListener('compositionend', () => { isComposingLocal = false; });
  }

  if (modalLayer) {
    modalLayer.addEventListener('click', (e) => {
      if (e.target !== modalLayer) return;
      if (modalCancel) modalCancel(); else closeModal();
    });
  }
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && modalLayer && !modalLayer.hidden) {
      if (e.isComposing || e.keyCode === 229) return;
      if (modalCancel) modalCancel(); else { closeModal(); focusInput(); }
    }
  });
  window.addEventListener('resize', () => {
    if (!isMobile() && sidebarCollapsed && state && state.settings && state.settings.sidebar_collapsed) {
      // 모바일에서 접힌 사이드바가 데스크톱으로 넓어지면 펼쳐 준다.
      sidebarCollapsed = false;
      applySidebar();
    }
  });
}

/* ---------- 시작 ---------- */
async function init() {
  bindEvents();
  render();
  if (!state) {
    try {
      state = await api('GET', '/api/state');
    } catch (e) {
      showNotice({
        title: '서버에 연결하지 못했어요',
        body: '화두(Hwadu)를 다시 실행해 주세요.'
      });
      return;
    }
  }
  ready = true;
  if (!state.settings) state.settings = { theme: null, sidebar_collapsed: null };
  const savedTheme = state.settings.theme;
  if (savedTheme === 'dark' || savedTheme === 'light') {
    theme = savedTheme;
  } else {
    theme = (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) ? 'dark' : 'light';
  }
  applyTheme();

  if (typeof state.settings.sidebar_collapsed === 'boolean') {
    sidebarCollapsed = state.settings.sidebar_collapsed;
  } else {
    sidebarCollapsed = isMobile();
  }
  applySidebar();

  render({ scroll: 'bottom' });
  autoResizeInput();
  focusInput();

  if (window.matchMedia) {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = (e) => {
      if (!state.settings.theme) {
        theme = e.matches ? 'dark' : 'light';
        applyTheme();
      }
    };
    if (mq.addEventListener) mq.addEventListener('change', onChange);
    else if (mq.addListener) mq.addListener(onChange);
  }
}

init();

</script>

</body>

</html>
"""


def render_page(store: Store) -> bytes:
    """현재 상태를 HTML 안에 안전하게 끼워 넣어 페이지를 만든다."""
    state = store.state()
    payload = json.dumps(state, ensure_ascii=False)
    payload = (
        payload.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    page = HTML_TEMPLATE.replace("/*__INITIAL_STATE__*/null", payload, 1)
    return page.encode("utf-8")


# --------------------------------------------------------------------------
# HTTP 서버
# --------------------------------------------------------------------------
class HwaduServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, server_address, RequestHandlerClass, on_quit=None):
        super().__init__(server_address, RequestHandlerClass)
        self.on_quit = on_quit


def make_handler(store: Store):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Hwadu/1.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, format, *args):  # noqa: A002 - 조용히 지나간다
            return

        def _write(self, status: int, body, ctype: str = "application/json; charset=utf-8", extra=None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if extra:
                for key, value in extra.items():
                    self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def _json(self, status: int, obj) -> None:
            self._write(status, json.dumps(obj, ensure_ascii=False))

        def _error(self, status: int, message: str) -> None:
            self._json(status, {"error": message})

        def _read_json(self) -> dict:
            raw_len = self.headers.get("Content-Length")
            if not raw_len:
                return {}
            try:
                length = int(raw_len)
            except ValueError:
                raise ApiError(400, "요청 길이가 올바르지 않아요")
            if length > MAX_BODY:
                raise ApiError(413, "요청이 너무 커요")
            raw = self.rfile.read(length) if length > 0 else b""
            if not raw:
                return {}
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                raise ApiError(400, "JSON 형식이 올바르지 않아요")
            if not isinstance(data, dict):
                raise ApiError(400, "JSON 객체가 필요해요")
            return data

        def _parts(self):
            path = urlsplit(self.path).path
            return [unquote(p) for p in path.split("/") if p]

        def _dispatch(self, method: str) -> None:
            try:
                parts = self._parts()

                if method == "GET" and not parts:
                    self._write(200, render_page(store), "text/html; charset=utf-8")
                    return
                if method == "GET" and parts == ["favicon.ico"]:
                    self.send_response(204)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if not parts or parts[0] != "api":
                    raise ApiError(404, "페이지를 찾을 수 없어요")
                sub = parts[1:]

                if method == "GET" and sub == ["ping"]:
                    self._json(200, {"app": APP_ID, "name": "화두", "version": 1})
                    return

                if method == "POST" and sub == ["quit"]:
                    # 응답을 보낸 뒤 서버를 깔끔하게 내리고, 네이티브 창이 있으면 함께 닫는다.
                    self.close_connection = True
                    self._write(
                        200,
                        json.dumps({"ok": True}),
                        extra={"Connection": "close"},
                    )
                    server = self.server

                    def _stop_server():
                        time.sleep(0.1)
                        try:
                            server.shutdown()
                        except Exception:
                            pass
                        cb = getattr(server, "on_quit", None)
                        if cb is not None:
                            try:
                                cb()
                            except Exception:
                                pass

                    threading.Thread(target=_stop_server, daemon=True).start()
                    return

                if method == "GET" and sub == ["state"]:
                    self._json(200, store.state())
                    return

                if (
                    method == "GET"
                    and len(sub) == 3
                    and sub[0] == "rooms"
                    and sub[2] == "export.md"
                ):
                    room_id = sub[1]
                    markdown = store.markdown(room_id)
                    name = store.room_name(room_id)
                    disposition = (
                        'attachment; filename="memo.md"; '
                        "filename*=UTF-8''" + quote(name + ".md", safe="")
                    )
                    self._write(
                        200,
                        markdown,
                        "text/markdown; charset=utf-8",
                        {"Content-Disposition": disposition},
                    )
                    return

                if method == "POST" and sub == ["rooms"]:
                    body = self._read_json()
                    self._json(200, store.create_room(body.get("name")))
                    return

                if method == "POST" and sub == ["settings"]:
                    body = self._read_json()
                    self._json(200, store.update_settings(body))
                    return

                if len(sub) >= 2 and sub[0] == "rooms":
                    room_id = sub[1]
                    if method == "PATCH" and len(sub) == 2:
                        self._json(200, store.update_room(room_id, self._read_json()))
                        return
                    if method == "DELETE" and len(sub) == 2:
                        self._json(200, store.delete_room(room_id))
                        return
                    if method == "POST" and len(sub) == 3 and sub[2] == "messages":
                        body = self._read_json()
                        self._json(
                            200,
                            store.add_message(room_id, body.get("speaker"), body.get("text")),
                        )
                        return
                    if len(sub) == 4 and sub[2] == "messages":
                        msg_id = sub[3]
                        if method == "PATCH":
                            self._json(
                                200,
                                store.update_message(room_id, msg_id, self._read_json()),
                            )
                            return
                        if method == "DELETE":
                            self._json(200, store.delete_message(room_id, msg_id))
                            return
                raise ApiError(404, "요청한 주소를 찾을 수 없어요")
            except ApiError as e:
                self._error(e.status, e.message)
            except Exception as e:  # noqa: BLE001
                self._error(500, f"서버 오류: {e}")

        def do_GET(self):  # noqa: N802
            self._dispatch("GET")

        def do_POST(self):  # noqa: N802
            self._dispatch("POST")

        def do_PATCH(self):  # noqa: N802
            self._dispatch("PATCH")

        def do_DELETE(self):  # noqa: N802
            self._dispatch("DELETE")

    return Handler


# --------------------------------------------------------------------------
# 네이티브 데스크톱 창 (pywebview)
# --------------------------------------------------------------------------
def load_webview():
    """pywebview가 설치돼 있을 때만 모듈을 돌려준다 (없으면 브라우저 모드로 연다)."""
    try:
        import webview  # type: ignore
        return webview
    except Exception:
        return None


def safe_export_name(filename: str) -> str:
    """저장 대화상자에 넘길 안전한 .md 파일 이름을 만든다."""
    name = str(filename or "메모.md")
    for ch in '/\\:*?"<>|':
        name = name.replace(ch, " ")
    name = "".join(ch for ch in name if ch >= " ")
    name = " ".join(name.split())[:80].strip() or "메모"
    if not name.lower().endswith(".md"):
        name += ".md"
    return name


def write_text_file(path: Path, content: str) -> None:
    os.makedirs(path.parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)


class NativeApi:
    """pywebview 창의 window.pywebview.api.* 로 노출되는 JS API."""

    def __init__(self):
        self._server = None
        self._window = None
        self._webview = None
        self._is_maximized = False
        self._saved_geom = None

    def _attach(self, webview_mod, window, server) -> None:
        self._webview = webview_mod
        self._window = window
        self._server = server

    def _report(self, ok: bool, path=None, cancelled: bool = False, error=None) -> dict:
        result = {"ok": bool(ok)}
        if path:
            result["path"] = str(path)
        if cancelled:
            result["cancelled"] = True
        if error:
            result["error"] = str(error)
        return result

    def save_markdown(self, filename, content):
        """네이티브 저장 대화상자로 .md를 저장한다. 창이 없으면 ~/Downloads에 저장."""
        name = safe_export_name(filename)
        text = "" if content is None else str(content)
        window = self._window
        webview_mod = self._webview

        if window is not None and webview_mod is not None:
            dialog_type = getattr(webview_mod, "SAVE_DIALOG", None)
            try:
                result = window.create_file_dialog(
                    dialog_type,
                    save_filename=name,
                    file_types=("Markdown (*.md)", "All files (*.*)"),
                )
            except TypeError:
                try:
                    result = window.create_file_dialog(dialog_type, save_filename=name)
                except Exception as e:  # noqa: BLE001
                    return self._report(False, error=f"저장 창을 열지 못했어요: {e}")
            except Exception as e:  # noqa: BLE001
                return self._report(False, error=f"저장 창을 열지 못했어요: {e}")

            if not result:
                return self._report(False, cancelled=True)
            if isinstance(result, (list, tuple)):
                target = result[0] if result else None
            else:
                target = result
            if not target:
                return self._report(False, cancelled=True)
            path = Path(str(target))
            if path.suffix.lower() != ".md" and path.suffix == "":
                path = path.with_name(path.name + ".md")
            try:
                write_text_file(path, text)
            except OSError as e:
                return self._report(False, error=f"파일을 저장하지 못했어요: {e}")
            return self._report(True, path=path)

        # 창이 없는(헤드리스/브라우저) 환경: ~/Downloads 에 저장한다.
        try:
            downloads = Path.home() / "Downloads"
            path = downloads / name
            if path.exists():
                stem, suffix = path.stem, path.suffix
                for i in range(2, 1000):
                    candidate = downloads / f"{stem} ({i}){suffix}"
                    if not candidate.exists():
                        path = candidate
                        break
            write_text_file(path, text)
        except OSError as e:
            return self._report(False, error=f"파일을 저장하지 못했어요: {e}")
        return self._report(True, path=path)

    def minimize_app(self):
        """창을 최소화한다."""
        window = self._window
        if window is None:
            return {"ok": False, "error": "창이 없어요"}
        try:
            window.minimize()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
        return {"ok": True}

    def toggle_maximize_app(self):
        """창을 최대화하거나, 최대화 전 크기·위치로 되돌린다."""
        window = self._window
        if window is None:
            return {"ok": False, "error": "창이 없어요"}
        try:
            if not self._is_maximized:
                # 최대화 직전 창 크기·위치를 기록해 둔다.
                try:
                    self._saved_geom = (
                        int(window.x),
                        int(window.y),
                        int(window.width),
                        int(window.height),
                    )
                except Exception:  # noqa: BLE001
                    self._saved_geom = None
                if hasattr(window, "maximize"):
                    window.maximize()
                else:
                    window.toggle_fullscreen()
                self._is_maximized = True
            else:
                if hasattr(window, "restore"):
                    window.restore()
                # macOS 프레임리스(Cocoa) 창에서도 최대화 전 크기·위치로 항상 돌아오게 명시적으로 복원
                geom = self._saved_geom
                if geom is not None:
                    try:
                        x, y, w, h = geom
                        if hasattr(window, "resize"):
                            window.resize(int(w), int(h))
                        if hasattr(window, "move"):
                            window.move(int(x), int(y))
                    except Exception:  # noqa: BLE001
                        pass
                self._is_maximized = False
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}
        return {"ok": True, "maximized": self._is_maximized}

    def quit_app(self):
        """창을 닫고 로컬 HTTP 서버까지 깔끔하게 내린다."""
        window = self._window
        server = self._server

        def _close():
            time.sleep(0.05)
            if window is not None:
                try:
                    window.destroy()
                except Exception:
                    pass
            if server is not None:
                try:
                    server.shutdown()
                except Exception:
                    pass
                try:
                    server.server_close()
                except Exception:
                    pass

        threading.Thread(target=_close, daemon=True).start()
        return {"ok": True}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="화두(Hwadu) - 로컬 채팅형 메모장")
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="사용할 포트 (기본: 빈 포트 자동. 브라우저 모드에서는 18765부터)",
    )
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")
    parser.add_argument(
        "--no-window",
        "--headless",
        dest="no_window",
        action="store_true",
        help="네이티브 창 없이 로컬 HTTP 서버만 실행 (테스트·브라우저용)",
    )
    parser.add_argument(
        "--data",
        type=Path,
        default=DEFAULT_DATA,
        help="데이터 파일 경로 (기본: ~/Documents/Hwadu/hwadu_data.json)",
    )
    args = parser.parse_args(argv)

    webview_mod = None if args.no_window else load_webview()
    native = webview_mod is not None

    if native:
        # 네이티브 창은 빈 포트(0)에 서버를 띄워 충돌 없이 연다.
        candidates = [0] if args.port is None else [args.port]
        if args.port == 0:
            candidates = [0]
    else:
        base_port = DEFAULT_PORT if args.port is None else args.port
        if base_port == 0:
            candidates = [0]
        elif args.port is not None:
            candidates = [base_port]
        else:
            candidates = [DEFAULT_PORT + i for i in range(PORT_TRIES)]

        # 이미 실행 중인 화두가 있으면 새로 띄우지 않고 다시 연다.
        for port in candidates:
            if port and probe_existing(port):
                url = f"http://{HOST}:{port}/"
                say(f"화두가 이미 실행 중이에요: {url}")
                if not args.no_browser:
                    webbrowser.open(url)
                return 0

    # 저장 폴더(~/Documents/Hwadu)를 자동으로 만든다.
    try:
        os.makedirs(args.data.parent, exist_ok=True)
    except OSError as e:
        say(f"저장 폴더를 만들지 못했어요: {args.data.parent} ({e})")
        return 1

    try:
        store = Store(args.data)
    except OSError as e:
        say(f"데이터 파일을 저장하지 못했어요: {args.data} ({e})")
        return 1
    handler = make_handler(store)

    httpd = None
    for port in candidates:
        try:
            httpd = HwaduServer((HOST, port), handler)
            break
        except OSError:
            continue
    if httpd is None:
        try:
            httpd = HwaduServer((HOST, 0), handler)
        except OSError as e:
            say(f"서버를 열지 못했어요: {e}")
            return 1

    port = httpd.server_address[1]
    url = f"http://{HOST}:{port}/"
    say("화두가 켜졌어요.")
    say(f"  주소: {url}")
    say(f"  저장: {store.path}")

    if native:
        holder = {"window": None}

        def _on_quit_from_http():
            window = holder.get("window")
            if window is not None:
                try:
                    window.destroy()
                except Exception:
                    pass

        httpd.on_quit = _on_quit_from_http

        api = NativeApi()
        window = webview_mod.create_window(
            "Hwadu",
            url,
            width=980,
            height=720,
            min_size=(380, 520),
            js_api=api,
            frameless=True,
            easy_drag=False,
        )
        holder["window"] = window
        api._attach(webview_mod, window, httpd)

        serve_thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True
        )
        serve_thread.start()
        say("  끄려면 창을 닫거나 화면의 종료 버튼을 눌러 주세요")

        try:
            webview_mod.start()
        finally:
            try:
                httpd.shutdown()
            except Exception:
                pass
            try:
                httpd.server_close()
            except Exception:
                pass
        return 0

    say("  끄려면 화면의 종료 버튼(또는 터미널에서 Ctrl+C)")

    if not args.no_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()

    try:
        httpd.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        say("\n꺼졌어요. 다음에 다시 실행하면 메모가 그대로 남아 있어요.")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
