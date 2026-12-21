"""하나증권 32bit 사이드카 (http.server 기반, 표준 라이브러리만 사용).

my_magic(64bit)에서 subprocess 또는 수동으로 별도 32bit 프로세스로 실행.
설치 무관 독립 실행: `python -m sidecar_hana [--fake]`.

구성:
  - ocx_port.OcxPort       : OCX 구현이 만족하는 구조적 인터페이스(값은 USD 소수)
  - fake_ocx.FakeOcx       : 인메모리 구현(테스트/데모)
  - hana_ocx_impl.RealOcx  : 실제 하나 OCX(32bit 전용, PyQt5/pythoncom 지연 import)
  - server.make_server     : localhost REST 서버(토큰 인증)
  - __main__               : 실행 진입점
"""
