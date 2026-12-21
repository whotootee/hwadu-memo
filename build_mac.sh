#!/usr/bin/env bash
# 화두(Hwadu) macOS 앱 빌드 스크립트
# 사용법: 이 폴더에서 터미널을 열고  bash build_mac.sh
set -euo pipefail

cd "$(dirname "$0")"

say() { printf '%s\n' "$*"; }
fail() { printf '오류: %s\n' "$*" >&2; exit 1; }

# 1) 기본 확인
if ! command -v python3 >/dev/null 2>&1; then
  fail "python3를 찾지 못했어요. https://www.python.org/downloads/macos/ 에서 Python 3를 설치한 뒤 다시 실행해 주세요."
fi
say "Python: $(python3 --version 2>&1)"

for f in chat_memo.py icon.png requirements.txt; do
  if [ ! -f "$f" ]; then
    fail "이 스크립트와 같은 폴더에 $f 파일이 있어야 해요."
  fi
done

if ! command -v sips >/dev/null 2>&1 || ! command -v iconutil >/dev/null 2>&1; then
  fail "sips / iconutil 명령을 찾지 못했어요. macOS에서 실행해 주세요."
fi

# 2) 빌드용 가상환경(.build-venv) 만들기 + requirements.txt 설치
PY=".build-venv/bin/python"
if [ ! -x "$PY" ]; then
  say "빌드용 가상환경(.build-venv)을 만드는 중…"
  python3 -m venv .build-venv || fail "가상환경(.build-venv)을 만들지 못했어요. python3 -m venv 가 동작하는지 확인해 주세요."
fi
say "requirements.txt 설치 중… (pywebview, pyinstaller)"
"$PY" -m pip install --upgrade pip >/dev/null 2>&1 || true
"$PY" -m pip install -r requirements.txt || fail "requirements.txt 설치에 실패했어요. 인터넷 연결을 확인하고 다시 실행해 주세요."

if ! "$PY" -m PyInstaller --version >/dev/null 2>&1; then
  fail "PyInstaller가 설치되지 않았어요. pip install -r requirements.txt 결과를 확인해 주세요."
fi

# 3) icon.png → icon.icns (sips + iconutil)
say "아이콘(icon.icns)을 만드는 중…"
ICONSET=".build-icon.iconset"
rm -rf "$ICONSET"
mkdir -p "$ICONSET"
sips -z 16 16     icon.png --out "$ICONSET/icon_16x16.png"      >/dev/null
sips -z 32 32     icon.png --out "$ICONSET/icon_16x16@2x.png"   >/dev/null
sips -z 32 32     icon.png --out "$ICONSET/icon_32x32.png"      >/dev/null
sips -z 64 64     icon.png --out "$ICONSET/icon_32x32@2x.png"   >/dev/null
sips -z 128 128   icon.png --out "$ICONSET/icon_128x128.png"    >/dev/null
sips -z 256 256   icon.png --out "$ICONSET/icon_128x128@2x.png" >/dev/null
sips -z 256 256   icon.png --out "$ICONSET/icon_256x256.png"    >/dev/null
sips -z 512 512   icon.png --out "$ICONSET/icon_256x256@2x.png" >/dev/null
sips -z 512 512   icon.png --out "$ICONSET/icon_512x512.png"    >/dev/null
cp icon.png "$ICONSET/icon_512x512@2x.png"
iconutil -c icns "$ICONSET" -o icon.icns || fail "iconutil로 icon.icns를 만들지 못했어요."

# 4) Hwadu.app 빌드
say "Hwadu.app 빌드 중… (1~2분 정도 걸려요)"
"$PY" -m PyInstaller --noconfirm --clean --windowed \
  --name "Hwadu" \
  --icon "icon.icns" \
  --osx-bundle-identifier "com.hwadu.app" \
  --hidden-import webview.platforms.cocoa \
  chat_memo.py

if [ ! -d "dist/Hwadu.app" ]; then
  fail "빌드 결과(dist/Hwadu.app)를 찾지 못했어요."
fi

# 5) 보내기용 zip 만들기 (-y: 앱 안의 심볼릭 링크를 그대로 보존)
say "Hwadu-mac.zip 압축 중…"
( cd dist && rm -f Hwadu-mac.zip && zip -r -y Hwadu-mac.zip Hwadu.app >/dev/null )

say ""
say "완성됐어요!"
say "  앱:   $(pwd)/dist/Hwadu.app"
say "  압축: $(pwd)/dist/Hwadu-mac.zip"
say "받는 사람에게는 Hwadu-mac.zip 을 보내면 돼요."
