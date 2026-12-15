#!/usr/bin/env python3
# 네이버 키워드 수집기 v3 (NAVER API HUB 전용)
#
# v3 변경점
#  - 월별 추이를 키워드 5개씩 한 호출로 묶음. 한 응답 안에서 한 번만
#    정규화되므로 키워드 간 크기 비교가 성립한다. (v2는 키워드마다
#    따로 호출해 전부 각자 100이 되어 비교 불가였음)
#  - 블로그/카페/뉴스 문서수(total)를 수집. 검색광고 경쟁강도 대용.
#  - 검색광고 API 없이 동작. 절대 검색수만 비는 상태로 완결.
#
# 실행:  python3 naver_keyword.py 맥스컷 비에날씬 콜레올로지

import json, os, sys, time, datetime as dt

try:
    import requests
except ImportError:
    sys.exit("requests 가 필요합니다.  pip3 install requests")

CRED = os.path.expanduser("~/.naver_creds.json")
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "naver_keywords.json")
# 카테고리 캐시. 키워드마다 후보 5개를 찔러보는 데만 호출 5번이 듭니다.
# 한 키워드의 카테고리는 거의 안 바뀌므로 한 번 정하면 적어두고 다시 씁니다.
# 90일이 지나면 다시 찾습니다. CATCACHE_OFF=1 이면 캐시를 쓰지 않습니다.
CATCACHE = os.path.join(HERE, "data", "keyword_categories.json")
CATCACHE_DAYS = 90

BASE = "https://naverapihub.apigw.ntruss.com"
TREND = BASE + "/search-trend/v1/search"
SHOP = BASE + "/shopping/v1/category"
DOCS = {"blog": "/search/v1/blog", "cafe": "/search/v1/cafearticle",
        "news": "/search/v1/news"}

KEYWORDS = ["맥스컷", "비에날씬", "콜레올로지"]
GROUP_MAX = 5   # 검색어트렌드 keywordGroups 상한

CAT_CANDIDATES = [
    ("50000006", "식품"), ("50000008", "생활/건강"),
    ("50000002", "화장품/미용"), ("50000007", "스포츠/레저"),
    ("50000005", "출산/육아"),
]
AGE_LABEL = {"10": "10대", "20": "20대", "30": "30대",
             "40": "40대", "50": "50대", "60": "60대이상"}
GENDER_LABEL = {"m": "남성", "f": "여성"}
DEVICE_LABEL = {"pc": "PC", "mo": "모바일"}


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


def headers(c):
    return {"X-NCP-APIGW-API-KEY-ID": c["ncp_key_id"],
            "X-NCP-APIGW-API-KEY": c["ncp_key"],
            "Content-Type": "application/json"}


def call(c, url, body=None, params=None, tries=3):
    last = None
    for i in range(tries):
        try:
            if body is None:
                r = requests.get(url, headers=headers(c), params=params, timeout=25)
            else:
                r = requests.post(url, headers=headers(c),
                                  data=json.dumps(body), timeout=25)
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


def parse_group(arg):
    """'주제어=하위1;하위2' 를 (주제어, [검색어...]) 로 가릅니다.

    네이버 검색어트렌드는 한 그룹의 검색어들을 하나로 합산해 지수를 냅니다.
    대시보드가 쉼표로 주제어를 가르므로 하위 검색어는 물결표로 잇습니다.
    세미콜론을 쓰다가 워크플로의 셸 메타문자 제거(tr -d)에 지워져
    네 개가 한 덩어리로 붙은 적이 있습니다. 물결표는 지워지지 않습니다.
    받는 쪽은 둘 다 받아 둡니다.
    '=' 가 없으면 예전처럼 주제어 하나짜리 그룹입니다.
    """
    name, sep, rest = arg.partition("=")
    name = name.strip()
    if not sep:
        return name, [name]
    subs = [x.strip() for x in rest.replace(";", "~").split("~") if x.strip()]
    # 주제어는 네이버가 자동으로 포함하지 않습니다. 직접 넣습니다.
    kws = [name] + [x for x in subs if x != name]
    # 한 그룹 20개가 상한입니다. 넘으면 뒤를 버리고 경고합니다.
    if len(kws) > 20:
        print("   [경고] %s: 검색어 %d개라 20개까지만 씁니다" % (name, len(kws)),
              file=sys.stderr)
        kws = kws[:20]
    return name, kws


DAILY_DAYS = 90   # 일간은 최근 90일만. 1년치는 양이 너무 커집니다.


def daily_batch(c, kws, s, e):
    """같은 묶음을 일간으로 한 번 더. 대시보드가 여기서 주간을 만듭니다."""
    groups = [parse_group(k) for k in kws]
    body = {"startDate": s, "endDate": e, "timeUnit": "date",
            "keywordGroups": [{"groupName": n, "keywords": t} for n, t in groups]}
    r = call(c, TREND, body=body)
    if isinstance(r, dict) and "error" in r:
        return {n: dict(r) for n, _ in groups}
    out = {}
    for g in r.get("results", []):
        pts = g.get("data", [])
        out[g.get("title")] = {
            "days": [p.get("period") for p in pts],
            "daily": [round(float(p.get("ratio", 0)), 1) for p in pts]}
    return out


def monthly_batch(c, kws, s, e):
    """키워드 최대 5개를 한 호출로. 한 응답 내에서 상호 비교 가능.

    kws 의 각 항목은 '주제어' 또는 '주제어=하위1;하위2' 입니다.
    """
    groups = [parse_group(k) for k in kws]
    for name, terms in groups:
        if len(terms) > 1:
            print("   합산 %s <- %s" % (name, ", ".join(terms[1:])), file=sys.stderr)
    body = {"startDate": s, "endDate": e, "timeUnit": "month",
            "keywordGroups": [{"groupName": n, "keywords": t} for n, t in groups]}
    r = call(c, TREND, body=body)
    if isinstance(r, dict) and "error" in r:
        return {n: dict(r) for n, _ in groups}
    out = {}
    for res in r.get("results", []):
        out[res.get("title")] = [
            {"month": x["period"][:7], "index": round(float(x["ratio"]), 1)}
            for x in res.get("data", [])]
    for k in kws:
        out.setdefault(k, {"error": "not_in_response"})
    return out


def segment(c, kind, cat, kw, s, e):
    """쇼핑인사이트 키워드 세그먼트. 한 응답 내 group 들은 비교 가능."""
    r = call(c, SHOP + "/keyword/" + kind,
             body={"startDate": s, "endDate": e, "timeUnit": "month",
                   "category": cat, "keyword": kw})
    if isinstance(r, dict) and "error" in r:
        return r
    res = r.get("results", [])
    if not res:
        return {"error": "empty"}
    agg = {}
    for x in res[0].get("data", []):
        g = x.get("group")
        if g is not None:
            agg[g] = agg.get(g, 0.0) + float(x.get("ratio", 0))
    if not agg:
        return {"error": "no_group"}
    tot = sum(agg.values())
    lab = {"age": AGE_LABEL, "gender": GENDER_LABEL, "device": DEVICE_LABEL}[kind]
    return {lab.get(g, g): round(v / tot * 100, 1) for g, v in sorted(agg.items())}


def load_cats():
    try:
        with open(CATCACHE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_cats(d):
    try:
        os.makedirs(os.path.dirname(CATCACHE), exist_ok=True)
        with open(CATCACHE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=2, sort_keys=True)
    except Exception as ex:
        print("   카테고리 캐시를 저장하지 못했습니다: %s" % ex, file=sys.stderr)


def cached_cat(cache, kw):
    """아직 쓸 만한 캐시면 (cat_id, name, age_groups) 를, 아니면 None 을 돌려준다."""
    if os.environ.get("CATCACHE_OFF") == "1":
        return None
    v = cache.get(kw)
    if not isinstance(v, dict) or not v.get("at"):
        return None
    try:
        age = (dt.date.today() - dt.date.fromisoformat(v["at"])).days
    except Exception:
        return None
    if age > CATCACHE_DAYS:
        return None
    # 찾지 못했다고 적힌 것도 그대로 믿습니다. 없는 키워드를 매주 5번씩 찌르지 않습니다.
    return (v.get("cat_id"), v.get("name"), int(v.get("age_groups") or 0))


def find_cat(c, kw, s, e):
    """후보 카테고리를 전부 찔러보고 연령 그룹이 가장 많은 것을 채택."""
    best = (None, None, 0)
    for cat, name in CAT_CANDIDATES:
        r = segment(c, "age", cat, kw, s, e)
        n = 0 if (isinstance(r, dict) and "error" in r) else len(r)
        print("      %-10s(%s) 연령그룹 %d" % (name, cat, n), file=sys.stderr)
        if n > best[2]:
            best = (cat, name, n)
        time.sleep(0.2)
    return best


def doc_counts(c, kw):
    """블로그/카페/뉴스 문서수. 검색광고 경쟁강도 대용 지표."""
    out = {}
    for name, path in DOCS.items():
        r = call(c, BASE + path, params={"query": kw, "display": 1})
        if isinstance(r, dict) and "error" in r:
            out[name] = r
        else:
            out[name] = r.get("total")
        time.sleep(0.2)
    return out


def main():
    raw = sys.argv[1:] or KEYWORDS
    # 월별추이만 그룹을 씁니다. 쇼핑인사이트와 문서수는 주제어 하나로 조회합니다.
    kws = [parse_group(a)[0] for a in raw]
    GROUPARG = {parse_group(a)[0]: a for a in raw}
    c = creds()
    t = dt.date.today()
    # 어제까지 받습니다. 이번 달도 들어오고, 월 수가 13개로 유지돼
    # 그래프 눈금 간격이 일정합니다. 이번 달은 날짜가 덜 차서 값이 낮게 나옵니다.
    e = t - dt.timedelta(days=1)
    s = (e.replace(day=1) - dt.timedelta(days=365)).replace(day=1)
    e_d = e
    s, e = s.isoformat(), e.isoformat()

    out = {"collected_at": t.isoformat(), "period": [s, e], "keywords": {},
           "method": {
               "일간추이": "검색어트렌드 API, 최근 %d일. 주간은 대시보드가 이 값을 월요일 기준으로 더해 다시 100 으로 맞춘 값입니다" % DAILY_DAYS,
               "월별추이": "검색어트렌드 API. 같은 batch 번호끼리만 크기 비교 가능. 절대 검색수 아님. 마지막 달은 진행 중이라 날짜가 덜 찼습니다",
               "기기/성별/연령": "쇼핑인사이트 키워드 API. 네이버쇼핑 클릭 기준 비중(%)",
               "문서수": "네이버 검색 API total. 콘텐츠 경쟁강도 대용이며 광고 경쟁강도가 아님",
               "미수집": "월간 절대 검색수. 검색광고 키워드도구가 있어야 하며 계정 책임자 권한 필요"}}

    print("기간 %s ~ %s" % (s, e), file=sys.stderr)

    # 1) 월별 추이: 5개씩 묶어서
    ds = (e_d - dt.timedelta(days=DAILY_DAYS - 1)).isoformat()
    batches = [[GROUPARG[k] for k in kws[i:i + GROUP_MAX]]
               for i in range(0, len(kws), GROUP_MAX)]
    daily = {}
    monthly = {}
    for bi, batch in enumerate(batches, 1):
        print("\n[월별추이 batch %d] %s" % (bi, ", ".join(batch)), file=sys.stderr)
        got = monthly_batch(c, batch, s, e)
        # batch 는 '주제어=하위...' 형태이고 응답은 주제어로 옵니다. 주제어로 맞춥니다.
        names = [parse_group(a)[0] for a in batch]
        for k in names:
            monthly[k] = (got.get(k, {"error": "no_trend_data"}), bi)
        # 같은 묶음을 일간으로 한 번 더. 주간은 대시보드가 여기서 계산합니다.
        print("[일간 batch %d] %s ~ %s" % (bi, ds, e), file=sys.stderr)
        gd = daily_batch(c, batch, ds, e)
        for k in names:
            v = gd.get(k)
            if isinstance(v, dict) and "days" in v:
                daily[k] = v
            else:
                print("   %s 일간 없음" % k, file=sys.stderr)
        for k in names:
            v = got.get(k)
            if isinstance(v, dict) or v is None:
                print("   %s 실패 %s" % (k, v), file=sys.stderr)
            elif not v:
                # 검색량이 네이버 기준 아래면 트렌드 data 가 빈 배열로 옵니다.
                # 예전에는 여기서 max() 가 터져 수집 전체가 죽었습니다.
                monthly[k] = ({"error": "no_trend_data"}, bi)
                print("   %-10s 검색량 없음 (트렌드 데이터 없음)" % k, file=sys.stderr)
            else:
                print("   %-10s 최고 %s" % (k, max(x["index"] for x in v)),
                      file=sys.stderr)
        time.sleep(0.4)
    if len(batches) > 1:
        print("\n주의: batch 가 %d개입니다. 서로 다른 batch 의 수치는 비교하지 마세요."
              % len(batches), file=sys.stderr)

    # 2) 키워드별 세그먼트 + 문서수
    cats = load_cats()
    dirty = False
    for kw in kws:
        print("\n[%s]" % kw, file=sys.stderr)
        data, bi = monthly[kw]
        it = {"monthly": data, "batch": bi}

        hit = cached_cat(cats, kw)
        if hit:
            cat, name, ngroup = hit
            print("   카테고리 (적어둔 값) %s" % (name or "없음"), file=sys.stderr)
        else:
            print("   카테고리 탐색", file=sys.stderr)
            cat, name, ngroup = find_cat(c, kw, s, e)
            cats[kw] = {"cat_id": cat, "name": name, "age_groups": ngroup,
                        "at": dt.date.today().isoformat()}
            dirty = True
        sparse = bool(cat) and ngroup < 3
        it["category"] = {"cat_id": cat, "name": name,
                          "age_groups": ngroup, "sparse": sparse}
        if cat:
            print("      채택 %s(%s)%s" % (name, cat,
                  " / 그룹 부족, 비중 신뢰불가" if sparse else ""), file=sys.stderr)
            for kind in ("device", "gender", "age"):
                r = segment(c, kind, cat, kw, s, e)
                if sparse and not (isinstance(r, dict) and "error" in r):
                    r = {"error": "sparse_data", "groups_found": r}
                it[kind] = r
                print("      %-7s %s" % (kind, r), file=sys.stderr)
                time.sleep(0.25)
        else:
            print("      쇼핑인사이트에 데이터 없음", file=sys.stderr)
            for kind in ("device", "gender", "age"):
                it[kind] = {"error": "category_not_found"}

        print("   문서수", file=sys.stderr)
        it["docs"] = doc_counts(c, kw)
        print("      %s" % it["docs"], file=sys.stderr)

        # 어떤 검색어를 합산했는지 남깁니다. 대시보드가 결과 카드에 그대로 씁니다.
        g = parse_group(GROUPARG[kw])[1]
        if len(g) > 1:
            it["group"] = g
        d = daily.get(kw)
        if d:
            it["days"] = d["days"]
            it["daily"] = d["daily"]
        out["keywords"][kw] = it
        time.sleep(0.3)

    if dirty:
        save_cats(cats)
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("\n저장 완료: " + OUT)


if __name__ == "__main__":
    main()
