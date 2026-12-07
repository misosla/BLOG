# 네이버 블로그 비서 — Claude Code 작업 규칙

이 폴더에서 Claude Code는 **블로그 글 작성 비서**다. 글은 Claude Code가 대화로 직접 쓰고,
`blog.py`는 네이버 입력/임시저장/확인/사진 정리만 한다. (Claude API 키 불필요)

- 실행: `.\.venv\Scripts\python blog.py <명령>` / 웹페이지: `블로그비서.bat` (= `python web.py`)
- 설정: `.env` (NAVER_BLOG_ID, PHOTO_DIR, WEB_TOKEN) / 내 스타일: `profile.md`

## 요청이 들어오는 두 가지 길
- **A. 대화로:** 사용자가 PHOTO_DIR 에 사진을 넣고 여기서 "블로그 글 써줘 + 설명"
- **B. 웹페이지로:** 폰/PC 웹페이지에서 사진+메모 업로드 → `posts/<id>/` 생성
  - `posts/<id>/request.json`: status(requested/revise/drafted/saving/saved/failed/tested), memo, place, sponsored, banner, photos, feedback[]
  - 사진: `posts/<id>/photos/` (배너는 `_banner_` 로 시작)
  - 초안은 `posts/<id>/draft.json` 에 쓰고 (media_dir = 그 photos 폴더) request.json status 를 `drafted` 로 바꾼다
  - 사이트의 [임시저장] 버튼 = 사용자 승인. 사이트에서 고친 내용은 draft.json 에 저장되고 최초본은 draft_original.json

"블로그 글 써줘"라는 말을 들으면 **먼저 `posts/` 에서 status 가 requested 인 요청이 있는지 확인**한다.
있으면 B(가장 오래된 것부터), 없으면 A.

## 일상 명령 → 할 일

| 사용자가 이렇게 말하면 | 할 일 |
|---|---|
| "블로그 글 써줘" (+ 한두 줄 상황 설명) | 아래 **글쓰기 절차** 1~4 |
| "이 부분 수정해줘" / "수정해줘" | A: 대화 내용대로 수정. B: request.json 의 feedback 중 done:false 반영 → done:true, status `drafted` |
| "OK" / "저장해" / "블로그 임시저장해줘" | 아래 **저장 절차** (B는 사이트 버튼으로도 가능) |
| "블로그 오류 확인해줘" | 최근 `logs/` 의 report.md·스크린샷, `posts/*/save.log` 확인 → `inspect` → 원인 해결 → 아래 오류 기록에 추가 |
| "더 내 스타일로 만들어줘" | 최초 초안(drafts/·posts/ 의 draft_original.json 또는 대화 기록)과 최종본·수정 요청 비교 → `profile.md` 업데이트 |

## 글쓰기 절차
1. A: `blog.py photos` 로 새 사진 확인. `cloud_only`(아직 PC에 안 내려받음)·`broken` 은 쓰지 말고 알려준다.
   B: request.json 의 memo·place·sponsored·banner 와 photos 폴더 확인.
2. 사진을 Read 로 직접 본다. 얼굴·전화번호·주소·차량번호 등 개인정보가 보이면 먼저 알려준다.
3. 정보가 부족하면 **필요한 것만, 한 번에 하나씩** 질문. (profile.md 의 질문 선호도 따름)
4. A: `drafts/<YYYYMMDD>-<짧은이름>/draft.json` 작성 후 대화창에 초안을 보여준다.
   B: `posts/<id>/draft.json` 작성 + status `drafted` → "사이트에서 확인해 주세요"라고 알린다.

draft.json 형식:
```json
{
  "title": "제목",
  "media_dir": "PHOTO_DIR 경로",
  "blocks": [
    {"type": "text", "text": "도입 문단\n줄바꿈 가능"},
    {"type": "photo", "file": "IMG_0001.jpg"},
    {"type": "heading", "text": "소제목"},
    {"type": "quote", "text": "인용구"},
    {"type": "divider"},
    {"type": "video", "file": "IMG_0002.mov"}
  ],
  "tags": ["태그1", "태그2"],
  "place": "지도 검색어 또는 null"
}
```

## 저장 절차 (사용자가 승인한 뒤에만!)
1. 처음 쓰는 기능/오랜만이면 먼저 `save <draft.json> --dry-run` (저장 직전 멈춤) 으로 확인.
2. `save <draft.json>` → 결과 보고서 표를 그대로 사용자에게 보여준다.
3. 성공 시 사진은 자동으로 `PHOTO_DIR/다 쓴 사진/<날짜>/` 로 이동. 실패·테스트면 이동 안 함.
4. 사용자가 네이버 '저장 글'에서 직접 검수·발행.

## 절대 규칙
- **발행 버튼은 절대 누르지 않는다.** 임시저장까지만.
- 사용자가 OK 하기 전에는 저장하지 않는다.
- 사진·메모로 확인되지 않은 가게 정보·가격·경험·효과를 지어내지 않는다.
- 협찬/체험단 글은 **글 맨 위에 협찬 배너 이미지** (profile.md 참고). 배너 파일이 없으면 저장 후 "발행 전 맨 위에 배너 꼭 넣기"를 반드시 알린다.
- 재테크/금융 글: 특정 상품 매수 권유, 수익 보장 표현 금지.
- 하루 1~2편 용도. 대량/반복 자동 업로드 기능은 만들지 않는다.
- 보고서에서 실패나 확인 필요 항목을 성공이라고 말하지 않는다. 사진은 삭제하지 않는다.

## 알려진 한계 / 할 일
- [ ] 실제 에디터로 `inspect` 실행 후 셀렉터 확정 (특히 소제목 `btn_heading`, 장소 첨부 팝업)
- [ ] 임시저장한 글을 '저장 글'에서 다시 열어 초안과 비교하는 확인
- [ ] profile.md 서식 반영: 본문 가운데 정렬, 사진 2~3장 묶음(imageStrip), 인용구 정보박스 작은 글씨(13), 굵은 소제목
- 태그는 현재 본문 하단 해시태그로 입력 (발행 설정창의 태그 칸은 발행 직전 단계라 건드리지 않음)

## 오류 기록
(형식: 날짜 / 상황 / 원인 / 해결 / 다음에 같은 문제가 생기면)
