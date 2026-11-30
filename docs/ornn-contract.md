# ornn 공개 계약

이 문서는 게스트 도구 `ornn`의 공개 계약 원본입니다. `ornn --help`,
각 명령의 `--help`, `guest/dev-setup/skills/ornn/SKILL.md`는 이 문서를
따르는 사본입니다(BR4.1). 사본과 이 문서가 다르면 이 문서가 맞습니다.

대상 명령은 `build`, `clean`, `status`, `install`, `uninstall`,
`restore`입니다. 근거 요구사항은 FR1.3(tizen 전용 실행)과
FR3.1(종료 코드 계약)입니다.

## Account rule

ornn은 실효 사용자 이름이 `tizen`일 때만 작업합니다(BR1.1).

- 판별 기준은 실효 사용자입니다. `id -un`의 결과가 `tizen`이어야 합니다.
  로그인 이름(`logname`, `$SUDO_USER` 등)은 보지 않습니다.
- `root`도 거부합니다. `tizen`에서 `su`로 root가 된 경우도 같습니다
  (BR1.2).
- 판별 시점은 인자 해석 직후이며, 잠금이나 파일 작업보다 먼저입니다.
  거부되면 아무 작업도 하지 않습니다.
- `-h`/`--help`는 예외입니다. 계정과 관계없이 도움말을 출력하고 0으로
  끝납니다(BR1.3).
- 거부하면 종료 코드 3으로 끝나고 stderr 마지막 줄에 다음을 씁니다(BR1.4).

```text
ornn: account: must run as tizen (current: <user>). Use: su - tizen
```

`<user>`는 `id -un`의 결과입니다.

## Exit codes

ornn은 아래 표의 번호만 종료 코드로 씁니다(BR2.1). `commands` 열은 그
코드를 돌려줄 수 있는 명령이며, `all`은 모든 명령을 뜻합니다. 코드 3은
`-h`/`--help`에서는 나오지 않습니다.

| code | name | meaning | commands |
|---|---|---|---|
| 0 | ok | 성공 | all |
| 1 | internal | 예상하지 못한 내부 오류 | all |
| 2 | usage | 사용법 오류(잘못된 인자, spec 개수 등) | all |
| 3 | account | 실효 사용자가 tizen이 아님 | all |
| 4 | dependency | 의존성 해석·다운로드·설치 실패 | build, install, restore |
| 5 | build | rpmbuild 실패(%check 전) | build |
| 6 | check | %check 실패 | build |
| 7 | install | 결과 설치 실패 또는 미완료 설치가 남음 | build, install, uninstall, restore, status |
| 8 | lock-timeout | 잠금 대기 시간 초과 | build, clean, status, install, uninstall, restore |
| 9 | not-local | local이 아닌 패키지가 있음 | status |
| 10 | partial | 로컬 전용 패키지를 건너뛰고 나머지를 복원 | restore |
| 11 | no-record | 이 프로젝트의 기록이 없음 | status, restore |
| 12 | workspace-conflict | 두 작업 공간 이름이 모두 다른 체크아웃의 것 | build |

코드 0, 1, 2의 의미는 기존 ornn과 같습니다. 하위 도구(`zypper`, `rpm`,
`rpmbuild`)의 원래 종료 코드는 ornn의 종료 코드로 그대로 내보내지 않고,
해당 단계의 ornn 코드로 바꿉니다. 원래 코드는 실패 메시지의
`(<tool> exit <n>)` 부분에 남깁니다(BR2.4).

## Decision order

종료 코드는 실행 순서상 처음 실패한 단계로 정합니다. 여러 단계가 동시에
실패하지는 않습니다.

### 공통 (W1)

1. 인자를 해석합니다. 잘못된 인자면 2로 끝납니다. 사용법 오류(2)는
   계정 검사(3)보다 먼저 결정됩니다. 따라서 root가 잘못된 인자로
   실행하면 3이 아니라 2입니다.
2. `-h`/`--help`면 계정 검사 없이 도움말을 출력하고 0으로 끝납니다.
3. 실효 사용자를 확인합니다. `tizen`이 아니면 3으로 끝납니다.
4. 명령별 작업을 합니다. 잠금 대기가 시간 제한을 넘으면 8로 끝납니다.
5. 실패하면 처음 실패한 단계의 코드로 끝나고, stderr 마지막 줄에 실패
   메시지를 씁니다.

### build (W2)

```text
작업 공간 선택 ── 두 이름 모두 다른 체크아웃 → 12
   │
의존성 준비 ── 실패 → 4
   │
rpmbuild (%prep/%build/%install) ── 실패 → 5
   │
%check ── 실패 → 6
   │
결과 설치 ── 실패 또는 이전 미완료 설치와 충돌 → 7
   │
성공 → 0  (--no-install이면 설치 단계 없이 0)
```

의존성 준비 단계는 빠진 BuildRequires마다 다른 프로젝트의 마지막 로컬
성공 빌드를 먼저 쓰고, 맞는 로컬 빌드가 없을 때만 설정한 저장소를
씁니다. 같은 요구를 여러 로컬 빌드가 제공하면 4로 끝납니다.
`ornn build --help`와 ornn skill은 이 순서를 다음 문장으로 적습니다(BR4.1).

```text
Each missing BuildRequires comes first from the last successful local build of another project, then from the configured repositories.
```

### status (W3)

1. 미완료 설치가 있으면 7입니다.
2. 이 프로젝트의 기록이 없으면 11입니다.
3. 하나라도 `different`/`missing`/`unknown`이면 9입니다.
4. 모든 패키지가 `local`이면 0입니다(BR2.2).

### restore (W4)

- 기록이 없으면 11입니다.
- 다운로드에 실패하면 4, 설치에 실패하면 7입니다.
- 로컬 전용 패키지를 건너뛰고 나머지를 모두 복원하면 10입니다(BR2.5).
- 모두 복원하면 0입니다.

### 여러 패키지의 결과가 섞일 때

`install`이나 `restore`가 여러 패키지를 다루다 패키지마다 결과가 다르면
다음 우선순위로 하나의 코드를 고릅니다.

1. 실패(4, 7)가 부분 성공(10)과 성공(0)보다 우선합니다. 어떤 패키지가
   건너뛰어지고 다른 패키지가 실패했다면 10이 아니라 실패 코드입니다.
2. 실패가 여러 개면 실행 순서상 처음 실패한 단계의 코드를 씁니다.
   다운로드(4)가 설치(7)보다 먼저 실행되므로, 같은 실행에서 다운로드
   실패가 있으면 4입니다.
3. 실패가 없고 건너뛴 패키지가 있으면 10, 없으면 0입니다.

## Failure message

0이 아닌 코드로 끝날 때 stderr 마지막 줄은 다음 형식입니다(BR3.1).

```text
ornn: <stage>: <cause>[ (<tool> exit <n>)]
```

- `<stage>`: 아래 표의 값 중 하나입니다.
- `<cause>`: 사람이 읽는 실패 원인 한 줄입니다.
- `(<tool> exit <n>)`: 하위 도구가 실패했을 때만 붙입니다.
  예: `ornn: dependency: cannot install BuildRequires (zypper exit 104)`

stage와 종료 코드의 대응은 다음과 같습니다.

| stage | codes | when |
|---|---|---|
| usage | 2 | 인자 오류 |
| account | 3 | 실효 사용자가 tizen이 아님 |
| dependency | 4 | 의존성 해석·다운로드·설치 실패 |
| build | 5 | rpmbuild 실패(%check 전) |
| check | 6 | %check 실패 |
| install | 7 | 결과 설치 실패, 미완료 설치 |
| lock | 8 | 잠금 대기 시간 초과 |
| status | 9, 11 | local이 아닌 패키지, 기록 없음 |
| restore | 10, 11 | 부분 복원, 기록 없음 |
| workspace | 12 | 두 작업 공간 이름이 모두 다른 체크아웃의 것 |
| internal | 1 | 예상하지 못한 내부 오류 |

## Locks

ornn은 잠금을 바로 잡지 못하면 stderr에 한 번
`ornn: waiting for <target> (<path>)`를 쓰고 기다립니다. `<target>`은
`checkout`, `build-root`, `project`, `state`, `target-dir` 중 하나입니다.

- `--wait SECONDS`는 모든 명령의 공통 옵션이며 명령 앞이나 뒤에 씁니다.
  값은 0 이상의 정수이며, 아니면 2입니다. 0이면 기다리지 않고 바로 8,
  양수면 그 시간까지 기다린 뒤 8입니다. 옵션이 없으면 계속 기다립니다.
- `clean`도 다른 명령처럼 기다립니다. 예전의 비차단 동작은
  `ornn clean --wait 0`으로 얻으며, 종료 코드는 1이 아니라 8입니다.
- 잠금 순서는 항상 checkout → build-root → project → state → target-dir
  입니다. 작업 공간 선택과 표식 기록은 build-root 배타 잠금 아래에서
  합니다. `uninstall`은 프로젝트마다 state 잠금을 하나씩 잡고 놓습니다.

## Workspace

작업 공간은 `<build_root>/<basename>`을 먼저 씁니다. 그 이름을 다른
체크아웃이 쓰고 있을 때만 `<build_root>/<basename>-<hash8>`을 씁니다.
`<hash8>`은 체크아웃 실경로(`pwd -P`) sha256의 앞 8자입니다. 두 이름이
모두 다른 체크아웃의 것이면 build는 12로 끝납니다. `clean`은 두 이름 중
표식이 이 체크아웃인 작업 공간만 지웁니다.

## Change rules

- 한 번 정한 종료 코드의 의미는 바꾸지 않습니다. 새 상황에는 새 번호를
  추가합니다(BR4.2).
- 계약을 바꿀 때는 이 문서, `ornn --help`, 각 명령의 `--help`, ornn
  skill을 같은 변경에서 함께 고칩니다(BR4.1).
- `tests/ornn-contract.py`는 이 문서의 표 형식을 검사합니다. 표를 고치면
  이 테스트를 실행합니다.

## Limits

- 비대화식 SDB 세션에서는 `su - tizen`을 바로 쓰지 못할 수 있습니다(암호
  입력 등). 호스트에서 ornn을 부르는 경로는
  `guest/dev-setup/skills/tizen-ornn-development/scripts/ornn_target.py`가
  tizen 계정으로 실행하도록 처리합니다(U2).
- `--wait`의 검증과 동작은 위 Locks 절을 따릅니다. 시간 초과 코드는 8입니다.
