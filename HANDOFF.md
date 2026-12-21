# HANDOFF · Monomint.ClipBrief

1. **인계**: 여왕1 초안 → 소피1(저장소 주인)·햄찌 · 2026-12-21 (소피는 2027-01-08부터 빠짐)
2. **지금 상태**: main 최신 · 공개·Pages 켜짐 · 분류: 옛 주소 보존용(리다이렉트 스텁) · 도구 본체는 도구함 `Monomint.Services/apps/meeting-cost/`(화면 pill v2.1.5)로 옮김(2026-12-20, #13)
3. **끝낸 것**: 루트 `index.html`을 `noindex` 리다이렉트 스텁으로 교체(canonical은 새 주소, `?…`·`#…` 그대로 넘김, 저장 키 `monomint.clipbrief.v2`는 같은 오리진이라 이어짐)(#13), 공용 스킬 경량판 2종(`.claude/skills/`)(#14), `HANDOFF.md` 초안(#15), `CLAUDE.md` §6 현재화(#16), 12-22 스텁 메타데이터(description·OG/Twitter·favicon·focus-visible)·법적 문서 공유 이미지 속성·`tools/qa.py` 스텁/메타/접근성 검사 확장, 법적 문서 `privacy.html`·`terms.html`(v1.0) 본문은 그대로 둠
4. **하다 만 것**: 없음 (열린 PR 0건, 남은 `claude/*`·`fix/*`·`docs/*` 브랜치는 옛 작업 기록용)
5. **다음 할 일**: ① 도구 기능 수정은 이 저장소가 아니라 `Monomint.Services/apps/meeting-cost/`에서 함(여기는 고장 신고만) ② 법적 문서 본문의 "적용 대상 Monomint.ClipBrief"·"이 주소에서 제공" 문구를 이전 주소 안내로 다듬을지는 대표님/소유자 검토 뒤 결정(개인정보 문구변경 금지 원칙으로 이번에 건드리지 않음) ③ 새 도구 주소의 약관·방침(`Monomint.Services/privacy.html`·`terms.html`)과 이 저장소 법적 문서의 관계 정리는 Services에서 정리
6. **주의**: 스텁 `index.html`·`privacy.html`·`terms.html`은 지우거나 이름을 바꾸지 않습니다(검색 색인·공유 링크 보존). `sitemap.xml`은 법적 문서 2개만 답니다(스텁은 `noindex`라 뺌). `tools/qa.py`가 스텁의 리다이렉트 표식을 검사합니다.
7. **검증**: `python3 tools/qa.py` (CI `.github/workflows/ci.yml`이 PR·`main` 푸시마다 키 유출 검사 + 같은 명령을 돌림, 배포 뒤 `--live`)
8. **노션 인계서**: 「운영 규칙 (협업 브릿지)」 아래 「소피 인수인계 · 12-20」
