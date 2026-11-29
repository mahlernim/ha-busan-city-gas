## 한국어

부산도시가스 회원 계정의 6자리 문자 인증을 Home Assistant 설정 화면에서 완료할 수 있습니다.

- 처음 연결할 때 문자 인증이 필요한 계정에만 입력창이 열립니다. 인증이 면제되면 바로 계약을 조회합니다.
- 세션이 만료되면 정기 조회를 멈추고 Home Assistant에 재인증 알림을 표시합니다. **다시 인증**을 선택해 진행하면 기존 계약의 조회가 재개됩니다.
- 인증번호 재전송은 직접 선택할 때만 요청합니다. 재인증 직후 통합이 두 번 다시 로드되어 인증 알림이 다시 뜨던 문제도 수정했습니다.

HACS에서 업데이트한 뒤 Home Assistant를 재시작하세요. 부산도시가스 로그인 세션은 메모리에만 유지되므로 재시작 후에는 **다시 인증**을 진행하세요.

## English

Busan City Gas members can now complete six-digit SMS verification in the Home Assistant setup flow.

- Setup prompts for a code only when the provider requires one. Exempt accounts proceed directly to contract lookup.
- When the session expires, polling pauses and Home Assistant prompts you to **Reauthenticate**. Completing the prompt resumes polling for your existing contracts.
- During verification, a replacement code is requested only when you select resend. This release also fixes a duplicate reload that could bring back the reauthentication prompt immediately after verification.

Update through HACS, then restart Home Assistant. The Busan City Gas session is kept in memory, so reauthenticate after restarting.
