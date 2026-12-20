# 매일 시황 브리핑 (GitHub Pages)

매일 새벽 생성되는 시황 브리핑 4개 채널을 한 화면에서 읽는 정적 웹 대시보드입니다.

- **라이브**: https://apthink-cyber.github.io/market-briefing/
- **데이터**: `data.json` (정적 파일 — 서버 없이 GitHub Pages에서 그대로 서빙)

## 구성

| 파일 | 역할 |
|---|---|
| `index.html` | 대시보드 UI (상단 핵심 지표 스트립 · 4채널 탭 · 날짜 아카이브 · 읽음/중요/한 줄 메모) |
| `data.json` | 날짜별 4종 브리핑 본문 + 핵심 지표 스냅샷 (빌드 산출물) |
| `build_data.py` | `/workspace/downloads/`의 시황 마크다운을 모아 `data.json` 생성 |

## 채널과 소스 파일

| key | 라벨 | 원본 파일 (`downloads/`) |
|---|---|---|
| `self` | 자체 검증 | `자체_시황브리핑_YYYY-MM-DD.md` |
| `mental` | 멘탈이전부다 | `멘탈이전부다_시황브리핑_YYYY-MM-DD.md` |
| `sesang` | 세상학개론 | `세상학개론_브리핑_YYYY-MM-DD.md` |
| `coin` | 코인이슈 | `코인이슈_브리핑_YYYY-MM-DD.md` |

## 동작

- 페이지를 열면 `fetch("data.json?t=" + Date.now())`로 최신 데이터를 읽고, 가장 최근 날짜의 브리핑을 보여줍니다.
- 날짜 드롭다운/< > 버튼으로 아카이브를 오가며 볼 수 있습니다.
- **읽음 표시 · ★ 중요(북마크) · 날짜별 한 줄 메모**는 브라우저 `localStorage`의 `market_briefing_state_v1` 키에 저장됩니다(기기·브라우저별 유지, 서버 저장 없음).
- 브리핑 본문의 모든 외부 링크(마크다운 링크·맨 URL 모두)는 새 탭(`target="_blank" rel="noopener noreferrer"`)으로 열립니다.
- 피클 앱 전용 링크(`prompt:`/`pickle:`)는 빌드 단계에서 라벨 텍스트로 정리해 일반 웹에서 깨진 링크가 생기지 않게 합니다.
- 초기(2026-11-25~28) 자체 브리핑의 ```` ```table ```` / ```` ```callout ```` 블록도 표·콜아웃으로 렌더링합니다.

## 데이터 갱신 방법

새 브리핑이 `/workspace/downloads/`에 생기면:

```bash
cd /workspace/market-briefing-repo
python3 build_data.py
git add data.json && git commit -m "data: update briefings (YYYY-MM-DD)" && git push
```

`build_data.py`는 기본적으로 `/workspace/downloads`를 스캔하며 `--downloads-dir`, `--out`, `--indent` 옵션을 지원합니다.
