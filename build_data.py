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


# --------------------------------------------------------------------------
# 투자 · 시황 체크리스트 + If-Then (기존 mini-apps/market-checklist 통합)
#   - 시장 체크리스트는 가장 최근 '자체_시황브리핑'을 기준으로 생성한다.
#   - btc-cycle-dashboard/data.json 이 있으면 온체인·가격 보완 지표를 덮붙인다.
#   - 체크박스·발동 표시·메모 상태는 브라우저 localStorage에 저장된다.
# --------------------------------------------------------------------------
GROUP_META = [
    {"key": "macro", "name": "거시 · 유동성", "hint": "금리 · 물가 · 달러"},
    {"key": "btc", "name": "BTC 온체인 · 수급", "hint": "원가선 · ETF · 심리"},
    {"key": "iren", "name": "IREN · AI 섹터", "hint": "인허가 · 자금조달"},
]

FALLBACK_SCENARIOS = [
    {"cond": "BTC가 LTH 실현가격 일봉 이탈",
     "read": "장기보유자 원가선 붕괴로 2차 투매·연쇄 롱 청산 가능성",
     "act": "$42,000~$45,000 하방 테스트 경계, 성급한 레버리지 진입 보류"},
    {"cond": "BTC LTH 실현가격 방어 + 현물 ETF 순유입 지속",
     "read": "증시 AI 투매에도 크립토 수급 독립성 확인",
     "act": "$48,000~$50,000 박스 회복 여부 관찰"},
    {"cond": "미 10년물 5.00% 재돌파 + VIX 26 이상 고착",
     "read": "1월 추가 인상과 네오클라우드 신용 경색 동반 악화",
     "act": "위험자산 전반 비중 확대 보류, 현금·방어 유지"},
    {"cond": "12/17 PUCT 공개회의에서 Sweetwater 2 불확실성 해소/지연",
     "read": "IREN 600MW 인허가 가시화 vs 재분류·지연 확정",
     "act": "결과 확인 후 12/18 09:00 3회차(30%) 실행/중단 결정"},
]


BRIEF_NAME_RE = re.compile(r"자체_시황브리핑_(\d{4}-\d{2}-\d{2})\.md$")


def cl_strip_md(text):
    if text is None:
        return ""
    s = str(text)
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = s.replace("**", "").replace("`", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def cl_cells(line):
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [c.strip() for c in body.split("|")]


def cl_is_sep(line):
    return bool(re.fullmatch(r"\|[\s\-:|]+\|?", line.strip()))


def cl_section_tables(text):
    """섹션 본문에서 마크다운 표를 [[{label,value,note,source}]] 로 뽑는다."""
    tables, cur = [], []
    for line in text.splitlines():
        if line.strip().startswith("|"):
            cur.append(line)
        elif cur:
            tables.append(cur)
            cur = []
    if cur:
        tables.append(cur)
    out = []
    for tbl in tables:
        rows = [cl_cells(l) for l in tbl if not cl_is_sep(l)]
        if len(rows) >= 1:
            out.append(rows)
    return out


def cl_looks_like_data(row):
    """헤더 줄 판별: 값 칸에 숫자/%/$ 가 있으면 데이터 행으로 본다."""
    if len(row) < 2:
        return False
    return bool(re.search(r"[\d%$]", row[1]))


def cl_table_records(rows):
    """첫 줄을 헤더로 보고 나머지를 {label,value,note,source} 로."""
    recs = []
    body = rows[1:] if len(rows) > 1 and not cl_looks_like_data(rows[0]) else rows
    for r in body:
        recs.append({
            "label": cl_strip_md(r[0]),
            "value": cl_strip_md(r[1]) if len(r) > 1 else "",
            "note": cl_strip_md(r[2]) if len(r) > 2 else "",
            "source": cl_strip_md(r[3]) if len(r) > 3 else "",
        })
    return recs


def cl_parse_sections(md):
    out, cur = [], None
    for line in md.splitlines():
        if line.startswith("## "):
            cur = {"title": cl_strip_md(line[3:]), "lines": []}
            out.append(cur)
        elif line.startswith("# ") and cur is None:
            continue
        elif cur is not None:
            cur["lines"].append(line)
    for i, sec in enumerate(out):
        sec["key"] = "s%d" % (i + 1)
        sec["md"] = "\n".join(sec["lines"]).strip()
    return out


def cl_num(text):
    if text is None:
        return None
    m = re.search(r"-?\d[\d,]*\.?\d*", str(text).replace(",", ""))
    if not m:
        return None
    try:
        return float(m.group(0))
    except ValueError:
        return None


def cl_first(text, patterns):
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return cl_strip_md(m.group(1))
    return None


def cl_compact(value):
    """헤더용 축약: 괄호 부연은 떼고 앞부분만."""
    if not value:
        return None
    v = value.split("(")[0].strip()
    return v or None


def resolve_btc_data_path(explicit, downloads_dir):
    if explicit:
        return explicit if os.path.isfile(explicit) else None
    cands = []
    env = os.environ.get("BTC_DASHBOARD_DATA")
    if env:
        cands.append(env)
    here = os.path.dirname(os.path.abspath(__file__))
    cands += [
        "/workspace/btc-cycle-dashboard/data.json",
        os.path.abspath(os.path.join(here, "..", "btc-cycle-dashboard", "data.json")),
        os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(downloads_dir)), "btc-cycle-dashboard", "data.json")),
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def cl_dashboard_summary(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return None

    meta = data.get("meta") or {}
    keep = ("mvrv", "mvrv_z", "nupl", "realized", "addr_loss", "etf", "fng",
            "kimchi", "us10y", "dxy", "gold", "ma200_240", "hashribbons",
            "tv_bitstamp", "macro")
    rows = []
    for ind in data.get("indicators") or []:
        if ind.get("key") not in keep:
            continue
        badge = ind.get("badge") or {}
        unit = badge.get("unit") or ""
        val = badge.get("value")
        if isinstance(val, (int, float)):
            disp = "%s%s" % ("{:g}".format(val), unit)
        else:
            disp = "%s%s" % (val if val is not None else "-", unit)
        rows.append({
            "key": ind.get("key"),
            "title": ind.get("title"),
            "label": badge.get("label"),
            "value": disp,
            "hint": cl_strip_md(badge.get("hint") or ""),
            "as_of": ind.get("as_of"),
        })
    if not rows:
        return None
    return {
        "generated": meta.get("generated_at_kst") or meta.get("generated_at"),
        "price": meta.get("price"),
        "price_asof": meta.get("price_asof"),
        "rows": rows,
    }


def cl_brief_from_docs(date, md):
    sections = cl_parse_sections(md)
    first_line = next((l for l in md.splitlines() if l.startswith("# ")), "")
    title = cl_strip_md(first_line[2:]) if first_line else "시황 브리핑"
    asof = cl_first(md, [r"작성 기준 시각\*\*:\s*([^\n]+)", r"기준 시점\*\*:\s*([^\n]+)"])
    return {
        "date": date,
        "file": "자체_시황브리핑_%s.md" % date,
        "title": title,
        "asof": cl_strip_md(asof) if asof else None,
        "sections": sections,
        "md": md,
    }


def cl_macro_records(brief):
    if not brief:
        return []
    for sec in brief["sections"]:
        if "거시" in sec["title"] or "유동성" in sec["title"]:
            tbls = cl_section_tables(sec["md"])
            if tbls:
                return cl_table_records(tbls[0])
    for sec in brief["sections"]:
        for rows in cl_section_tables(sec["md"]):
            recs = cl_table_records(rows)
            if recs and any("10년물" in r["label"] or "DXY" in r["label"] for r in recs):
                return recs
    return []


def cl_scenario_records(brief):
    if not brief:
        return []
    for sec in brief["sections"]:
        for rows in cl_section_tables(sec["md"]):
            if not rows:
                continue
            head = " ".join(cl_strip_md(c) for c in rows[0])
            if "조건" not in head:
                continue
            if not ("대응" in head or "Then" in head or "해석" in head):
                continue
            body = rows[1:]
            out = []
            for r in body:
                if len(r) < 3:
                    continue
                out.append({
                    "cond": cl_strip_md(r[0]),
                    "read": cl_strip_md(r[1]),
                    "act": cl_strip_md(r[2]),
                })
            if out:
                return out
    return []


def cl_all_records(brief):
    """모든 섹션의 표를 {label,value,note,source} 레코드 목록으로."""
    out = []
    if not brief:
        return out
    for sec in brief.get("sections") or []:
        for tbl in cl_section_tables(sec["md"]):
            out.extend(cl_table_records(tbl))
    return out


def cl_extract_facts(brief, dash):
    md = brief["md"] if brief else ""
    macro = cl_macro_records(brief)
    rows = dash["rows"] if dash else []


    def macro_row(*words, **kw):
        exclude = kw.get("exclude") or ()
        for r in macro:
            label = r["label"]
            if all(w in label for w in words) and not any(e in label for e in exclude):
                return r
        return None

    def dash_row(key):
        for r in rows:
            if r["key"] == key:
                return r
        return None

    def pv(patterns):
        return cl_first(md, patterns)

    f = {}

    f["btc"] = pv([r"BTC\s*\*\*\$\s*([\d,]{4,})",
                   r"BTC\s*현물가[^\n]{0,24}\$\s*([\d,]{4,})",
                   r"BTC[^\n]{0,12}\$\s*([\d,]{4,})"])
    f["btc_chg"] = pv([r"BTC\s*\*\*\$\s*[\d,]{4,}\s*\(\s*([-\+]?[\d\.]+)%"])
    f["lth"] = pv([r"LTH\s*\([^)]*\)\s*실현가격\s*\**\s*\$?\s*([\d,]{4,})",
                   r"장기보유자[^\n]{0,16}실현가격\s*\**\s*\$?\s*([\d,]{4,})"])
    f["sth"] = pv([r"STH\s*\([^)]*\)\s*원가\s*\**\s*\$?\s*([\d,]{4,})"])
    f["realized"] = pv([r"\*\*실현가격\s*\$?\s*([\d,]{4,})",
                        r"실현가격\s*\**\s*\$([\d,]{4,})"])
    f["mvrv"] = pv([r"MVRV\s*\*\*\s*(-?[\d\.]+)",
                    r"MVRV\s*(-?0\.\d+)",
                    r"MVRV[^\n]{0,8}(-?\d\.\d{2,3})"])
    f["mvrv_z"] = pv([r"Z-?Score\s*\*\*\s*(-?[\d\.]+)"])
    f["nupl"] = pv([r"NUPL\s*\*\*\s*(-?[\d\.]+)",
                    r"NUPL[^\n]{0,8}(-?\d\.\d{2,3})"])
    f["fng"] = pv([r"공포[·\s]*탐욕[^\d\n]{0,12}(\d{1,3})"])
    f["loss_utxo"] = pv([r"손실\s*UTXO\s*\*\*\s*([\d\.]+)%"])
    f["etf"] = pv([r"12/\d{1,2}\s*\*\*\+\$?([\d,\.]+M)",
                   r"현물\s*ETF[^\n]{0,24}\*\*\+?\$?([\d,\.]+M)",
                   r"ETF[^\n]{0,20}\$\s*([\d,\.]+M)"])
    f["etf5"] = pv([r"5거래일\s*\+\$?([\d,\.]+M)"])
    if f["etf5"]:
        f["etf5"] = "+$" + f["etf5"]
    f["kimp"] = pv([r"김치\s*프리미엄\s*\*\*\s*([-\+]?[\d\.]+)%",
                    r"김치프리미엄[^\n]{0,16}([-\+]?[\d\.]+)%"])
    if f["kimp"] and re.fullmatch(r"[-+]?\d+(\.\d+)?", f["kimp"]):
        f["kimp"] += "%"
    f["oi"] = pv([r"미결제약정\s*\*\*\$?([\d\.,]+B)",
                  r"미결제약정[^\n]{0,16}\$?([\d\.,]+B)"])
    f["funding"] = pv([r"펀딩비\s*([-\+]?[\d\.]+)%"])
    f["liq"] = pv([r"청산\s*\*\*\$?([\d\.,]+M)"])
    f["iren"] = pv([r"IREN\s*\$\s*([\d\.,]+)",
                    r"IREN\*\*[^\n]{0,20}\$\s*([\d\.,]+)",
                    r"IREN[^\n]{0,12}?(\d{1,3}\.\d{1,2})"])
    f["iren_chg"] = pv([r"IREN[^\n]{0,60}?\(\s*([-\+]?[\d\.]+)"])
    f["nvda"] = pv([r"NVDA\s*\$([\d\.,]+)"])
    f["vix"] = pv([r"VIX\s*([\d\.]+)"])
    f["sweetwater"] = "600MW" if "Sweetwater" in md or "스위트워터" in md else None
    f["puct"] = pv([r"(\d{1,2}/\d{1,2})\s*[\d:]*\s*(?:CT|KST)?\s*PUCT"])

    # 표 행 기반 보정: 현 브리핑 표기(`**IREN (아이렌)** | **$14.18** | **+7.51%**`)를
    # 원래 정규식이 놓치거나 “IREN 3.2GW”의 3.2를 집어 잘못된 값을 만들지 않게 한다.
    recs = cl_all_records(brief)

    def rec_match(rx, exclude=()):
        for r in recs:
            lab = r["label"]
            if rx.search(lab) and not any(e in lab for e in exclude):
                return r
        return None

    r_iren = rec_match(re.compile(r"^IREN(?:\s*\(아이렌\))?$"))
    if r_iren:
        pm = re.search(r"\$?\s*([\d,]+\.\d+)", r_iren["value"])
        if pm:
            f["iren"] = pm.group(1)
        cm = re.search(r"([+\-\u2212]?\d+(?:\.\d+)?)\s*%", r_iren["note"])
        if cm:
            f["iren_chg"] = cm.group(1).replace("\u2212", "-")

    r_vix = rec_match(re.compile(r"^VIX$"))
    if r_vix and cl_num(r_vix["value"]) is not None:
        f["vix"] = cl_strip_md(r_vix["value"]).split("(")[0].strip()

    r_btc = rec_match(re.compile(r"^BTC\s*(?:현물가|현재가|가격|현물\s*가격|\(글로벌\)|글로벌)?$"))
    if r_btc:
        pm = re.search(r"([\d,]{4,})", r_btc["value"])
        if pm:
            f["btc"] = pm.group(1)
        cm = re.search(r"([+\-\u2212]?\d+(?:\.\d+)?(?:\s*~\s*[+\-]?\d+(?:\.\d+)?)?)\s*%", r_btc["note"])
        if cm:
            f["btc_chg"] = re.sub(r"\s*~\s*", "~", cm.group(1)).replace("\u2212", "-")

    r_etf = rec_match(re.compile(r"(?:BTC\s*)?현물\s*ETF|BTC\s*ETF"), exclude=("시나리오",))
    if r_etf:
        f["etf"] = cl_strip_md(r_etf["value"])[:80]

    r_lth = rec_match(re.compile(r"LTH.*실현|장기보유자.*실현"))
    if r_lth:
        pm = re.search(r"(\d[\d,]{3,})", r_lth["value"])
        if pm:
            f["lth"] = pm.group(1)

    r10 = macro_row("10년물", exclude=("2년물",))
    f["us10y"] = cl_compact(r10["value"]) if r10 else (dash_row("us10y") or {}).get("value")
    f["us10y_note"] = r10["note"] if r10 else (dash_row("us10y") or {}).get("hint")

    rdxy = macro_row("DXY") or macro_row("달러")
    f["dxy"] = cl_compact(rdxy["value"]) if rdxy else (dash_row("dxy") or {}).get("value")

    rcpi = macro_row("CPI")
    f["cpi"] = rcpi["value"] if rcpi else None

    rfomc = macro_row("FOMC")
    f["fomc"] = rfomc["value"] if rfomc else None

    rhike = macro_row("인상", "확률") or macro_row("인상확률")
    f["jan_hike"] = cl_compact(rhike["value"]) if rhike else None
    if f["jan_hike"] is None:
        f["jan_hike"] = pv([r"1월\s*[^\n]{0,10}?(\d{1,3})%"])

    rnext = macro_row("다음", "지표") or macro_row("주요 일정")
    f["next_event"] = rnext["value"][:140] if rnext else None
    if f["next_event"] is None:
        f["next_event"] = pv([r"다음 주요 지표\*\*\s*\|?\s*([^|\n]+)",
                              r"다음\s*(?:핵심\s*)?일정\*\*\s*:\s*([^\n]+)"])
        if f["next_event"]:
            f["next_event"] = re.split(r"\s+—\s+|\s+-\s+", f["next_event"])[0][:140]

    rgold = macro_row("금")
    f["gold"] = cl_compact(rgold["value"]) if rgold else None
    roil = macro_row("유가")
    f["oil"] = cl_compact(roil["value"]) if roil else None

    # 대시보드 보완 (브리핑에 없을 때만)
    def fill(key, dash_key):
        if not f.get(key):
            r = dash_row(dash_key)
            if r:
                f[key] = r["value"]
                return r
        return None

    fill("mvrv", "mvrv")
    fill("nupl", "nupl")
    fill("fng", "fng")
    fill("kimp", "kimchi")
    fill("loss_utxo", "addr_loss")
    if not f["etf"]:
        r = dash_row("etf")
        if r:
            f["etf"] = r["value"]
    for key in ("btc", "lth", "sth", "realized", "iren", "mvrv", "mvrv_z",
                "nupl", "fng", "kimp", "jan_hike", "us10y", "dxy",
                "loss_utxo", "iren_chg", "dxy", "vix"):
        f[key + "_n"] = cl_num(f.get(key))
    return f


def cl_build_checklist(f, brief_date):
    def n(key):
        return f.get(key + "_n")

    items = []

    def add(iid, group, title, criteria, why, tone=None):
        items.append({
            "id": iid, "group": group, "title": title,
            "criteria": criteria, "why": why, "tone": tone,
        })

    # --- 거시 · 유동성 -----------------------------------------------------
    us = f.get("us10y")
    usn = n("us10y")
    add("m1", "macro", "미 10년물 5.00% 저항선 재돌파 여부",
        "현재 %s · 저항 5.00%%" % (us or "브리핑 확인 필요"),
        "10년물이 다시 5.00%% 위로 올라서면 할인율 부담이 커져 위험자산 비중 확대를 보류한다.",
        "warn" if (usn or 0) >= 4.95 else "ok")

    jan = f.get("jan_hike")
    add("m2", "macro", "1월 FOMC 인상 확률 80% 이상 고착",
        "현재 %s" % (jan or "브리핑 확인 필요"),
        "인상 확률이 80%%를 넘으면 3월 연속 인상 경계가 붙어 단기 반등을 추세로 보지 않는다.",
        "warn" if (n("jan_hike") or 0) >= 80 else "ok")

    vix = f.get("vix")
    add("m3", "macro", "VIX 26 이상 고착 여부",
        "현재 %s" % (("VIX " + vix) if vix else "브리핑 확인 필요"),
        "VIX가 26 위에 머물면 신용 경색과 겹칠 때 방어(현금·단기물) 비중을 유지한다.",
        "warn" if (cl_num(vix) or 0) >= 26 else "ok")

    cpi = f.get("cpi")
    add("m4", "macro", "근원 CPI 2.9% 끈적함 — 3.0% 재상승 확인",
        cpi or "브리핑 확인 필요",
        "헤드라인이 내려도 근원·서비스 물가가 3.0%%로 다시 오르면 매파 해석이 강해진다.")

    dxy = f.get("dxy")
    add("m5", "macro", "달러인덱스 105 상단 돌파",
        "현재 %s" % (dxy or "브리핑 확인 필요"),
        "강달러가 이어지면 신흥국·위험자산 유동성이 같이 줄어 BTC 반등 탄력이 약해진다.",
        "warn" if (n("dxy") or 0) >= 105 else "ok")

    nxt = f.get("next_event")
    if nxt:
        add("m6", "macro", "다음 주요 지표 발표 확인",
            nxt,
            "발표 전 포지션 확대를 멈추고, 결과 확인 뒤 If-Then 시나리오대로 움직인다.")

    # --- BTC 온체인 · 수급 --------------------------------------------------
    btc, lth = f.get("btc"), f.get("lth")
    gap = None
    if n("btc") and n("lth"):
        gap = (n("btc") - n("lth")) / n("lth") * 100
    add("b1", "btc", "LTH 실현가격 %s 일봉 이탈 여부" % (lth or "—"),
        "현재가 %s · 이격 %s" % (btc or "—",
                              ("%+.2f%%" % gap) if gap is not None else "계산 불가"),
        "장기보유자 원가선이 깨지면 2차 투매·연쇄 롱 청산이 나온다. 이탈 시 $42,000~$45,000 하방 테스트로 보고 레버리지 진입을 보류한다.",
        "danger" if (gap is not None and gap < 0) else ("warn" if gap is not None and gap < 1 else "ok"))

    etf = f.get("etf")
    etf5 = f.get("etf5")
    add("b2", "btc", "현물 ETF 순유입 지속 여부",
        ("최근 5거래일 %s" % etf5) if etf5 else (("최근 수급 %s" % etf) if etf else "브리핑 확인 필요"),
        "증시 AI 투매와 무관하게 ETF로 자금이 들어오면 크립토 수급의 독립성을 확인한 것으로 본다.")

    mv, mz = f.get("mvrv"), f.get("mvrv_z")
    add("b3", "btc", "MVRV 1.0 회복 여부",
        "MVRV %s · Z %s" % (mv or "—", mz or "—"),
        "MVRV 1.0 아래는 실현원가 아래의 바닥권이다. 1.0을 회복하면 이익 구간 전환의 첫 신호로 본다.",
        "ok" if (n("mvrv") or 1) < 1 else "warn")

    nupl = f.get("nupl")
    add("b4", "btc", "NUPL 항복 구간(0 아래) 탈출",
        "현재 %s" % (nupl or "브리핑 확인 필요"),
        "NUPL이 0을 넘어서면 손실 물량 소화가 끝나가는 신호다. 0 아래에서는 반등보다 생존이 먼저다.",
        "warn" if (n("nupl") or 0) <= 0 else "ok")

    fng = f.get("fng")
    add("b5", "btc", "공포·탐욕 10 이하 극단 공포",
        "현재 %s" % (fng or "브리핑 확인 필요"),
        "극단 공포는 역발상 매수 구간이지만, 추세 확인 전 분할 접근만 한다.",
        "warn" if (n("fng") is not None and n("fng") <= 10) else "ok")

    kimp = f.get("kimp")
    add("b6", "btc", "김치프리미엄 3% 과열 / 0% 이탈",
        "현재 %s" % (kimp or "브리핑 확인 필요"),
        "국내 프리미엄이 3%%를 넘으면 과열, 마이너스로 돌면 국내 수급 이상 신호로 본다.")

    loss = f.get("loss_utxo")
    if loss:
        add("b7", "btc", "손실 UTXO 50% 근접 여부",
            "현재 %s" % loss,
            "손실 물량 비중이 50%%를 넘어서면 항복이 깊어진 구간으로, 분할 매수 속도를 늦춘다.",
            "warn" if (n("loss_utxo") or 0) >= 50 else "ok")

    oi, fund = f.get("oi"), f.get("funding")
    if oi or fund:
        add("b8", "btc", "레버리지 청산 진정 확인",
            " ".join(x for x in ["OI " + oi if oi else "", "펀딩 " + fund + "%" if fund else ""] if x),
            "미결제약정이 빠지고 펀딩이 중립으로 돌아와야 하락이 멈춘 것으로 본다.")

    # --- IREN · AI 섹터 ----------------------------------------------------
    iren = f.get("iren")
    ichg = f.get("iren_chg")
    add("i1", "iren", "12/17(현지) PUCT 공개회의 — Sweetwater 2 지위 확인",
        "12/18 09:00 KST 결과 확인 후 3회차 30% 집행/보류 결정",
        "600MW 인허가가 가시화되면 3회차를 실행하고, 재분류·지연이 확정되면 보류한다.",
        "warn")

    add("i2", "iren", "IREN 1·2회차 평단 대비 손익 점검",
        # 기준 줄에서 현재가와 전일 변동을 함께 보여 준다
        "현재 %s%s" % (("$" + iren) if iren else "브리핑 확인 필요",
                      (" · %s%% (전일)" % ichg) if ichg else ""),
        "AI 자금조달 공포가 겹치면 종목 자체 뉴스와 무관하게 밀린다. 계획된 회차 외 추격 매수는 하지 않는다.",
        "down")

    add("i3", "iren", "ERCOT Batch Zero 검증 · 75MW+ 신규 중단 유지",
        "검증 완료 9곳 약 5GW · 조건부 Base Load 66.4GW",
        "프로젝트별 상세는 2027년 1월 전 비공개다. 확인 창구는 공개회의와 IREN 8-K뿐이다.")

    nvda = f.get("nvda")
    add("i4", "iren", "NVDA 10-Q 보증 익스포저 $1,180억",
        "NVDA %s · 네오클라우드 자금조달 지연 명시" % (("$" + nvda) if nvda else "10-Q 확인"),
        "엔비디아가 보증한 네오클라우드가 자금조달에 막히면 IREN 같은 인프라주가 먼저 맞는다.")

    add("i5", "iren", "AVGO 가이던스 상향 vs 신용 경계",
        "FY27 AI 반도체 $115B → $125B 상향",
        "AI 수요 자체는 견조하지만, 비투자등급 자금조달 경색이면 밸류에이션보다 유동성이 먼저다.")

    return items


def build_checklist_bundle(days, btc_data_path=None, downloads_dir=None):
    """data.json에 함께 담는 체크리스트·If-Then 번들(최신 자체 시황 기준)."""
    dash_path = resolve_btc_data_path(btc_data_path, downloads_dir or "/workspace/downloads")
    try:
        dash = cl_dashboard_summary(dash_path)
    except Exception:
        dash = None

    self_dates = [d for d in days if ((days[d].get("docs") or {}).get("self") or "").strip()]
    if not self_dates:
        return {
            "ok": False,
            "error": "no_brief",
            "brief": {"date": None, "title": "시황 브리핑 없음", "asof": None, "file": None},
            "hero": [],
            "groups": GROUP_META,
            "checklist": [],
            "scenarios": [],
            "scenarios_source": None,
            "sections": [],
            "dashboard": dash,
            "source": {"self_brief_date": None, "btc_dashboard": os.path.basename(dash_path) if dash_path else None},
        }

    brief_date = max(self_dates)
    md = days[brief_date]["docs"]["self"]
    try:
        brief = cl_brief_from_docs(brief_date, md)
    except Exception as exc:
        return {
            "ok": False,
            "error": "brief_read_failed: %s" % exc,
            "brief": {"date": None, "title": "시황 브리핑 없음", "asof": None, "file": None},
            "hero": [],
            "groups": GROUP_META,
            "checklist": [],
            "scenarios": [],
            "scenarios_source": None,
            "sections": [],
            "dashboard": dash,
            "source": {"self_brief_date": None, "btc_dashboard": os.path.basename(dash_path) if dash_path else None},
        }

    facts = cl_extract_facts(brief, dash)
    checklist = cl_build_checklist(facts, brief["date"])
    scenarios = cl_scenario_records(brief)
    src = brief["date"]
    if not scenarios:
        scenarios = FALLBACK_SCENARIOS
        src = "2026-12-11 (기준 시나리오)"

    btc_disp = ("$" + facts["btc"]) if facts.get("btc") else "—"
    lth_disp = ("$" + facts["lth"]) if facts.get("lth") else "—"
    gap = None
    if facts.get("btc_n") and facts.get("lth_n"):
        gap = (facts["btc_n"] - facts["lth_n"]) / facts["lth_n"] * 100

    hero = [
        {"key": "btc", "label": "BTC", "value": btc_disp,
         "sub": ("%s%% · LTH 대비 %s%%" % (facts["btc_chg"], "%+.2f" % gap))
                if gap is not None and facts.get("btc_chg")
                else ("전일 %s%%" % facts["btc_chg"] if facts.get("btc_chg") else "브리핑 기준가"),
         "tone": "down" if (gap is not None and gap < 0) else "neutral"},
        {"key": "lth", "label": "LTH 실현가", "value": lth_disp,
         "sub": ("현재가 %+.2f%%" % gap) if gap is not None else "핵심 분기점",
         "tone": "warn" if (gap is not None and abs(gap) < 1) else ("danger" if (gap or 0) < 0 else "neutral")},
        {"key": "us10y", "label": "미 10년물", "value": facts.get("us10y") or "—",
         "sub": "저항 5.00%", "tone": "warn" if (facts.get("us10y_n") or 0) >= 4.95 else "neutral"},
        {"key": "iren", "label": "IREN", "value": ("$" + facts["iren"]) if facts.get("iren") else "—",
         "sub": ("%s%% · 3회차 12/18" % facts["iren_chg"]) if facts.get("iren_chg") else "3회차 12/18",
         "tone": "down"},
    ]

    sections = brief["sections"]
    budget = 120_000
    trimmed = []
    for sec in sections:
        body = sec["md"]
        if budget <= 0:
            break
        if len(body) > budget:
            body = body[:budget].rsplit("\n", 1)[0] + "\n\n_(길이 제한으로 일부 생략)_"
        budget -= len(body)
        trimmed.append({"key": sec["key"], "title": sec["title"], "md": body})

    return {
        "ok": True,
        "error": None,
        "brief": {"date": brief["date"], "title": brief["title"], "asof": brief["asof"],
                  "file": brief["file"]},
        "hero": hero,
        "groups": GROUP_META,
        "checklist": checklist,
        "scenarios": scenarios,
        "scenarios_source": src,
        "sections": trimmed,
        "dashboard": dash,
        "source": {
            "self_brief_date": brief["date"],
            "btc_dashboard": os.path.basename(dash_path) if dash_path else None,
        },
    }


def build_payload(downloads_dir, btc_data_path=None):
    idx = scan_index(downloads_dir)
    dates = [{"date": e["date"], "count": e["count"], "keys": e["keys"]} for e in idx]
    days = {}
    for e in idx:
        days[e["date"]] = read_day_payload(e, downloads_dir)
    current = days[idx[0]["date"]] if idx else None
    checklist = build_checklist_bundle(days, btc_data_path, downloads_dir)
    generated_at = datetime.datetime.now(KST).isoformat(timespec="seconds")
    return {
        "generated_at": generated_at,
        "channels": [
            {"key": c["key"], "label": c["label"], "desc": c["desc"]} for c in CHANNELS
        ],
        "dates": dates,
        "current": current,
        "days": days,
        "checklist": checklist,
    }


def main():
    ap = argparse.ArgumentParser(description="매일 시황 브리핑 data.json 빌더")
    ap.add_argument("--downloads-dir", default=None, help="브리핑 .md 파일 폴더")
    ap.add_argument(
        "--btc-data",
        default=None,
        help="BTC 사이클 대시보드 data.json 경로 (기본: /workspace/btc-cycle-dashboard/data.json)",
    )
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

    payload = build_payload(downloads_dir, args.btc_data)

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
    cl = payload.get("checklist") or {}
    dash = cl.get("dashboard") or {}
    print(
        "체크리스트 번들: "
        f"ok={cl.get('ok')} · 기준일 {((cl.get('brief') or {}).get('date'))} · "
        f"관문 {len(cl.get('checklist') or [])}개 · 시나리오 {len(cl.get('scenarios') or [])}개 · "
        f"대시보드 지표 {len(dash.get('rows') or [])}개"
    )


if __name__ == "__main__":
    main()
