"""stock 분야 (읽기 전용, 자동 매매 없음): 보유 종목·시세·뉴스·시황.

보유 종목은 로컬 DB에만 있다. 넣는 방법: 증권사 앱 잔고 화면을 '보유종목'이라고 적어 사진으로 보내기
(holdings_import.py → 승인 버튼), 또는 대화로 "엔비디아 5주 더 샀어".
"""
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

import holidays

from ...core import approval, config, storage
from . import finnhub, fx

NY = ZoneInfo("America/New_York")

DESCRIPTION = "주식, 내 보유 종목·수익률, 종목 시세, 종목 뉴스, 미국 증시 시황, 샀다·팔았다 기록"

PROMPT = """주식 (읽기 전용, 매매는 못 함):
- "내 주식 어때?"는 portfolio로 보유 종목 시세와 손익을 보고 답해. 크게 움직인 종목 먼저, 전체 손익 한 줄.
  손익은 원화(profit_krw, 증권사 앱과 같은 기준)가 있으면 원화로 말해. 환율 차이로 앱과 조금 다를 수 있어.
- 시황은 market_overview, 종목 소식은 stock_news. 뉴스 제목만 나열하지 말고 무슨 일인지 한국어로 한두 줄씩 풀어 줘.
- 왜 올랐/내렸는지는 뉴스에 근거가 있을 때만 말하고, 없으면 "뚜렷한 뉴스는 안 보여"라고 해. 추측은 추측이라고 밝혀.
- "○○ 5주 더 샀어(140달러에)", "○○ 3주 팔았어"는 record_trade로 기록해 (계산은 도구가 함, 직접 계산하지 마).
  가격을 말 안 했으면 price_usd 없이 부르면 지금 시세로 기록돼. 그렇게 했다고 알려 줘. 다 팔았으면 수량을 전부 넣으면 목록에서 빠져.
- 수량을 잘못 저장해서 고쳐 달라는 말이면 update_holding (전체 수량을 그대로 덮어씀). 기록 후 바뀐 수량을 한 줄로 확인해 줘.
- 종목은 미국 티커로 다뤄 (엔비디아 → NVDA). 애매하면 물어봐.
- 투자 판단(사라·팔라)은 단정하지 말고, 근거와 위험을 같이 말해. 사용자가 비판적인 의견을 원하면 솔직하게.
- 미국 증시는 한국 시간 밤 11:30(서머타임 10:30)~아침 6:00(5:00)에 열려. 지금 장이 닫혀 있으면 시세는 마지막 거래일 기준이라고 말해.
- 국내 종목(market KR)은 아직 시세를 못 봐. 보유 기록만 있어."""

ERRORS = (finnhub.StockNotConfigured, finnhub.StockError)  # fx 오류도 StockError


# ---------- 미국장 시간 ----------

@lru_cache(maxsize=8)
def _nyse_holidays(year: int):
    return holidays.financial_holidays("NYSE", years=year)


def ny_now(now: datetime | None = None) -> datetime:
    return (now or datetime.now(config.TIMEZONE)).astimezone(NY)


def us_market_open(now: datetime | None = None) -> bool:
    """정규장 09:30~16:00 (뉴욕), 주말·휴장일 제외. 조기 폐장일은 16:00으로 본다 (알림이 조금 더 갈 뿐)."""
    t = ny_now(now)
    if t.weekday() >= 5 or t.date() in _nyse_holidays(t.year):
        return False
    return time(9, 30) <= t.time() < time(16, 0)


def market_state(now: datetime | None = None) -> str:
    t = ny_now(now)
    if us_market_open(now):
        return "정규장 열림"
    if t.weekday() >= 5:
        return "주말 휴장"
    if t.date() in _nyse_holidays(t.year):
        return f"휴장일 ({_nyse_holidays(t.year).get(t.date())})"
    return "장 마감" if t.time() >= time(16, 0) else "개장 전"


# ---------- 조회 ----------

def _profit(h: dict, price_usd: float, fx: float | None) -> dict:
    """원화 매입금액이 있으면 원화 손익(앱 화면과 같은 기준), 없고 달러 평단만 있으면 달러 손익."""
    value_usd = price_usd * h["quantity"]
    out = {"value_usd": round(value_usd, 2)}
    if h.get("cost_krw") and fx:
        value_krw = value_usd * fx
        out.update(value_krw=round(value_krw), cost_krw=round(h["cost_krw"]),
                   profit_krw=round(value_krw - h["cost_krw"]),
                   profit_pct=round((value_krw / h["cost_krw"] - 1) * 100, 2))
    elif h.get("avg_price"):
        cost = h["avg_price"] * h["quantity"]
        out.update(profit_usd=round(value_usd - cost, 2), profit_pct=round((value_usd / cost - 1) * 100, 2))
    return out


def _fx_or_none() -> float | None:
    try:
        return fx.usd_krw()
    except finnhub.StockError:
        return None


def portfolio() -> dict:
    holds = storage.list_holdings()
    if not holds:
        return {"error": "저장된 보유 종목이 없어요.",
                "hint": "증권사 앱 잔고 화면을 캡처해서 '보유종목'이라고 적어 보내 달라고 하거나, 종목·수량·평단을 말해 달라고 해."}
    rate = _fx_or_none() if any(h.get("cost_krw") for h in holds) else None
    rows, errors = [], []
    cost_krw = value_krw = 0.0
    for h in holds:
        row = {k: h[k] for k in ("symbol", "name", "market", "quantity", "avg_price")}
        if h["market"] != "US":
            row["note"] = "국내 종목은 아직 시세를 못 봐요"
            rows.append(row)
            continue
        try:
            q = finnhub.quote(h["symbol"])
        except finnhub.StockError as e:
            errors.append(str(e))
            rows.append(row)
            continue
        row.update(price=q["price"], day_pct=q["pct"], day_change=q["change"], **_profit(h, q["price"], rate))
        if "profit_krw" in row:
            cost_krw += row["cost_krw"]
            value_krw += row["value_krw"]
        rows.append(row)
    rows.sort(key=lambda r: abs(r.get("day_pct") or 0), reverse=True)
    out = {"market_state": market_state(), "holdings": rows}
    if cost_krw:
        out["total"] = {"currency": "KRW", "cost": round(cost_krw), "value": round(value_krw),
                        "profit": round(value_krw - cost_krw), "profit_pct": round((value_krw / cost_krw - 1) * 100, 2),
                        "usd_krw": rate, "note": "환율은 유럽중앙은행 기준이라 증권사 앱과 조금 다를 수 있어요"}
    if errors:
        out["errors"] = errors
    return out


def stock_quote(symbols: list[str]) -> dict:
    out, errors = [], []
    for s in symbols[:10]:
        try:
            out.append(finnhub.quote(s))
        except finnhub.StockError as e:
            errors.append(str(e))
    return {"market_state": market_state(), "quotes": out, **({"errors": errors} if errors else {})}


def stock_news(symbol: str, days: int = 3) -> dict:
    today = ny_now().date()
    return {"symbol": symbol.upper(),
            "news": finnhub.company_news(symbol, today - timedelta(days=max(1, days)), today, limit=6)}


def market_overview() -> dict:
    idx = stock_quote(config.STOCK_INDEX_SYMBOLS)
    return {
        "market_state": idx["market_state"],
        "index_etfs": idx["quotes"],
        "note": "SPY=S&P500, QQQ=나스닥100, DIA=다우, SOXX=반도체 지수를 따라가는 ETF",
        "news": finnhub.market_news(limit=8),
        **({"errors": idx["errors"]} if idx.get("errors") else {}),
    }


# ---------- 기록 ----------

def update_holding(symbol: str, quantity: float, avg_price: float | None = None, name: str | None = None) -> dict:
    existing = {h["symbol"]: h for h in storage.list_holdings()}.get(symbol.strip().upper())
    return storage.upsert_holding(symbol, name or (existing or {}).get("name") or symbol.upper(), float(quantity),
                                  float(avg_price) if avg_price else None)


def record_trade(symbol: str, side: str, quantity: float, price_usd: float | None = None,
                 name: str | None = None) -> dict:
    """샀다·팔았다 기록. 계산은 코드가: 사면 원화 매입금액에 (수량×가격×오늘 환율)을 더하고,
    팔면 매입금액을 판 비율만큼 줄인다 (평균단가 방식). 가격을 안 주면 지금 시세로."""
    symbol = symbol.strip().upper()
    quantity = float(quantity)
    if quantity <= 0:
        return {"error": "수량은 0보다 커야 해요."}
    h = {x["symbol"]: x for x in storage.list_holdings()}.get(symbol)
    if side == "sell":
        if not h:
            return {"error": f"'{symbol}'은 보유 종목에 없어요."}
        if quantity >= h["quantity"] - 1e-9:
            storage.remove_holding(symbol)
            return {"result": f"{h['name']} 전부 판 걸로 기록했어요 (보유 목록에서 뺌)."}
        left = h["quantity"] - quantity
        cost = h["cost_krw"] * left / h["quantity"] if h.get("cost_krw") else None
        new = storage.upsert_holding(symbol, h["name"], round(left, 6), h.get("avg_price"), h["market"], h["currency"], cost)
        return {"result": "매도 기록", "holding": new}
    if side != "buy":
        return {"error": "side는 buy 또는 sell이에요."}
    price = float(price_usd) if price_usd else finnhub.quote(symbol)["price"]
    total = (h["quantity"] if h else 0) + quantity
    avg = None
    if h and h.get("avg_price"):
        avg = (h["avg_price"] * h["quantity"] + price * quantity) / total
    elif not h:
        avg = price
    cost = None
    if not h or h.get("cost_krw"):
        cost = (h["cost_krw"] if h else 0) + price * quantity * fx.usd_krw()
    new = storage.upsert_holding(symbol, name or (h or {}).get("name") or symbol, round(total, 6), avg,
                                 "US", "USD", round(cost) if cost else None)
    return {"result": "매수 기록", "price_used_usd": price, "price_source": "말한 가격" if price_usd else "지금 시세",
            "holding": new}


def remove_holding(symbol: str) -> dict:
    return storage.remove_holding(symbol) or {"error": f"'{symbol}'은 보유 종목에 없어요."}


# ---------- 사진에서 읽은 보유 종목 저장 (승인 버튼) ----------

def _apply_import(p: dict) -> str:
    if p["mode"] == "replace":
        storage.clear_holdings()
    for h in p["holdings"]:
        storage.upsert_holding(h["symbol"], h["name"], h["quantity"], h.get("avg_price"),
                               h.get("market", "US"), h.get("currency", "USD"), h.get("cost_krw"))
    total = len(storage.list_holdings())
    verb = "새로 저장" if p["mode"] == "replace" else "합쳐서 저장"
    return f"💼 {len(p['holdings'])}종목을 {verb}했어요. 지금 보유 종목 {total}개."


approval.register("import_holdings", _apply_import)


TOOLS = [
    {
        "name": "portfolio",
        "description": "내 보유 종목 전체: 현재가, 오늘 등락률, 평가금액, 평단 대비 손익. 크게 움직인 순.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "stock_quote",
        "description": "미국 종목 시세 (보유하지 않은 종목도). 티커로.",
        "input_schema": {
            "type": "object",
            "properties": {"symbols": {"type": "array", "items": {"type": "string"}, "description": "예: ['NVDA', 'TSLA']"}},
            "required": ["symbols"],
        },
    },
    {
        "name": "stock_news",
        "description": "종목 관련 최근 뉴스 (영문 제목·요약·출처·링크).",
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "days": {"type": "integer", "description": "최근 며칠 (기본 3)"},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "market_overview",
        "description": "미국 증시 시황: 주요 지수 ETF 등락 + 시장 전체 주요 뉴스.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "record_trade",
        "description": "샀다·팔았다를 보유 기록에 반영한다 (매입금액·평단은 도구가 계산). 실제 매매는 하지 않는다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "미국 티커, 예: NVDA"},
                "side": {"type": "string", "enum": ["buy", "sell"]},
                "quantity": {"type": "number", "description": "이번에 사고판 수량"},
                "price_usd": {"type": "number", "description": "체결 가격(달러). 모르면 생략 → 지금 시세"},
                "name": {"type": "string", "description": "새 종목이면 표시 이름, 예: 엔비디아"},
            },
            "required": ["symbol", "side", "quantity"],
        },
    },
    {
        "name": "update_holding",
        "description": "보유 기록의 전체 수량(과 평단)을 직접 덮어쓴다. 잘못 저장된 걸 고칠 때만. 실제 매매는 하지 않는다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "미국 티커, 예: NVDA"},
                "quantity": {"type": "number", "description": "거래 후 전체 보유 수량"},
                "avg_price": {"type": "number", "description": "거래 후 평균 매입가 (달러). 모르면 생략"},
                "name": {"type": "string", "description": "표시 이름, 예: 엔비디아"},
            },
            "required": ["symbol", "quantity"],
        },
    },
    {
        "name": "remove_holding",
        "description": "다 판 종목을 보유 기록에서 지운다. 실제 매매는 하지 않는다.",
        "input_schema": {"type": "object", "properties": {"symbol": {"type": "string"}}, "required": ["symbol"]},
    },
]

HANDLERS = {
    "portfolio": lambda a: portfolio(),
    "stock_quote": lambda a: stock_quote(list(a["symbols"])),
    "stock_news": lambda a: stock_news(a["symbol"], int(a.get("days", 3))),
    "market_overview": lambda a: market_overview(),
    "record_trade": lambda a: record_trade(a["symbol"], a["side"], a["quantity"], a.get("price_usd"), a.get("name")),
    "update_holding": lambda a: update_holding(a["symbol"], a["quantity"], a.get("avg_price"), a.get("name")),
    "remove_holding": lambda a: remove_holding(a["symbol"]),
}
