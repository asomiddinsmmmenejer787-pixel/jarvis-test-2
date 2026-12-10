"""
facebook_webhook.py
-------------------
Meta (Facebook) webhook: yangi komment yoki Messenger xabari kelganda Jarvis darrov tekshiradi.
Webhook ixtiyoriy tezlatgich: u ishlamasa ham Jarvis har daqiqada o'zi tekshiradi (polling).

  GET  /webhooks/facebook   Meta tasdiqlash so'rovi (hub.verify_token == FACEBOOK_VERIFY_TOKEN)
  POST /webhooks/facebook   voqea; imzo (X-Hub-Signature-256, FACEBOOK_APP_SECRET) tekshiriladi

Xabar mazmuni bu yerda ishlatilmaydi va saqlanmaydi: faqat fon siklini uyg'otadi.
"""

import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

import facebook_api as fb
import facebook_page

log = logging.getLogger("facebook_webhook")
router = APIRouter()


@router.get("/webhooks/facebook")
async def verify(request: Request):
    q = request.query_params
    out = fb.check_verify_challenge(q.get("hub.mode"), q.get("hub.verify_token"), q.get("hub.challenge"))
    if out is None:
        return PlainTextResponse("forbidden", status_code=403)
    return PlainTextResponse(out)


@router.post("/webhooks/facebook")
async def receive(request: Request):
    raw = await request.body()
    if not fb.verify_signature(raw, request.headers.get("x-hub-signature-256")):
        return JSONResponse({"error": "bad signature"}, status_code=403)
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        return JSONResponse({"error": "bad json"}, status_code=400)
    if isinstance(data, dict) and data.get("object") == "page":
        facebook_page.wake.set()
    return {"ok": True}
