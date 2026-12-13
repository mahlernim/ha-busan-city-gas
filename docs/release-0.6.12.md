## 한국어

**업데이트 후 Home Assistant를 재시작하고 부산도시가스 계정을 다시 인증하세요.** 기존 계약과 검침 이력, 제출 설정은 유지됩니다.

### 부산도시가스 비밀번호 기억하기

- 처음 연결하거나 재인증할 때 **비밀번호 기억하기**를 선택하면 다음 재인증에서 **저장된 비밀번호로 로그인**을 한 번 누르면 됩니다. 인증 문자가 오면 3분 안에 6자리를 직접 입력하세요.
- **기본값은 꺼짐입니다.** 이전 버전에서 저장한 비밀번호를 사용하려면 첫 재인증에서 비밀번호 입력란을 비워 두고 **비밀번호 기억하기**를 켜세요. 저장을 원하지 않으면 체크하지 않고 비밀번호를 직접 입력하세요. 인증과 기존 계약 확인을 마치면 저장된 비밀번호를 지웁니다.
- 저장한 비밀번호는 통합의 **구성 → 비밀번호 기억하기**에서 체크를 해제하고 저장해도 삭제됩니다. 이때 현재 로그인은 유지됩니다. 비밀번호가 바뀌면 재인증에서 **비밀번호 직접 입력**을 선택하세요.
- 비밀번호는 Home Assistant 설정에 저장됩니다. 설정 폴더와 백업의 접근 권한을 관리하세요. 이전에 만든 백업에는 삭제 전 비밀번호가 남아 있을 수 있습니다.

재시작이나 세션 만료만으로 로그인하거나 문자를 요청하지 않습니다. 비밀번호 기억하기는 마감일 자동 제출을 켜지 않으며 재인증 자체로 검침값을 제출하지 않습니다.

## English

**Restart Home Assistant and sign in again for Busan City Gas after updating.** Existing contracts, meter history and submission settings are preserved.

- Select **Remember password** during setup or reauthentication. Next time, choose **Sign in with saved password**. If you receive an SMS, enter the six digits yourself within three minutes.
- The option is off by default. To reuse a password stored by an earlier version, leave the optional password field blank and enable **Remember password**. To remove it, leave the option off and enter your password manually. The saved password is removed after authentication and contract verification succeed.
- You can also clear **Remember password** in the integration settings and save without ending the active session. Select **Enter a password manually** if your password changes.
- Home Assistant stores the password in its configuration. Restrict access to the configuration folder and backups. Older backups may still contain a removed password.

A restart or expired session never initiates sign-in or requests an SMS. Remembering a password does not enable automatic submission. Signing in does not submit a meter reading.
