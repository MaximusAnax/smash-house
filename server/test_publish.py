#!/usr/bin/env python3
"""Tests for publish_export.py. Run: python3 test_publish.py
Uses a temporary folder and a small stand-in S3 server on 127.0.0.1; touches nothing real."""
import hashlib, json, os, re, subprocess, sys, tempfile, threading, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import publish_export as P

KEY1, KEY2 = "k" * 30 + "AAAA", "k" * 30 + "BBBB"
AK, SK = "test-access", "test-secret"
STORE, SEEN = {}, []            # objects held by the stand-in server; requests it received


class FakeS3(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def check(self, body=b""):
        """Recompute the signature from what arrived; reject the request if it does not match."""
        u = urllib.parse.urlparse(self.path)
        auth = self.headers.get("Authorization", "")
        signed = re.search(r"SignedHeaders=([^,]+)", auth).group(1).split(";")
        hdrs = {h: self.headers.get(h) for h in signed if h != "host"}
        want, _ = P.sign(self.command, self.headers["Host"], urllib.parse.unquote(u.path), dict(urllib.parse.parse_qsl(u.query)),
                         hdrs, hashlib.sha256(body).hexdigest(), AK, SK, "auto", self.headers["x-amz-date"])
        ok = want == auth and self.headers.get("x-amz-content-sha256") == hashlib.sha256(body).hexdigest()
        SEEN.append((self.command, u.path, ok))
        if not ok:
            self.send_response(403); self.end_headers()
        return ok, u

    def do_PUT(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        ok, u = self.check(body)
        if ok:
            STORE[u.path.split("/", 2)[2]] = (body, self.headers.get("Content-Type"), self.headers.get("Cache-Control"))
            self.send_response(200); self.end_headers()

    def do_DELETE(self):
        ok, u = self.check()
        if ok:
            STORE.pop(u.path.split("/", 2)[2], None)
            self.send_response(204); self.end_headers()

    def do_GET(self):
        ok, u = self.check()
        if ok:
            prefix = dict(urllib.parse.parse_qsl(u.query)).get("prefix", "")
            xml = '<?xml version="1.0"?><ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><IsTruncated>false</IsTruncated>' + \
                  "".join(f"<Contents><Key>{k}</Key></Contents>" for k in sorted(STORE) if k.startswith(prefix)) + "</ListBucketResult>"
            data = xml.encode()
            self.send_response(200); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)


def write(root, key, name, text):
    os.makedirs(os.path.join(root, key), exist_ok=True)
    with open(os.path.join(root, key, name), "w") as f:
        f.write(text)


def run(env, *args):
    e = dict(os.environ, **env)
    return subprocess.run([sys.executable, os.path.join(HERE, "publish_export.py"), *args], env=e, capture_output=True, text=True)


def main():
    fails = []

    def check(name, cond):
        print(("ok   " if cond else "FAIL ") + name)
        if not cond:
            fails.append(name)

    check("signing matches Amazon's examples", P.selftest() == 0)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeS3)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as tmp:
        src = os.path.join(tmp, "data", "export", "public"); state = os.path.join(tmp, "job"); os.makedirs(state)
        write(src, KEY1, "state.json", '{"v":1}'); write(src, KEY1, "recap-week.txt", "week"); write(src, KEY1, "recap-month.txt", "month")
        write(src, KEY1, "notes.txt", "must not be published"); write(src, KEY1, "log.json", "must not be published")
        env = {"DEST": "s3", "S3_ENDPOINT": f"http://127.0.0.1:{srv.server_port}", "S3_BUCKET": "bkt", "S3_ACCESS_KEY_ID": AK,
               "S3_SECRET_ACCESS_KEY": SK, "PUBLISH_SOURCE": src, "PUBLISH_STATE": state, "PUBLISH_PREFIX": "smash"}

        STORE["smash/oldkeyoldkeyoldkeyoldkeyoldkey/state.json"] = (b"stale", "", "")     # left over from a rotated key
        STORE["other/keep.txt"] = (b"not ours", "", "")                                   # outside the prefix: must survive
        r = run(env, "--check")
        check("--check changes nothing", "would upload" in r.stdout and len(STORE) == 2)
        r = run(env, "--once")
        check("first publish exits 0", r.returncode == 0)
        check("uploads exactly the three allowed files", sorted(k for k in STORE if KEY1 in k) == [f"smash/{KEY1}/{n}" for n in ("recap-month.txt", "recap-week.txt", "state.json")])
        check("content, type and cache header are right", STORE.get(f"smash/{KEY1}/state.json") == (b'{"v":1}', "application/json; charset=utf-8", "public, max-age=10"))
        check("deletes a stale folder under the prefix", not any("oldkey" in k for k in STORE))
        check("leaves objects outside the prefix alone", "other/keep.txt" in STORE)
        check("every request carried a valid signature", all(ok for _, _, ok in SEEN))
        check("the key never appears in output or log", KEY1 not in r.stdout + r.stderr and KEY1 not in open(os.path.join(state, "publish.log")).read())

        n = len(SEEN); r = run({**env, "PUBLISH_STATE": state}, "--check")
        check("nothing to publish when nothing changed", "nothing to publish" in r.stdout and len(SEEN) == n)

        write(src, KEY1, "state.json", '{"v":2}'); n = len(SEEN)
        P_env = dict(env)
        job_out = subprocess.run([sys.executable, "-c", "import publish_export as P; j=P.Job(); print(j.run())"], cwd=HERE, env=dict(os.environ, **P_env), capture_output=True, text=True)
        puts = [s for s in SEEN[n:] if s[0] == "PUT"]
        check("a change uploads only the changed file", job_out.stdout.strip().endswith("1") and len(puts) == 1 and STORE[f"smash/{KEY1}/state.json"][0] == b'{"v":2}')

        # key rotation: the server now writes under a new key folder
        import shutil
        shutil.rmtree(os.path.join(src, KEY1)); write(src, KEY2, "state.json", '{"v":3}')
        r = run(env, "--once")
        check("rotating the key removes the old folder from the host", not any(KEY1 in k for k in STORE) and f"smash/{KEY2}/state.json" in STORE)

        # refusals
        r = run({**env, "PUBLISH_SOURCE": os.path.join(tmp, "data", "export", "private")}, "--once")
        check("refuses the private export folder", r.returncode != 0 and len([k for k in STORE if "private" in k]) == 0)
        os.makedirs(os.path.join(src, "short")); r = run(env, "--once")
        check("refuses a folder that is not a key folder", r.returncode != 0)
        os.rmdir(os.path.join(src, "short"))
        r = run({**env, "S3_SECRET_ACCESS_KEY": "wrong"}, "--once")
        write(src, KEY2, "state.json", '{"v":4}'); r = run({**env, "S3_SECRET_ACCESS_KEY": "wrong"}, "--once")
        check("a rejected credential fails cleanly and leaves the host as it was", r.returncode == 1 and STORE[f"smash/{KEY2}/state.json"][0] == b'{"v":3}' and "wrong" not in r.stdout + r.stderr)
        r = run(env, "--once")
        check("the next good run catches up", STORE[f"smash/{KEY2}/state.json"][0] == b'{"v":4}')

        # an untrusted or empty source
        secret = os.path.join(tmp, "secret.txt")
        with open(secret, "w") as f:
            f.write("only the publishing account may read this")
        os.rename(os.path.join(src, KEY2, "state.json"), os.path.join(src, KEY2, "state.keep"))
        os.symlink(secret, os.path.join(src, KEY2, "state.json")); r = run(env, "--once")
        check("refuses a board file that is a link", r.returncode != 0 and STORE[f"smash/{KEY2}/state.json"][0] == b'{"v":4}')
        os.remove(os.path.join(src, KEY2, "state.json")); os.rename(os.path.join(src, KEY2, "state.keep"), os.path.join(src, KEY2, "state.json"))
        os.rename(os.path.join(src, KEY2), os.path.join(tmp, "aside")); r = run(env, "--once")
        check("an empty source leaves the host as it is", r.returncode == 0 and STORE[f"smash/{KEY2}/state.json"][0] == b'{"v":4}')
        os.rename(os.path.join(tmp, "aside"), os.path.join(src, KEY2))
        r = run({**env, "PUBLISH_PREFIX": "/"}, "--once")
        check("refuses an empty prefix", r.returncode != 0 and "other/keep.txt" in STORE)

        # folder destination
        out = os.path.join(tmp, "site"); st2 = os.path.join(tmp, "job2"); os.makedirs(st2)
        r = run({"DEST": f"dir:{out}", "PUBLISH_SOURCE": src, "PUBLISH_STATE": st2}, "--once")
        check("folder destination works", open(os.path.join(out, "smash", KEY2, "state.json")).read() == '{"v":4}')
    srv.shutdown()
    print("\n%d failed" % len(fails) if fails else "\nall passed")
    return 1 if fails else 0


import unittest


class PublishTest(unittest.TestCase):
    """So `python3 -m unittest` in this folder runs these checks with the rest."""

    def test_all_publish_checks_pass(self):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main()
        self.assertEqual(code, 0, out.getvalue())


if __name__ == "__main__":
    sys.exit(main())
