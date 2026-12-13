## 한국어

**업데이트 후 Home Assistant를 재시작하고, 부산도시가스는 통합 설정에서 다시 인증해 주세요.** 계약·검침 이력과 기존 제출 동의 설정은 유지됩니다. 업데이트만으로 자동 제출이나 펄스 보정이 켜지지 않습니다.

### 부산도시가스 제출

- 제출 알림을 켜면 미제출 상태에서 마감일까지 매일 알려드립니다. 마감일에도 미리 알림을 받으려면 알림 시각을 자동 제출 시각보다 이르게 설정하세요.
- 자동 제출을 켠 경우 마감일에 접수 상태와 로그인 세션을 확인합니다. 인증이 만료됐다면 이번 기간의 자동 제출을 멈춥니다. 다시 인증한 뒤 직접 승인해 주세요. 자동으로 인증 문자를 요청하지 않습니다.
- 제출 전 통신 오류가 확실할 때만 마감일 안에 최대 두 번 더 확인합니다. 전송 후 응답이 끊기거나 결과가 불명확하면 다시 전송하지 않습니다.
- 정상 JSON 응답에 실패 메시지와 오류 신호가 없으면 **공급사 응답 기준 완료**로 기록합니다. 부산도시가스는 당월 접수값을 재조회할 수 없습니다. 이후 같은 계량기의 고지 지침과 제출 기록이 다르면 고지서 이력에서 두 값을 볼 수 있습니다.

### 센서와 알림

- 설정의 **센서·보정**에서 누적 센서를 선택한 뒤 펄스당 부피를 설정할 수 있습니다. 0.01 m³ 단위의 펄스 계량기라면 **10 L**를 선택하세요. 단위를 모르면 **사용 안 함**을 유지하세요.
- 센서 추정값을 ±0.1로 조정한 경우에는 실물을 확인하고 **맞음**을 누르거나 실측값을 직접 입력한 뒤 제출하세요.
- 여러 휴대폰에서 동시에 승인했을 때 완료 알림이나 기록이 중복되는 문제를 수정했습니다. 자정 전후의 사용량 집계와 청구 종료일 예측을 개선하고 불필요한 계산과 저장을 줄였습니다.

## English

**Restart Home Assistant after updating. Busan City Gas users must reauthenticate in the integration settings.** Existing contracts, history and submission consent are preserved. Automatic submission and pulse correction remain opt-in.

- Busan reminders now include the final day. For advance notice, schedule the reminder before the automatic submission time.
- Automatic submission checks the session on the deadline. If authentication has expired, sign in and approve manually for that period. The integration never requests an SMS automatically.
- Only a confirmed pre-send connection failure allows up to two more checks that day. An ambiguous write is never retried. A normal JSON response without failure signals records completion based on the provider response. Busan does not expose same-month readback. Later billing discrepancies appear in the history.
- Select a pulse volume of 1, 10, 100 or 1,000 L only if it matches your meter. Leave correction off when unsure. Confirm temporary adjustments against the physical meter before submitting.
- Concurrent approvals now produce one completion record and notice. Midnight usage accounting, end-of-period forecasts, and idle performance have also been improved.
