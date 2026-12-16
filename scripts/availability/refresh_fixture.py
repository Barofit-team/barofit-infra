#!/usr/bin/env python3
"""Rotate only the explicitly marked dedicated fixture's own refresh token."""
import argparse, base64, datetime, json, os, pathlib, urllib.request

p = argparse.ArgumentParser()
p.add_argument("--fixture", type=pathlib.Path, required=True)
p.add_argument("--account-pool", type=pathlib.Path, required=True)
a = p.parse_args()
f = json.loads(a.fixture.read_text())
users = json.loads(a.account_pool.read_text())
u = next(x for x in users if x["userId"] == f["userId"])
assert (
    f.get("testAccount")
    and f.get("createdByThisTest")
    and u.get("testAccount")
    and u.get("nickname", "").startswith("B6")
)
req = urllib.request.Request(
    "https://api.barofit.cloud/api/v1/auth/refresh",
    data=json.dumps({"refreshToken": u["refreshToken"]}).encode(),
    headers={"Content-Type": "application/json"},
)
with urllib.request.urlopen(req, timeout=20) as res:
    t = json.load(res)
for k in ("accessToken", "refreshToken"):
    u[k] = t[k]
    f[k] = t[k]
for path, obj in [(a.fixture, f), (a.account_pool, users)]:
    fd = os.open(path, os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(obj, out)
    os.chmod(path, 0o600)
payload = t["accessToken"].split(".")[1]
claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
assert claims["sub"] == f["userId"]
print(
    json.dumps(
        {
            "refreshed": True,
            "expiresUTC": datetime.datetime.fromtimestamp(
                claims["exp"], datetime.timezone.utc
            ).isoformat(),
            "tokensPrinted": False,
        }
    )
)
