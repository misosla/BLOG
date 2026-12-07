# 네이버 블로그 비서

폰으로 사진 찍고 → 사진 폴더에 올리고 → Claude Code에 한두 줄 설명하면,
내 말투로 초안을 쓰고 → 내가 OK하면 → 네이버 블로그에 **임시저장**까지 해 줍니다.
발행은 항상 내가 직접 합니다.

## 처음 설치 (1회)

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python -m playwright install chromium
copy .env.example .env     # NAVER_BLOG_ID, PHOTO_DIR 입력
.\.venv\Scripts\python blog.py login   # 열린 창에서 네이버 로그인 ('로그인 상태 유지' 체크)
```

## 매일 쓰는 법

이 폴더에서 `claude` 실행 후 말로 요청하세요.

| 이렇게 말하면 | 이렇게 돼요 |
|---|---|
| "블로그 글 써줘. 어제 간 성수 카페, 내돈내산, 케이크 맛집" | 사진 확인 → 초안 작성 |
| "이 부분 수정해줘" | 초안 수정 |
| "블로그 임시저장해줘" | 네이버에 입력 → 임시저장 → 결과표 보고 |
| "블로그 오류 확인해줘" | 원인 확인·해결 |
| "더 내 스타일로 만들어줘" | 내가 고친 내용을 보고 말투 기준 업데이트 |

그다음 네이버 블로그 **저장 글**에서 확인하고 직접 발행하세요.

## 폴더 구조

- `blog.py` 명령 모음 (`photos` / `login` / `inspect` / `save --dry-run` / `save`)
- `naver.py` 네이버 에디터 자동 입력 · 확인 (화면이 바뀌면 상단 `SEL` 만 수정)
- `draft.py` 초안 형식 · 사진 폴더 관리
- `profile.md` 내 블로그 스타일 / `CLAUDE.md` 비서 작업 규칙 · 오류 기록
- `drafts/`, `logs/`, `browser_profile/` 는 내 PC에만 저장 (깃에 안 올라감)

## 주의

- 하루 1~2편, 내 계정으로, 발행은 직접 해 주세요.
- 원드라이브/구글드라이브 사진 폴더는 "이 장치에 항상 유지"/"오프라인 사용"으로 설정해 두세요.
