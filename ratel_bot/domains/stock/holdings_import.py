"""증권사 앱 잔고 화면 사진 → 보유 종목 목록 → 승인 버튼으로 저장.

사진은 한 번만 Claude에게 보낸다. 바로 저장하지 않고 [합치기][전부 바꾸기][취소] 버튼을 띄운다.
읽은 숫자가 틀릴 수 있으니 사용자가 눈으로 확인한 뒤 저장하게 하려는 것이다.
"""
import base64
import json

from ...core import approval, config

# 사진에 붙인 말에 이 단어가 있으면 '보유 종목 사진'으로 본다
KEYWORDS = ("보유", "잔고", "포트폴리오", "보유종목")

SCHEMA = {
    "type": "object",
    "properties": {
        "is_holdings_screen": {"type": "boolean", "description": "주식 잔고·보유 종목 화면이 맞는지"},
        "holdings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "화면에 보이는 종목 이름"},
                    "symbol": {"type": "string", "description": "미국 종목은 티커(NVDA), 국내는 6자리 코드. 화면에 없으면 이름으로 아는 티커, 모르면 빈 문자열"},
                    "market": {"type": "string", "enum": ["US", "KR"]},
                    "quantity": {"type": "number", "description": "보유 수량 (소수점 주식 포함)"},
                    "avg_price": {"type": "number", "description": "1주당 평균 매입가 (현지 통화). 화면에 없으면 0"},
                    "currency": {"type": "string", "enum": ["USD", "KRW"]},
                    "cost_krw": {"type": "number", "description": "원화 '매입금액' 합계 (그 줄 전체). 화면에 없으면 0"},
                },
                "required": ["name", "symbol", "market", "quantity", "avg_price", "currency", "cost_krw"],
                "additionalProperties": False,
            },
        },
        "note": {"type": "string", "description": "잘려서 안 보이는 종목이 있거나 숫자가 흐린 경우 한 줄. 없으면 빈 문자열"},
    },
    "required": ["is_holdings_screen", "holdings", "note"],
    "additionalProperties": False,
}

PROMPT = """증권사 앱(예: 미래에셋 M-STOCK)의 잔고·보유 종목 화면이야. 종목마다 이름, 티커, 시장, 보유 수량, 평균 매입가를 읽어 줘.
- 줄마다 하나씩 그대로 읽어. 같은 종목이 계좌 유형(소수해외/해외주식 등) 때문에 두 줄이면 두 개로 따로 적어 (합치는 건 내가 해).
- '매입금액'(원화 총액)이 보이면 cost_krw에. '평균단가·매입단가'(1주당)가 보이면 avg_price에. 둘을 헷갈리지 마.
- 평가금액·평가손익·수익률·현재가는 필요 없어. 칸 제목(예: 위 칸 '평가금액', 아래 칸 '매입금액')을 보고 어느 숫자인지 판단해.
- 해외주식 화면에서 원화 환산 금액과 달러 금액이 같이 보이면 평균단가는 달러로.
- 화면에 없는 숫자는 지어내지 마. 평균단가가 안 보이면 0.
- 티커가 화면에 없으면 종목 이름으로 확실히 아는 경우만 채우고(엔비디아 → NVDA), 아니면 빈 문자열."""


def is_holdings_caption(caption: str | None) -> bool:
    text = (caption or "").replace(" ", "")
    return any(k in text for k in KEYWORDS)


async def extract(agent, image: bytes, media_type: str) -> dict:
    resp = await agent.client.messages.create(
        model=config.CAPTURE_MODEL or agent.model,
        max_tokens=3000,
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                         "data": base64.standard_b64encode(image).decode()}},
            {"type": "text", "text": PROMPT},
        ]}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("이 이미지는 분석할 수 없다고 해요.")
    return json.loads(next(b.text for b in resp.content if b.type == "text"))


def _fmt(h: dict) -> str:
    cur = "$" if h["currency"] == "USD" else "₩"
    parts = []
    if h.get("cost_krw"):
        parts.append(f"매입 ₩{h['cost_krw']:,.0f}")
    if h.get("avg_price"):
        parts.append(f"평단 {cur}{h['avg_price']:,.2f}")
    extra = " · " + " · ".join(parts) if parts else " · 매입가 모름"
    qty = f"{h['quantity']:.6f}".rstrip("0").rstrip(".")  # 소수점 주식은 6자리까지 그대로 (반올림하면 헷갈림)
    return f"- {h['name']} ({h['symbol'] or '티커 모름'}) {qty}주{extra}"


def merge_rows(rows: list[dict]) -> list[dict]:
    """같은 종목(소수점 계좌 + 일반 계좌 등)을 한 줄로: 수량·매입금액은 더하고, 평단은 수량 가중 평균."""
    merged: dict[str, dict] = {}
    for h in rows:
        cur = merged.get(h["symbol"])
        if not cur:
            merged[h["symbol"]] = dict(h)
            continue
        qty = cur["quantity"] + h["quantity"]
        if cur.get("avg_price") and h.get("avg_price"):
            cur["avg_price"] = (cur["avg_price"] * cur["quantity"] + h["avg_price"] * h["quantity"]) / qty
        else:
            cur["avg_price"] = None
        if cur.get("cost_krw") is not None and h.get("cost_krw") is not None:
            cur["cost_krw"] = cur["cost_krw"] + h["cost_krw"]
        else:
            cur["cost_krw"] = None
        cur["quantity"] = round(qty, 6)
        cur["merged_rows"] = cur.get("merged_rows", 1) + 1
    return list(merged.values())


def request_save(data: dict) -> tuple[str, dict | None]:
    """읽은 결과를 사람이 확인할 글 + 승인 요청. 저장할 게 없으면 (설명, None)."""
    if not data.get("is_holdings_screen"):
        return "잔고 화면이 아닌 것 같아요. 보유 종목이 보이는 화면을 보내 주세요.", None
    good = [h for h in data["holdings"] if h["symbol"] and h["quantity"] > 0]
    unknown = [h for h in data["holdings"] if not h["symbol"]]
    for h in good:
        h["symbol"] = h["symbol"].strip().upper()
        h["avg_price"] = h["avg_price"] or None
        h["cost_krw"] = h.get("cost_krw") or None
    good = merge_rows(good)
    lines = ["사진에서 읽은 보유 종목이에요. 숫자가 맞는지 확인해 주세요."] + [
        _fmt(h) + (f" (계좌 {h['merged_rows']}곳 합침)" if h.get("merged_rows") else "") for h in good]
    if unknown:
        lines.append("티커를 몰라서 뺀 종목: " + ", ".join(h["name"] for h in unknown) + " (말로 알려 주면 넣을게요)")
    if data.get("note"):
        lines.append(f"참고: {data['note']}")
    if not good:
        return "\n".join(lines + ["저장할 수 있는 종목이 없어요."]), None
    summary = f"보유 종목 {len(good)}개를 저장할까?\n" + "\n".join(_fmt(h) for h in good)
    payload = {"holdings": [{k: v for k, v in h.items() if k != "merged_rows"} for h in good]}
    req = approval.request("import_holdings", summary, [
        {"label": "➕ 기존 목록에 합치기", "payload": {**payload, "mode": "merge"}},
        {"label": "🔄 전부 이걸로 바꾸기", "payload": {**payload, "mode": "replace"}},
    ])
    return "\n".join(lines + ["", "스크롤해서 더 있으면 다음 사진은 '합치기'로 저장하면 돼요."]), req
