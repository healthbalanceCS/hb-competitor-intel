#!/usr/bin/env python3
# 네이버 뉴스/블로그/카페 수집기 (NAVER API HUB)
# 실행:  python3 naver_news.py            (기본 주제 전체)
#        python3 naver_news.py comp mat   (특정 주제만)

import html, json, os, re, sys, time, datetime as dt

try:
    import requests
except ImportError:
    sys.exit("requests 가 필요합니다.  pip3 install requests")

CRED = os.path.expanduser("~/.naver_creds.json")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "naver_news.json")
BASE = "https://naverapihub.apigw.ntruss.com"

# 네이버 뉴스 검색은 긴 자연어 질의에 약합니다. 짧은 질의 여러 개로 나눕니다.
TOPICS = {
    "comp": {"label": "경쟁사", "src": "news",
             # 마지막 보루입니다. 평소에는 워크플로의 RIVALS_CSV 가 덮어씁니다.
             "q": ["헬스헬퍼", "비에날씬", "푸드올로지", "에스더포뮬러"]},
    "new":  {"label": "신제품 출시", "src": "news",
             "q": ["건강기능식품 출시", "건기식 신제품", "이너뷰티 출시",
                   "유산균 출시", "다이어트 건기식 출시"]},
    "ind":  {"label": "이너뷰티·다이어트 업계", "src": "news",
             "q": ["건강기능식품 시장", "이너뷰티 시장", "다이어트 보조제",
                   "건기식 편의점", "건기식 ODM"]},
    "mat":  {"label": "개별인정형 원료", "src": "news",
             "q": ["개별인정형 원료", "기능성 원료 인정", "식약처 건강기능식품 인정"]},
    "reg":  {"label": "규제·행정", "src": "news",
             "q": ["식약처 건강기능식품 점검", "건강기능식품 표시광고", "기능성 표시 식품"]},
    "chan": {"label": "채널·플랫폼", "src": "news",
             "q": ["건강기능식품 편의점", "올리브영 건강기능식품", "건기식 팝업스토어",
                   "무신사 뷰티 건강"]},
    "trend":{"label": "마케팅·소비자 트렌드", "src": "news",
             "q": ["Z세대 소비 트렌드", "건강기능식품 소비자 조사", "이너뷰티 마케팅",
                   "건기식 인플루언서 마케팅"]},
}
# 경쟁사 질의는 대시보드에서 바꿉니다.
# 워크플로가 요청 내용을 request.txt 에 그대로 적어 둡니다. 해석은 여기서 합니다.
# 설정을 더 늘리고 싶으면 이 함수만 고치면 됩니다. 워크플로는 건드릴 필요가 없습니다.
def ask(key, default=None):
    """request.txt 에서 '키: 값' 한 줄을 읽습니다."""
    path = os.path.join(HERE, "request.txt")
    if not os.path.exists(path):
        return default
    for line in open(path, encoding="utf-8", errors="replace"):
        head, sep, tail = line.partition(":")
        if sep and head.strip() == key:
            v = tail.strip()
            if v:
                return v
    return default


def ask_list(key, limit=20, env=""):
    # 환경변수 이름은 영문이어야 합니다. GitHub Actions 가 한글 이름을 못 받습니다.
    v = ask(key) or (os.environ.get(env, "") if env else "")
    out, seen = [], set()
    for x in v.split(","):
        x = re.sub(r"[^가-힣A-Za-z0-9 ._-]", "", x).strip()
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out[:limit]


# 경쟁사 질의는 (1) 요청 본문, (2) 워크플로가 넘기는 NEWS_KEYWORDS, (3) 아래 기본값 순입니다.
# 예약 실행은 요청 본문이 비어서 (2) 로 떨어집니다. 예전에는 (2) 가 없어 (3) 으로 갔고,
# 그 기본값이 추적 목록과 어긋난 채 굳어 있었습니다(에스더포뮬러 누락, 안 쓰는 브랜드 5개).
_qs = ask_list("뉴스키워드", env="NEWS_KEYWORDS")
if _qs:
    TOPICS["comp"]["q"] = _qs
    print("경쟁사 질의를 요청값으로 교체: " + ", ".join(_qs))
else:
    print("경쟁사 질의: 스크립트 기본값 " + ", ".join(TOPICS["comp"]["q"]))

DAYS = 7           # 수집한 날 기준 지난 7일. 모든 주제에 똑같이 적용합니다.
DAYS_BY_TOPIC = {}
PER_QUERY = 20     # 질의당 가져올 건수

TAG = re.compile(r"<[^>]+>")


def creds():
    if os.environ.get("NCP_KEY_ID") and os.environ.get("NCP_KEY"):
        # GitHub Actions 등 CI 환경: 시크릿을 환경변수로 받는다
        c = {"ncp_key_id": os.environ["NCP_KEY_ID"], "ncp_key": os.environ["NCP_KEY"]}
        for k in ("searchad_api_key", "searchad_secret", "customer_id"):
            if os.environ.get(k.upper()):
                c[k] = os.environ[k.upper()]
        return c
    if not os.path.exists(CRED):
        sys.exit("자격증명이 없습니다. " + CRED + " 또는 환경변수 NCP_KEY_ID / NCP_KEY 를 설정하세요.")
    c = json.load(open(CRED, encoding="utf-8"))
    for k in ("ncp_key_id", "ncp_key"):
        if not c.get(k):
            sys.exit("자격증명에 " + k + " 가 비어 있습니다.")
    return c


def clean(t):
    return html.unescape(TAG.sub("", t or "")).strip()


def get(c, path, params, tries=3):
    h = {"X-NCP-APIGW-API-KEY-ID": c["ncp_key_id"],
         "X-NCP-APIGW-API-KEY": c["ncp_key"]}
    last = None
    for i in range(tries):
        try:
            r = requests.get(BASE + path, headers=h, params=params, timeout=25)
        except Exception as ex:
            last = {"error": "network", "detail": str(ex)[:200]}
        else:
            if r.status_code == 200:
                return r.json()
            last = {"error": r.status_code, "detail": r.text[:250]}
            if r.status_code in (400, 404):
                break
        time.sleep(1.5 * (i + 1))
    return last


def parse_date(s):
    # 뉴스: 'Mon, 01 Dec 2026 09:00:00 +0900'
    for fmt in ("%a, %d %b %Y %H:%M:%S %z",):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except Exception:
            pass
    return None


def source_of(link, orig):
    if orig and "news.naver.com" not in orig:
        m = re.match(r"https?://(?:www\.)?([^/]+)", orig)
        if m:
            return m.group(1)
    return "네이버뉴스" if "naver.com" in (link or "") else ""


# ── 키워드 후보 자동 추출 ──────────────────────────────────
# 수집한 제목에서 검색어 리서치에 걸 만한 말을 뽑습니다.
# 형태소 분석기 없이 어절 기준으로 자르므로 완벽하지 않습니다.
# 사람이 고르는 후보 목록이지 확정된 키워드가 아닙니다.

STOP = set("""
출시 론칭 선보여 공개 확대 강화 진출 돌파 달성 기록 공시 선정 개최 진행 모집 오픈
증가 감소 성장 하락 상승 전년 올해 내년 지난해 이번 최초 최대 최고 국내 해외 업계
기업 회사 브랜드 제품 시장 소비자 고객 매출 영업 실적 분기 상반기 하반기 기준 대비
관련 위해 통해 따라 대한 등을 등의 라는 이라 하는 했다 한다 된다 되는 밝혀 전했다
단독 기획 한정 특가 할인 이벤트 증정 패키지 리뉴얼 캠페인 인터뷰 포토 영상 사진 배합 겨냥 돌파 입점 예고 진행 함유 적용 상품 판매 구매 혜택 행사 확정 예정 임박 마감 돌입
""".split())

JOSA = ("으로써","으로서","에서는","에게서","으로는","이라는","라는","에서","에게","으로",
        "까지","부터","보다","처럼","마다","조차","라도","이나","과의","와의","의","을","를",
        "은","는","이","가","에","로","도","과","와","만","도록")

def strip_josa(w):
    for j in JOSA:
        if len(w) > len(j) + 1 and w.endswith(j):
            return w[: -len(j)]
    return w

HANGUL = re.compile(r"[가-힣A-Za-z0-9]+")

# 원료명으로 끝나는 꼴. 이너뷰티·건기식 기사에서 가장 자주 쓰이는 어미입니다.
MAT_TAIL = ("추출물", "분말", "농축액", "발효물", "펩타이드", "콜라겐", "유산균",
            "프로바이오틱스", "비타민", "오메가3", "효모", "아연", "칼슘", "마그네슘",
            "루테인", "콘드로이틴", "글루코사민", "히알루론산", "엽산", "철분")
# 기능성 표현. "X 건강", "X 개선" 같은 두 어절을 잡습니다.
FUNC_TAIL = ("건강", "개선", "감소", "관리", "완화", "저하", "케어")
# 제품명 신호. 이 말 바로 앞 어절이 보통 제품명입니다.
LAUNCH = ("출시", "론칭", "선보", "인정", "출범", "공개")
SUFFIX_ACID = re.compile(r"산$")   # 감마리놀렌산, 히알루론산
CODE = re.compile(r"^[가-힣]{2,}[A-Za-z]\d*$|^[가-힣]{2,}[A-Za-z]{1,3}\d+$")
# 앞에 붙어도 뜻이 없는 말. "동시 개선", "건강 기능성" 같은 조각을 막습니다.
VAGUE = set("동시 함께 매우 크게 대폭 전반 각종 다양 주요 기능성 종합 품질 국민 전국 가족 안팎 복합 시술 식품안전 통합 맞춤".split())
# 수량 표현이 든 말은 키워드가 아닙니다. "프린세스 1기" 같은 것.
COUNTER = re.compile(r"\d+\s*(기|개|회|명|차|종|입|주|탄)\b")


def kw_candidates(topics, limit=20):
    """제목에서 검색어 리서치에 걸 만한 말을 뽑습니다.

    빈도만 보면 원료명이 전부 빠집니다. 감마리놀렌산처럼 기사 한 건에만
    나오는 말이 오히려 선점 가치가 큽니다. 그래서 꼴을 먼저 보고
    빈도는 가산점으로만 씁니다.
    """
    tally = {}

    def add(term, tid, title, why, pts):
        term = term.strip()
        if len(term) < 2 or term.isdigit():
            return
        if any(w in STOP for w in term.split()):
            return
        if COUNTER.search(term):
            return
        if term[0].isdigit():
            return
        rec = tally.setdefault(term, {"term": term, "score": 0, "n": 0,
                                      "topics": set(), "from": title, "why": set()})
        rec["score"] += pts
        rec["why"].add(why)
        rec["topics"].add(tid)

    for tid, t in topics.items():
        qset = set(t.get("queries", []))
        for it in t.get("items", []):
            title = it.get("title", "")
            raw = HANGUL.findall(title)
            words = [strip_josa(w) for w in raw]
            words = [w for w in words if len(w) >= 2]
            seen_here = set()

            for i, w in enumerate(words):
                if w in qset or w in STOP:
                    continue
                # 원료명 꼴
                tail = next((x for x in MAT_TAIL if w.endswith(x)), None)
                if (tail and len(w) > len(tail) + 1) or (len(w) >= 5 and SUFFIX_ACID.search(w)):
                    add(w, tid, title, "원료명 꼴", 3)   # 어미만인 말(추출물)은 제외
                # 영문·숫자가 섞인 말 (PDRN, 코엔자임Q10, 코어D)
                # 한글로 시작해 영문·숫자로 끝나는 꼴만. GS샵·K뷰티처럼 영문이
                # 앞에 오면 유통사·매체명이라 키워드가 아닙니다.
                if CODE.match(w):
                    add(w, tid, title, "성분·제품 코드", 2)
                # 기능성 두 어절
                if (i + 1 < len(words) and words[i + 1] in FUNC_TAIL
                        and w not in FUNC_TAIL and w not in VAGUE):
                    add(w + " " + words[i + 1], tid, title, "기능성 표현", 3)
                # 제품명: 출시·론칭 바로 앞
                if i + 1 < len(words) and words[i + 1].startswith(LAUNCH):
                    add(w, tid, title, "제품·브랜드명", 2)
                    if i >= 1:
                        add(words[i - 1] + " " + w, tid, title, "제품·브랜드명", 2)
                if w not in seen_here:
                    seen_here.add(w)
                    rec = tally.get(w)
                    if rec:
                        rec["n"] += 1

    out = []
    for rec in tally.values():
        score = rec["score"] + max(0, rec["n"] - 1)   # 여러 기사에 나오면 가산
        if score < 2:
            continue
        out.append({"term": rec["term"], "score": score, "n": rec["n"],
                    "topic": sorted(rec["topics"])[0], "from": rec["from"],
                    "note": " · ".join(sorted(rec["why"]))
                            + (" · 기사 %d건" % rec["n"] if rec["n"] > 1 else "")})
    out.sort(key=lambda x: (-x["score"], x["term"]))

    phrases = [x["term"] for x in out if " " in x["term"]]
    kept = [x for x in out
            if " " in x["term"] or not any(x["term"] in p for p in phrases)]
    return kept[:limit]


# ── 보도자료 RSS ───────────────────────────────────────────
# 뉴스와이어는 기업이 직접 올리는 보도자료입니다. 기자가 쓴 기사가 아니라
# 회사 발표문이라, 신제품·프로모션이 기사보다 먼저 올라옵니다.
# api.newswire.co.kr 의 robots.txt 는 전체 허용입니다(2026-12 확인).
# 출처를 "뉴스와이어 보도자료" 로 적어 두니 화면에서 기사와 구분됩니다.
RSS_FEEDS = [
    {"url": "https://api.newswire.co.kr/rss/industry/1004",
     "label": "건강기능식품 보도자료", "src": "뉴스와이어 보도자료"},
]
RSS_UA = "hb-competitor-intel/1.0 (weekly competitor report; contact via GitHub)"
RSS_BODY_MAX = 300

# 보도자료를 기존 주제에 나눠 담습니다. 새 주제를 만들면 시트와 화면까지
# 같이 고쳐야 해서, 지금 쓰는 주제 안에서 가릅니다.
RSS_RULES = [
    ("reg",  ("식약처", "인정", "기능성 표시", "표시광고", "행정", "고시", "회수", "적발")),
    ("chan", ("올리브영", "편의점", "입점", "팝업", "쿠팡", "무신사", "홈쇼핑", "면세")),
    ("new",  ("출시", "론칭", "선보", "신제품", "리뉴얼", "공개")),
    ("mat",  ("개별인정형", "원료", "특허", "임상", "논문", "학회")),
]


def rss_topic(text, brands):
    """보도자료 한 건이 어느 주제인지 고릅니다. 경쟁사가 먼저입니다."""
    for b in brands:
        if b and b in text:
            return "comp"
    for tid, words in RSS_RULES:
        if any(w in text for w in words):
            return tid
    return "ind"


def rss_items(feed, floor):
    """RSS 를 읽어 기사와 같은 모양으로 돌려줍니다. 실패해도 수집은 계속합니다."""
    import xml.etree.ElementTree as ET
    try:
        r = requests.get(feed["url"], timeout=25, headers={"User-Agent": RSS_UA})
    except Exception as ex:
        return [], {"error": "network", "detail": str(ex)[:200]}
    if r.status_code != 200:
        return [], {"error": r.status_code, "detail": r.text[:200]}
    try:
        root = ET.fromstring(r.content)
    except Exception as ex:
        return [], {"error": "parse", "detail": str(ex)[:200]}

    rows = []
    for it in root.iter("item"):
        title = clean(it.findtext("title") or "")
        if not title:
            continue
        d = parse_date((it.findtext("pubDate") or "").strip())
        if not d or d < floor:
            continue
        body = clean(it.findtext("description") or "")
        body = re.sub(r"\s+", " ", body)[:RSS_BODY_MAX]
        rows.append({"title": title, "body": body, "date": d.isoformat(),
                     "link": (it.findtext("link") or "").strip(),
                     "src": feed["src"], "query": feed["label"]})
    return rows, None


def main():
    want = [a for a in sys.argv[1:] if a in TOPICS] or list(TOPICS.keys())
    c = creds()
    today = dt.date.today()
    out = {"collected_at": today.isoformat(), "window_days": DAYS,
           "window_days_by_topic": DAYS_BY_TOPIC,
           "source": "NAVER API HUB 뉴스 검색 + 뉴스와이어 보도자료 RSS", "topics": {}, "errors": []}
    seen = {}

    for tid in want:
        t = TOPICS[tid]
        days = DAYS_BY_TOPIC.get(tid, DAYS)
        floor = today - dt.timedelta(days=days)
        print("\n[%s] %s  (최근 %d일)" % (tid, t["label"], days), file=sys.stderr)
        rows = []
        for q in t["q"]:
            r = get(c, "/search/v1/news",
                    {"query": q, "display": PER_QUERY, "sort": "date"})
            if isinstance(r, dict) and "error" in r:
                print("   %-18s 실패 %s" % (q, r), file=sys.stderr)
                out["errors"].append({"topic": tid, "query": q, "error": r})
                continue
            items = r.get("items", [])
            kept = 0
            for it in items:
                d = parse_date(it.get("pubDate", ""))
                if not d or d < floor:
                    continue
                link = it.get("link") or ""
                key = re.sub(r"\W+", "", clean(it.get("title", "")))[:40]
                if key in seen:
                    continue
                seen[key] = 1
                rows.append({"title": clean(it.get("title")),
                             "body": clean(it.get("description")),
                             "date": d.isoformat(), "link": link,
                             "src": source_of(link, it.get("originallink")),
                             "query": q})
                kept += 1
            print("   %-18s %2d건 중 %2d건 채택" % (q, len(items), kept), file=sys.stderr)
            time.sleep(0.25)
        rows.sort(key=lambda x: x["date"], reverse=True)
        out["topics"][tid] = {"label": t["label"], "queries": t["q"],
                              "window_days": days, "items": rows}
        print("   소계 %d건" % len(rows), file=sys.stderr)

    # 보도자료 RSS. 네이버 뒤에 돌려서, 같은 내용이면 기사 쪽을 남깁니다.
    brands = TOPICS["comp"]["q"]
    floor = today - dt.timedelta(days=DAYS)
    for feed in RSS_FEEDS:
        rows, err = rss_items(feed, floor)
        if err:
            print("\n[rss] %s 실패 %s" % (feed["label"], err), file=sys.stderr)
            out["errors"].append({"topic": "rss", "query": feed["url"], "error": err})
            continue
        kept = 0
        for row in rows:
            key = re.sub(r"\W+", "", row["title"])[:40]
            if key in seen:
                continue
            seen[key] = 1
            tid = rss_topic(row["title"] + " " + row["body"], brands)
            if tid not in want:
                continue
            bucket = out["topics"].setdefault(
                tid, {"label": TOPICS[tid]["label"], "queries": TOPICS[tid]["q"],
                      "window_days": DAYS, "items": []})
            bucket["items"].append(row)
            kept += 1
        for v in out["topics"].values():
            v["items"].sort(key=lambda x: x["date"], reverse=True)
        print("\n[rss] %s  %d건 중 %d건 채택" % (feed["label"], len(rows), kept),
              file=sys.stderr)
        out.setdefault("rss", []).append(
            {"url": feed["url"], "label": feed["label"], "found": len(rows), "kept": kept})

    total = sum(len(v["items"]) for v in out["topics"].values())
    out["kwcand"] = kw_candidates(out["topics"])
    print("\n키워드 후보 %d개" % len(out["kwcand"]), file=sys.stderr)
    for k in out["kwcand"][:12]:
        print("   %-22s %s" % (k["term"], k["note"]), file=sys.stderr)

    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("\n최근 %d일 %d건 저장: %s" % (DAYS, total, OUT))
    if out["errors"]:
        print("실패한 질의 %d건이 있습니다." % len(out["errors"]))


if __name__ == "__main__":
    main()
