# 화두 (Hwadu) — 90년대 레트로 워드 감성 채팅형 메모장

<img src="icon.png" width="96" alt="Hwadu icon">

채팅처럼 한 줄씩 메모하고, **Tab 한 번**으로 화자를 바꿔 '반문(상대방)' 말풍선까지 번갈아 쓰는 데스크톱 메모장입니다.
화면은 90년대 레트로 워드(화두 97) 감성이고, **pywebview 네이티브 창**으로 열려 브라우저 없이 독립된 앱처럼 동작합니다.
메모는 이 Mac 안에만 저장됩니다. 계정도, 서버도, 인터넷 연결도 필요 없어요.

## 다운로드 & 실행 (macOS)

1. **[Releases](https://github.com/whotootee/hwadu-memo/releases)** 페이지에서 최신 버전의 `Hwadu-mac.zip`을 내려받습니다.
2. 압축을 풀고 `Hwadu.app`을 엽니다.
3. 처음 실행할 때 "확인되지 않은 개발자" 경고가 뜨면, **Hwadu.app을 우클릭(또는 Control+클릭) → [열기] → [열기]** 를 누릅니다.
   한 번만 이렇게 하면 이후에는 더블클릭으로 열립니다.
4. 경고 창에 [열기]가 안 보이면: **시스템 설정 → 개인정보 보호 및 보안 → 아래쪽 '확인 없이 열기'** 를 누르세요.
5. 처음 실행하면 `사용 가이드` 방이 열려 있습니다. 메모는 `문서(Documents)/Hwadu/hwadu_data.json`에 자동 저장됩니다.
   (Mac이 '문서 폴더 접근'을 물으면 [허용]을 눌러 주세요.)

## 주요 기능

- **화두 97 UI**: 네이비 타이틀바, 눈금자, 상태바, 메뉴 툴바가 있는 90년대 레트로 워드 감성의 화면
- **채팅형 메모**: Enter로 보내기, Shift+Enter로 줄바꿈, Tab으로 화자 전환(나 ↔ 반문)
- **메모 방**: 왼쪽 목록에서 방 고르기 · 이름 바꾸기 · 삭제, 툴바 `새 문서`로 새 방 만들기
- **사용 가이드**: 처음 실행하면 `사용 가이드` 방에 간단한 사용법이 들어 있어요
- **.md 저장 / 복사**: 툴바 `저장`을 누르면 macOS 저장 대화상자로 `.md` 파일 저장, `복사`는 마크다운으로 클립보드 복사
- **화자 이름 바꾸기**: `나` / `반문` 대신 원하는 이름으로 변경
- **다크 모드**: 툴바 `해·달` 버튼으로 라이트 ↔ 다크 전환
- **자동 저장**: `~/Documents/Hwadu/hwadu_data.json`에 즉시 저장 (앱 안에 번들되지 않아 업데이트해도 유지)
- **오프라인·계정 없음**: 로컬(127.0.0.1)에서만 동작하며 외부로 아무것도 보내지 않습니다

## 단축키

| 키 | 동작 |
| --- | --- |
| `Tab` | 화자 바꾸기 (나 ↔ 반문) |
| `Enter` | 보내기 |
| `Shift+Enter` | 줄바꿈 |

## 백업

`~/Documents/Hwadu/hwadu_data.json` 파일을 복사해 두면 백업됩니다.

## 파일 구성

| 파일 | 설명 |
| --- | --- |
| `chat_memo.py` | 앱 본체 (UI + 로컬 HTTP 서버 + pywebview 네이티브 창) |
| `icon.png` | 앱 아이콘 원본 (1024×1024) |
| `requirements.txt` | `pywebview>=5.0`, `pyinstaller>=6.0` |
| `build_mac.sh` | `icon.icns` 생성 + `Hwadu.app` 빌드 + zip 패키징 스크립트 |
| `.gitignore` | 빌드 산출물·임시 파일 제외 |

## 소스에서 실행하기

Python 3.9 이상이 필요합니다.

```bash
pip install -r requirements.txt
python3 chat_memo.py
```

- 실행하면 `Hwadu` 네이티브 창이 열립니다. (pywebview가 없는 환경이면 기본 브라우저로 열립니다.)
- 옵션:
  - `--no-window` (또는 `--headless`): 네이티브 창 없이 로컬 HTTP 서버만 실행 (테스트·브라우저용)
  - `--port N`: 사용할 포트 지정 (기본: 빈 포트 자동)
  - `--no-browser`: 브라우저를 자동으로 열지 않음
  - `--data 경로`: 데이터 JSON 경로 지정

## Mac 앱(.app)으로 빌드하기

macOS에서 이 폴더를 두고 터미널을 연 뒤:

```bash
bash build_mac.sh
```

스크립트가 자동으로 하는 일:

1. `.build-venv` 가상환경을 만들고 `requirements.txt` 설치
2. `sips` + `iconutil`로 `icon.png` → `icon.icns` 생성 (`.build-icon.iconset/`에 필요한 크기 전부 생성)
3. PyInstaller로 `dist/Hwadu.app` 빌드 (`--windowed`, 번들 ID `com.hwadu.app`)
4. `dist/Hwadu-mac.zip` 생성 (`zip -r -y`, 심볼릭 링크 보존)

빌드가 끝나면 `dist/Hwadu-mac.zip`이 만들어집니다. (처음 한 번은 인터넷 연결이 필요해요.)
