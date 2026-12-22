# Split Trader

Windows에서 동작하는 분할매매 데스크톱 앱입니다. 국내 주식은 키움 OpenAPI+, 미국 주식은 하나증권 1Q OpenAPI에 연결할 수 있습니다. 차수마다 매수 조건과 익절 목표를 따로 설정합니다.

## 기본 매매 전략

Split Trader는 종목별 매수 물량을 여러 **차수**로 나누고, 각 차수의 매수가를 기준으로 따로 매도합니다.

1. **첫 진입**은 자동 진입으로 설정한 종목에 보유 차수가 없을 때 가능합니다. 매수 스위치가 켜져 있어야 하며, 청산 후 재진입에 별도 하락폭을 설정했다면 그 조건도 적용됩니다.
2. **추가 매수**는 현재 보유 중인 가장 깊은 차수의 실제 평균 매수가를 기준으로 합니다. 가격이 다음 차수에 설정한 하락폭만큼 내려오면 그 차수의 매수를 검토합니다. 차수별 금액과 최대 차수로 종목에 투입할 금액을 관리합니다.
3. **차수별 익절**은 각 차수의 평균 매수가에 해당 차수의 익절률을 적용합니다. 매도 스위치가 켜져 있고 시세가 목표가에 도달하면 그 차수의 매도 주문을 낼 수 있습니다. 주문 유형, 거래 시간, 호가와 유동성에 따라 실제 체결 가격과 수량은 달라질 수 있습니다.

아래 DB 등록 예제는 **1차 익절 +4%, 2차 진입 −3%, 2차 익절 +2%**를 사용합니다. 예를 들어 1차가 10,000원에 체결되면 1차 익절 판단가는 10,400원이고, 2차 매수 판단가는 9,700원입니다. 2차가 9,700원에 체결되면 2차 익절 판단가는 9,894원입니다. 실제 주문에는 시장의 호가 단위가 적용될 수 있습니다.

하락이 이어지면 추가 매수로 투자금이 늘면서 평가손실도 커질 수 있습니다. 반등이 짧거나 거래가 드물면 매도 기회가 줄어듭니다. 실주문을 켜기 전에 시뮬레이션 또는 Dry-run으로 동작을 확인하세요.

### 목표 실현수익률을 정하고 확인하는 방법

| 지표 | 계산과 해석 |
|---|---|
| 차수별 익절률 | 해당 차수의 평균 매수가에 적용하는 목표 가격 상승률입니다. 거래 비용 차감 전 기준입니다. |
| 체결별 순실현수익률 | 실제 매도대금에서 해당 매수원금과 앱에 설정된 수수료·거래세 추정액을 뺀 뒤 매수원금으로 나눕니다. |
| 월간 순실현수익률(별도 집계 예시) | 월간 순실현손익 합계를 월초에 정한 전략 운용자금으로 나눕니다. 월별 비교에는 같은 기준을 사용하고, 월중 입출금이 있으면 별도로 기록합니다. |

예를 들어 월초 전략 운용자금이 1,000만 원이고 **월간 순실현수익률 +1%**를 점검 목표로 잡으면, 월간 순실현손익 기준은 **+10만 원**입니다. 이 수치는 지표 계산 예시이며 앱의 기본 목표, 예상 수익률, 보장 수익률에 해당하지 않습니다.

실현수익이 플러스여도 보유분의 평가손실이 더 크면 계좌 전체 손익은 마이너스일 수 있습니다. 월간 실현손익을 볼 때 **미실현손익, 전체 계좌 평가액 변화, 매도 횟수, 최대 낙폭**도 함께 확인하세요. 미국 주식을 원화로 평가할 때는 환율 효과도 구분하는 편이 좋습니다.

## 1. 증권사 연결 없이 체험하기

Git, [uv](https://docs.astral.sh/uv/getting-started/installation/), 64비트 Python 3.12 이상이 필요합니다. Windows PowerShell에서 실행하세요.

```powershell
git clone https://github.com/yms9654/split-trader.git
Set-Location split-trader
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

### 국내 · 키움 OpenAPI+ 신청

1. 키움증권 계좌와 홈페이지 로그인 정보를 준비합니다.
2. 키움증권 홈페이지에서 **고객서비스 → 다운로드 → Open API → 키움 Open API+ → 서비스 사용 등록/해지**로 이동합니다. 로그인 후 **사용 신청하러 가기**에서 등록합니다. [키움 OpenAPI+ 공식 안내](https://www3.kiwoom.com/h/customer/download/VOpenApiInfoView?dummyVal=0)
3. 같은 안내 페이지에서 **키움 Open API+ 모듈 다운로드**를 선택하고 Windows에 설치합니다.
4. 아래 방법으로 키움 사이드카를 띄운 다음 OpenAPI+ 로그인 창에서 로그인합니다. `my_magic.cfg`의 `KIWOOM_OCX_ACCOUNT`에는 조회할 계좌번호 10자리를 넣습니다. 이 연결은 Windows OpenAPI+ OCX를 사용하며 REST 앱키 발급 단계가 필요 없습니다.

### 미국 · 하나증권 1Q OpenAPI OCX 이용 문의

1. 하나증권 로그인 정보, 해외주식 거래가 가능한 계좌, 해당 로그인에 사용할 공동인증서와 비밀번호를 준비합니다.
2. 하나증권 고객지원센터 **1588-3111** 또는 거래 영업점에 **Windows용 1Q OpenAPI OCX(1QApiAgent) 신규 이용 가능 여부, 신청 절차, 설치 파일 받는 곳**을 문의합니다. 이 문서 작성 시점에 OCX의 신규 신청·설치 공개 링크는 확인되지 않았습니다. [하나증권 고객지원](https://www.hanaw.com/main/customer/customer/CS_010500_P.cmd)
3. 증권사에서 받은 OCX를 설치하고 계좌 사용 권한을 확인한 뒤, 아래 설정과 기동 절차를 진행합니다.

하나 개발자센터의 **App Key·App Secret 발급 안내는 REST API용**입니다. 공유본의 미국 앱은 1Q OpenAPI OCX로 로그인합니다. 설정의 `HANA_SIDECAR_TOKEN`은 같은 PC에서 앱과 사이드카를 연결하는 로컬 토큰이므로 2단계에서 생성한 값을 사용하세요. [하나 REST API 신청 안내](https://developers.hanaw.com/guides/apply)

### 32비트 Python과 사이드카 설치

64비트 앱과 32비트 사이드카는 각각 별도 프로세스입니다. 별도의 **32비트 Python 3.9 이상**을 설치한 뒤 아래 경로를 자신의 Python 경로로 바꾸세요.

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
