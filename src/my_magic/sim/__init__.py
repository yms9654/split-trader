"""가격 시나리오 시뮬레이션 검증 하니스.

프로덕션 파이프라인(engine/orchestrator/store) 전체를, 증권사만 가짜(SimBroker)로
갈아끼워 재생한다. 다양한 주가 경로에 대해 분할매매 로직을 자동 검증하고,
실계좌 지정가에서 터질 체결확인 갭을 사전에 노출한다(스펙 §1).

단방향 의존: sim은 engine/orchestrator/store/broker에만 의존하고
kiwoom/hana 어댑터에는 의존하지 않는다.
"""
