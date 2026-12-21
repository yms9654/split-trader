# my_magic

Windows에서 동작하는 분할매매 데스크톱 앱입니다. 국내 주식은 키움 OpenAPI+, 미국 주식은 하나증권 1Q OpenAPI에 연결할 수 있습니다. 차수마다 매수 조건과 익절 목표를 따로 설정합니다.

## 1. 증권사 연결 없이 체험하기

Git, [uv](https://docs.astral.sh/uv/getting-started/installation/), 64비트 Python 3.12 이상이 필요합니다. Windows PowerShell에서 실행하세요.

```powershell
git clone https://github.com/yms9654/my_magic-share.git
Set-Location my_magic-share
uv sync --locked
uv run --locked python -m my_magic simulate
```

시뮬레이션은 내장 가격 시나리오를 사용합니다. 증권사 계정이나 운영 DB 없이 실행할 수 있습니다.

## 2. 로컬 설정 준비

```powershell
Copy-Item my_magic.cfg.example my_magic.cfg
uv run --locked python -c "import secrets; print(secrets.token_urlsafe(32))"
```

생성된 토큰을 `my_magic.cfg`에서 사용할 시장의 `*_SIDECAR_TOKEN`에 넣으세요. 두 시장을 사용하면 토큰을 각각 생성합니다. 설정 파일은 저장소 루트에 두고 비공개로 보관하세요. 같은 파일을 앱과 사이드카가 읽습니다.

## 3. 증권사 연결

64비트 앱과 32비트 사이드카는 각각 별도 프로세스입니다. 사용할 증권사의 Windows OpenAPI와 인증 구성 요소를 공식 경로에서 설치하고, 해당 계정에 OpenAPI 이용 권한이 있는지 확인하세요. 별도의 **32비트 Python 3.9 이상**을 설치한 뒤 아래 경로를 자신의 Python 경로로 바꾸세요.

```powershell
$python32 = 'C:\path\to\32bit\python.exe'
& $python32 -c "import struct; assert struct.calcsize('P') == 4"
uv pip install --python $python32 'PyQt5>=5.15' python-dotenv
```

아래에서 **사용할 시장 하나**를 선택하세요. 명령은 모두 저장소 루트에서 실행합니다. 기본 예제는 실주문 잠금과 수동 시작 상태입니다.

| 시장 | `my_magic.cfg`에서 채울 값 | 첫 번째 PowerShell 창에서 실행 |
|---|---|---|
| 국내 | `BROKER=kiwoom_ocx`, `KIWOOM_OCX_ACCOUNT`, `KIWOOM_OCX_SIDECAR_TOKEN` | `& $python32 -u -m sidecar_kiwoom` |
| 미국 | `BROKER=hana`, `HANA_USER_ID`, `HANA_PASSWORD`, `HANA_CERT_PASSWORD`, `HANA_ACCOUNT`, `HANA_ACCOUNT_PW`, `HANA_SIDECAR_TOKEN` | `& $python32 -u -m sidecar_hana` |

키움 로그인 창이 열리면 로그인하고 계좌 조회가 가능한지 확인하세요. 같은 키움 ID로 이미 다른 프로그램이 로그인 중이면 연결에 영향을 줄 수 있습니다. 하나 1Q는 계좌와 인증서가 OpenAPI에서 사용 가능해야 합니다. 사이드카 창에는 접속 토큰이 표시될 수 있으니 캡처나 로그를 공유하기 전에 확인하세요.

두 번째 PowerShell 창에서 사용할 시장의 상태를 확인합니다. `logged_in`이 `True`여야 합니다.

```powershell
# 국내
Invoke-RestMethod http://127.0.0.1:8770/health

# 미국
Invoke-RestMethod http://127.0.0.1:8899/health
```

사이드카는 같은 PC에서 접속하도록 `127.0.0.1`을 유지하세요.

## 4. 종목 DB 준비

브로커별로 별도 SQLite 파일을 사용합니다. 아래 두 방법 중 하나로 준비하세요.

**기존 매직스플릿 DB가 있는 경우**에는 원본 DB 복사본으로 가져오기 결과부터 미리 보세요. 미국은 `--market overseas`와 다른 파일명(예: `us-local.db`)을 씁니다.

```powershell
$env:MY_MAGIC_DB = Join-Path (Get-Location).Path 'kr-local.db'
uv run --locked python -m my_magic import --db 'C:\path\to\source-copy.db' --market domestic
uv run --locked python -m my_magic import --db 'C:\path\to\source-copy.db' --market domestic --commit --store $env:MY_MAGIC_DB
```

**처음 시작하는 경우**에는 아래 예제로 종목 한 개를 빈 DB에 등록하세요. 예제 종목·금액은 동작 확인용입니다. 국내는 원, 미국은 센트를 입력합니다. 미국 예제라면 `AAPL`, `25000`, `us-local.db`처럼 바꾸고 `BROKER=hana`로 설정합니다.

```powershell
$env:MY_MAGIC_DB = Join-Path (Get-Location).Path 'kr-local.db'
@'
import os
from pathlib import Path
from contextlib import closing

from my_magic.engine.models import EntryMode, LevelConfig, OrderType, StockConfig
from my_magic.store.db import connect
from my_magic.store.repository import Repository

code = "005930"
amount = 300_000
db = Path(os.environ["MY_MAGIC_DB"])
db.touch(exist_ok=False)
with closing(connect(db)) as conn:
    levels = {1: LevelConfig(1, 0.0, 4.0, amount),
              2: LevelConfig(2, 3.0, 2.0, amount)}
    Repository(conn).save_stock_config(StockConfig(
        code, 2, EntryMode.AUTO, False, False, OrderType.LIMIT, OrderType.LIMIT, levels
    ))
'@ | uv run --locked python -
```

이 예제에서 추가된 종목은 매수·매도가 모두 꺼진 상태로 시작합니다. 기존에 보유한 종목은 앱 장부에 별도로 반영해야 하므로, 새 DB로 실주문을 열기 전에 증권사 잔고와 장부를 대조하세요.

## 5. 앱 실행

DB를 준비한 PowerShell 창에서 실행하세요. 새 창을 열었다면 `MY_MAGIC_DB`를 다시 지정합니다.

```powershell
uv run --locked python -m my_magic gui
```

시세와 계좌 상태를 확인하고, 처음에는 화면의 Dry-run을 유지하세요. 실거래를 설정할 때는 계좌, 매매 활성화 대상 종목, 매수금액, 가격 간격, 주문가능금액을 확인합니다. 키움은 `KIWOOM_OCX_LIVE_ORDERS`, 하나는 `HANA_LIVE_ORDERS`가 `1`이고 앱에서 Dry-run을 해제해 매매를 시작하면 실주문이 나갈 수 있습니다.

| 증상 | 확인할 항목 |
|---|---|
| 사이드카가 시작되지 않음 | 32비트 Python과 OCX 설치, 해당 포트를 쓰는 기존 프로세스 |
| `logged_in=False` | 증권사 로그인 창, 계좌·인증서 설정, API 이용 등록 |
| 앱에서 401 오류 | 앱과 사이드카가 같은 토큰을 읽는지 확인하고 양쪽을 다시 시작 |
| 종목이 표시되지 않음 | `MY_MAGIC_DB` 경로와 DB의 등록 종목 |
| 장중 주문이 없음 | Dry-run, 매수·매도 스위치, 거래 시간, 목표가, 주문가능금액 |

## 테스트

```powershell
uv run --locked python -m pytest tests -q
```
