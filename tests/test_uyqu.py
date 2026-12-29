"""Uyqu rejimi: JARVIS_UYQU=1 bo'lsa tashqi so'rov ketmaydi va sikllar ishga tushmaydi."""
import asyncio
import types

import pytest
import requests

import config
import facebook_api
import instagram_api
import youtube_api


@pytest.mark.parametrize("call,err", [
    (lambda: instagram_api._request("GET", "me"), instagram_api.InstagramError),
    (lambda: youtube_api._request("GET", "videos", "videos.list"), youtube_api.YouTubeError),
    (lambda: facebook_api._request("GET", "me"), facebook_api.FacebookError),
])
def test_sorov_ketmaydi(monkeypatch, call, err):
    def boom(*a, **k):
        raise AssertionError("tarmoqqa chiqdi")
    monkeypatch.setattr(config, "UYQU", True)
    monkeypatch.setattr(requests, "request", boom)
    monkeypatch.setattr(requests, "get", boom)
    monkeypatch.setattr(requests, "post", boom)
    with pytest.raises(err, match="uyqu"):
        call()
