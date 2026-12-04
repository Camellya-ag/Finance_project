"""103101 双 Token 冒烟：login Cookie + refresh + 业务 access。在 student_system-master 根目录执行。"""
from __future__ import annotations

import base64
import http.cookiejar
import json
import os
import sys
import unittest
import urllib.error
import urllib.request

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

BASE = "http://127.0.0.1:8000/api/v1"


def build_opener():
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar)), jar


def api_call(opener, method: str, url: str, data=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, body, headers=h, method=method)
    try:
        with opener.open(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read()), resp.headers
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"message": raw.decode(errors="replace")}
        return e.code, payload, e.headers


def login(opener) -> str:
    st, pk, _ = api_call(opener, "GET", f"{BASE}/auth/public-key")
    if st != 200 or pk.get("code", 500) >= 400:
        raise SystemExit(f"public-key failed: {st} {pk}")
    pem = pk["data"]["public_key"]
    pub = serialization.load_pem_public_key(pem.encode())
    cipher = pub.encrypt(
        b"12345678",
        padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    st, body, headers = api_call(
        opener,
        "POST",
        f"{BASE}/auth/login",
        {"username": "admin", "password": base64.b64encode(cipher).decode()},
    )
    if st != 200 or body.get("code", 500) >= 400:
        raise SystemExit(f"login failed: {st} {body}")
    access = body["data"].get("access_token")
    if not access:
        raise SystemExit(f"login missing access_token: {body}")
    set_cookie = headers.get("Set-Cookie") or headers.get("set-cookie") or ""
    if "refresh_token" not in set_cookie.lower():
        raise SystemExit(f"login missing refresh_token Set-Cookie: {set_cookie!r}")
    return access


def main() -> int:
    opener, jar = build_opener()
    access = login(opener)
    auth = {"Authorization": f"Bearer {access}"}
    st, me, _ = api_call(opener, "GET", f"{BASE}/users/me", headers=auth)
    if st != 200 or me.get("code", 500) >= 400:
        print(f"FAIL /users/me with access: HTTP {st} {me}")
        return 1
    print("PASS login + access_token + /users/me")

    st, refreshed, _ = api_call(opener, "POST", f"{BASE}/auth/refresh", data={})
    if st != 200 or refreshed.get("code", 500) >= 400:
        print(f"FAIL /auth/refresh: HTTP {st} {refreshed}")
        return 1
    access2 = refreshed["data"].get("access_token")
    if not access2:
        print(f"FAIL refresh missing access_token: {refreshed}")
        return 1
    print("PASS /auth/refresh")

    st, me2, _ = api_call(opener, "GET", f"{BASE}/users/me", headers={"Authorization": f"Bearer {access2}"})
    if st != 200 or me2.get("code", 500) >= 400:
        print(f"FAIL /users/me after refresh: HTTP {st} {me2}")
        return 1
    print("PASS refreshed access on /users/me")

    st, logout_body, _ = api_call(opener, "POST", f"{BASE}/auth/logout", data={})
    if st != 200 or logout_body.get("code", 500) >= 400:
        print(f"FAIL /auth/logout: HTTP {st} {logout_body}")
        return 1
    st, after_logout, _ = api_call(opener, "POST", f"{BASE}/auth/refresh", data={})
    if st == 200 and after_logout.get("code", 500) < 400:
        print(f"FAIL refresh should fail after logout: {after_logout}")
        return 1
    print("PASS logout clears refresh cookie")
    print(f"cookie jar size after logout: {len(list(jar))}")
    return 0


class DualTokenAuthSmokeTests(unittest.TestCase):
    @unittest.skipUnless(
        os.getenv("RUN_DUAL_TOKEN_SMOKE") == "1",
        "需要本机已启动后端 127.0.0.1:8000，并设置环境变量 RUN_DUAL_TOKEN_SMOKE=1",
    )
    def test_dual_token_flow(self) -> None:
        self.assertEqual(main(), 0)


if __name__ == "__main__":
    sys.exit(main())
