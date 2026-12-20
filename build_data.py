#!/usr/bin/env python3
"""매일 시황 브리핑 4종 정적 데이터 빌더 (GitHub Pages 배포용).

`/workspace/downloads/`의 4종 시황 마크다운을 날짜별로 모아 같은 폴더의
`data.json`을 생성한다. (기존 미니앱 `mini-apps/daily-market-briefing/app.py`의
스캔·파싱 로직을 정적 웹 배포에 맞게 옮긴 것)

스캔 대상 파일
  1) 자체_시황브리핑_YYYY-MM-DD.md
  2) 멘탈이전부다_시황브리핑_YYYY-MM-DD.md
  3) 세상학개론_브리핑_YYYY-MM-DD.md
  4) 코인이슈_브리핑_YYYY-MM-DD.md

사용법
  python3 build_data.py                      # 기본 경로(/workspace/downloads) 스캔
  python3 build_data.py --downloads-dir DIR  # 다른 폴더 지정
  python3 build_data.py --out data.json

data.json 구조
  {
    "generated_at": "2026-12-20T08:00:00+09:00",
    "channels": [{key,label,desc}, ...],
    "dates":   [{date,count,keys}, ...],          # 최신 날짜부터 내림차순
    "current": {date,count,keys,metrics,docs},    # 최신 날짜 (원본 /api/load 와 동일 형태)
    "days":    { "YYYY-MM-DD": {date,count,keys,metrics,docs}, ... }
  }
"""

import argparse
import datetime
import json
import os
import re
import sys

CHANNELS = [
    {
        "key": "self",
        "label": "자체 검증",
        "prefix": "자체_시황브리핑_",
        "desc": "거시 · 미 증시 · IREN · BTC 수급",
    },
    {
        "key": "mental",
        "label": "멘탈이전부다",
        "prefix": "멘탈이전부다_시황브리핑_",
        "desc": "@mentalisall 시황 · If-Then",
    },
    {
        "key": "sesang",
        "label": "세상학개론",
        "prefix": "세상학개론_브리핑_",
        "desc": "@sesang101 AI · 네오클라우드 · IREN",
    },
    {
        "key": "coin",
        "label": "코인이슈",
        "prefix": "코인이슈_브리핑_",
        "desc": "@Coinissue 크립토 · 온체인",
    },
]

DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\.md$")
KST = datetime.timezone(datetime.timedelta(hours=9))

DEFAULT_DOWNLOADS_CANDIDATES = [
    "/workspace/downloads",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "downloads")),
]


def resolve_downloads_dir(explicit):
    if explicit:
        return explicit
    env = os.environ.get("DOWNLOADS_DIR") or os.environ.get("DATA_DIR")
    if env:
        return env
    for p in DEFAULT_DOWNLOADS_CANDIDATES:
        if os.path.isdir(p):
            return p
    return DEFAULT_DOWNLOADS_CANDIDATES[0]


# --------------------------------------------------------------------------
# 파일 스캔
# --------------------------------------------------------------------------
def scan_index(downloads_dir):
    """날짜별 4종 파일 경로 맵을 최신 날짜부터 내림차순으로 반환."""
    by_date = {}
    if not os.path.isdir(downloads_dir):
        return []
    for name in os.listdir(downloads_dir):
        if not name.endswith(".md"):
            continue
        m = DATE_RE.search(name)
        if not m:
            continue
        date_str = m.group(1)
        for ch in CHANNELS:
            if name == f"{ch['prefix']}{date_str}.md":
                by_date.setdefault(date_str, {})[ch["key"]] = os.path.join(
                    downloads_dir, name
                )
                break
    out = []
    for d in sorted(by_date.keys(), reverse=True):
        files = by_date[d]
        out.append(
            {
                "date": d,
                "count": len(files),
                "keys": [ch["key"] for ch in CHANNELS if ch["key"] in files],
                "files": files,
            }
        )
    return out


# --------------------------------------------------------------------------
# 마크다운 정리 (일반 웹에 맞게)
# --------------------------------------------------------------------------
PROMPT_LINK_RE = re.compile(r"\[([^\]]+)\]\((?:prompt|pickle):[^)]*\)")


def sanitize_markdown(md):
    """피클 앱 전용(prompt:/pickle:) 링크가 있으면 라벨 텍스트로 바꾼다.

    현재 시황 브리핑 4종에는 해당 링크가 없지만, 이후 브리핑에 생겨도
    일반 웹에서 깨진 링크로 보이지 않도록 방어한다.
    """
    if not md:
        return ""
    return PROMPT_LINK_RE.sub(r"\1", md)


# --------------------------------------------------------------------------
# 핵심 지표 추출
# --------------------------------------------------------------------------
def _clean_cell(s):
    s = s.strip()
    s = re.sub(r"<br\s*/?>", " ", s, flags=re.I)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)  # [라벨](링크) -> 라벨
    s = re.sub(r"\*\*(.*?)\*\*", r"\1", s)
    s = re.sub(r"\*(.*?)\*", r"\1", s)
    s = re.sub(r"`(.*?)`", r"\1", s)
    s = s.replace("\u2212", "-")  # minus sign -> hyphen
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def _split_table_row(line):
    t = line.strip()
    t = t.replace("\\|", "\u0001")
    cells = [c.replace("\u0001", "|").strip() for c in t.strip("|").split("|")]
    return cells


def _parse_fence_table(body):
    """```table 펜스 블록(YAML 유사: headers/rows JSON 배열)에서 행을 뽑는다."""
    rows = []
    for raw in body:
        s = raw.strip()
        if s.startswith("- ["):
            try:
                vals = json.loads(s[2:])
            except Exception:
                continue
            if isinstance(vals, list):
                rows.append([str(v) for v in vals])
    return rows


def extract_table_rows(md):
    """마크다운 본문의 일반 표 + ```table 펜스 표의 데이터 행(셀 목록)을 모두 모은다."""
    rows = []
    if not md:
        return rows
    lines = md.replace("\r\n", "\n").split("\n")
    i = 0
    n = len(lines)
    while i < n:
        t = lines[i].strip()
        if t.startswith("```"):
            lang = t[3:].strip().lower()
            body = []
            i += 1
            while i < n and not lines[i].strip().startswith("```"):
                body.append(lines[i])
                i += 1
            i += 1  # 닫는 펜스
            if lang == "table":
                rows.extend(_parse_fence_table(body))
            continue
        if (
            t.startswith("|")
            and i + 1 < n
            and re.match(r"^\|[\s:|-]+\|$", lines[i + 1].strip())
        ):
            i += 2  # 헤더 + 구분줄
            while i < n and lines[i].strip().startswith("|"):
                rows.append(_split_table_row(lines[i]))
                i += 1
            continue
        i += 1
    return rows


METRIC_SPECS = [
    # (표시 라벨, 라벨 매칭 정규식, 등락률 병기 여부)
    (
        "미 10년물",
        re.compile(r"^(?:미|미국)\s*(?:국채\s*)?10년물\s*(?:국채)?\s*(?:금리|국채금리)?$"),
        False,
    ),
    ("S&P 500", re.compile(r"^S&P\s*500$"), True),
    ("나스닥", re.compile(r"^나스닥(?:\s*(?:종합|100))?(?:\s*/\s*(?:종합|100))?$"), True),
    ("IREN", re.compile(r"^IREN(?:\s*\(아이렌\))?$"), True),
    ("BTC", re.compile(r"^BTC(?:\s*(?:현재가|현물가|가격|현물\s*가격|\(글로벌\)|글로벌))?$"), False),
    ("공포탐욕", re.compile(r"^공포\s*[·,]?\s*탐욕\s*(?:지수)?$"), False),
]

CHG_RE = re.compile(r"[+\-]?\d+(?:\.\d+)?\s*%")
MAX_METRIC_LEN = 52


def extract_metrics(self_md):
    """자체 시황 브리핑 표에서 상단 핵심 지표 스냅샷을 뽑는다.

    기존 app.py의 정규식은 굵게 표시된 라벨(`| **미 10년물 국채금리** |`)과
    맞지 않아 대부분의 날짜에서 지표가 비었다. 여기서는 표 행을 파싱해
    라벨을 정확히 매칭하고, 지수·종목은 값 옆에 등락률을 함께 붙인다.
    (예: "7,301.33 (+1.46%)")
    """
    rows = extract_table_rows(self_md)
    if not rows:
        return []

    cleaned = []
    for cells in rows:
        if len(cells) < 2:
            continue
        cleaned.append([_clean_cell(c) for c in cells])

    metrics = []
    for label, rx, want_change in METRIC_SPECS:
        value = None
        for cells in cleaned:
            if not rx.match(cells[0]):
                continue
            base = cells[1]
            if not base or base in ("-", "—"):
                continue
            if not re.search(r"\d", base):
                continue
            if want_change and "%" not in base and len(cells) >= 3:
                m = CHG_RE.search(cells[2])
                if m and m.group(0) not in base:
                    chg = m.group(0).replace(" ", "")
                    base = f"{base} ({chg})"
            if len(base) > MAX_METRIC_LEN:
                base = base[: MAX_METRIC_LEN - 1].rstrip() + "…"
            value = base
            break
        if value:
            metrics.append({"label": label, "value": value})
    return metrics


# --------------------------------------------------------------------------
# 날짜별 페이로드 조립
# --------------------------------------------------------------------------
def read_day_payload(entry, downloads_dir):
    docs = {}
    for ch in CHANNELS:
        key = ch["key"]
        path = entry["files"].get(key)
        if path and os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    docs[key] = sanitize_markdown(f.read())
            except Exception as exc:  # pragma: no cover
                print(f"[warn] 읽기 실패 {path}: {exc}", file=sys.stderr)
                docs[key] = ""
        else:
            docs[key] = ""
    metrics = extract_metrics(docs.get("self", ""))
    return {
        "date": entry["date"],
        "count": entry["count"],
        "keys": entry["keys"],
        "metrics": metrics,
        "docs": docs,
    }


def build_payload(downloads_dir):
    idx = scan_index(downloads_dir)
    dates = [{"date": e["date"], "count": e["count"], "keys": e["keys"]} for e in idx]
    days = {}
    for e in idx:
        days[e["date"]] = read_day_payload(e, downloads_dir)
    current = days[idx[0]["date"]] if idx else None
    generated_at = datetime.datetime.now(KST).isoformat(timespec="seconds")
    return {
        "generated_at": generated_at,
        "channels": [
            {"key": c["key"], "label": c["label"], "desc": c["desc"]} for c in CHANNELS
        ],
        "dates": dates,
        "current": current,
        "days": days,
    }


def main():
    ap = argparse.ArgumentParser(description="매일 시황 브리핑 data.json 빌더")
    ap.add_argument("--downloads-dir", default=None, help="브리핑 .md 파일 폴더")
    ap.add_argument(
        "--out",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json"),
        help="출력 data.json 경로",
    )
    ap.add_argument("--indent", type=int, default=None, help="JSON 들여쓰기(기본 압축)")
    args = ap.parse_args()

    downloads_dir = resolve_downloads_dir(args.downloads_dir)
    if not os.path.isdir(downloads_dir):
        print(f"[error] 브리핑 폴더가 없습니다: {downloads_dir}", file=sys.stderr)
        sys.exit(1)

    payload = build_payload(downloads_dir)

    out_path = args.out
    tmp_path = out_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        if args.indent is None:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(payload, f, ensure_ascii=False, indent=args.indent)
        f.write("\n")
    os.replace(tmp_path, out_path)

    size_kb = os.path.getsize(out_path) / 1024
    dates = payload["dates"]
    print(f"data.json 생성 완료: {out_path} ({size_kb:,.1f} KB)")
    print(
        f"날짜 {len(dates)}일 · 최신 {dates[0]['date'] if dates else '-'} · "
        f"생성시각 {payload['generated_at']}"
    )
    for d in dates[:7]:
        missing = [c["key"] for c in CHANNELS if c["key"] not in d["keys"]]
        m = payload["days"][d["date"]]["metrics"]
        print(
            f"  - {d['date']} {d['count']}종 "
            f"(누락: {','.join(missing) if missing else '없음'}) "
            f"지표: {', '.join(x['label'] for x in m) or '없음'}"
        )


if __name__ == "__main__":
    main()
