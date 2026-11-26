"""매일 밤 수집 순서: ① 목록 수집 → ② 새 항목 관심도 평가 (Haiku, 25개씩) → ③ 관심도 높은 것만 상세 페이지로 지원 자격 확인.
③에서 '지원 불가'가 확실한 것은 status=ineligible로 바꿔 추천에서 뺀다. 애매하면 남기고 '자격 확인 필요'로 표시.
"""
import asyncio
import logging
import time as _time

from ..core import config, storage
from ..domains.scout import rank
from . import contests

log = logging.getLogger(__name__)

MAX_DETAILS_PER_NIGHT = 25   # 상세 페이지는 하룻밤 이만큼만 (사이트 부담 줄이기)


async def run_nightly(client, sleep=_time.sleep) -> dict:
    items, errors = await asyncio.to_thread(contests.collect, None, sleep)
    new = storage.add_opportunities(items)

    scored = 0
    pending = storage.unscored_opportunities()
    for i in range(0, len(pending), rank.BATCH):
        batch = pending[i:i + rank.BATCH]
        try:
            result = await rank.score_batch(client, batch)
        except Exception:
            log.exception("관심도 평가 실패 (다음 밤에 다시)")
            break
        for opp_id, r in result.items():
            storage.score_opportunity(opp_id, r["score"], r["interest"], r["reason"])
            scored += 1

    checked = ineligible = 0
    for n, opp in enumerate(storage.unchecked_eligibility(config.SCOUT_MIN_SCORE, MAX_DETAILS_PER_NIGHT)):
        if n:
            await asyncio.to_thread(sleep, contests.REQUEST_GAP_SEC)
        try:
            detail = await asyncio.to_thread(contests.fetch_detail, opp)
            verdict = await rank.check_eligibility(client, opp, detail)
        except Exception as e:
            log.warning("자격 확인 실패 %s: %s", opp["title"], e)
            continue
        storage.set_eligibility(opp["id"], verdict["eligible"], verdict["note"])
        checked += 1
        ineligible += verdict["eligible"] == "no"

    summary = {"collected": len(items), "new": len(new), "scored": scored, "checked": checked,
               "ineligible": ineligible, "errors": errors}
    log.info("공모전 수집: %s", summary)
    return summary
