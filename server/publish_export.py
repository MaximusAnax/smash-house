#!/usr/bin/env python3
"""Publish the leaderboard's public export to a static host.

The leaderboard server writes plain files and holds no credential. This job, run from a DIFFERENT
account, copies what changed in  <DATA_DIR>/export/public/  to the host the page reads from:

    <source>/<EXPORT_KEY>/state.json        ->  <prefix>/<EXPORT_KEY>/state.json
    <source>/<EXPORT_KEY>/recap-week.txt    ->  <prefix>/<EXPORT_KEY>/recap-week.txt
    <source>/<EXPORT_KEY>/recap-month.txt   ->  <prefix>/<EXPORT_KEY>/recap-month.txt

The folder named by EXPORT_KEY is what keeps the address unguessable, so the host must not list
directories and this job never prints the key. Anything else under the prefix on the host (for
example the folder of an old key) is deleted, so rotating the key really cuts the old link off.

Destination, chosen with DEST:
    DEST=s3            any S3-compatible bucket (Cloudflare R2, Backblaze B2, AWS S3). Needs, in the
                       environment only, never in a file:
                         S3_ENDPOINT            e.g. https://<account>.r2.cloudflarestorage.com
                         S3_BUCKET
                         S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY
                         S3_REGION              default "auto" (right for R2)
    DEST=dir:/path     copy into a local folder (testing, or a host that syncs a folder itself)

Other settings (environment):
    PUBLISH_SOURCE     the export/public folder (required)
    PUBLISH_PREFIX     folder on the host, default "smash"
    PUBLISH_STATE      where this job keeps its own state and log, default: next to this script
    PUBLISH_MAX_AGE    seconds a browser may reuse a board file, default 10

Usage:
    python3 publish_export.py --once          publish what changed, then exit (0 = fine, 1 = failed)
    python3 publish_export.py --watch 5       keep running, check every 5 seconds
    python3 publish_export.py --check         show what would be published, change nothing
    python3 publish_export.py --selftest      check the request-signing code against Amazon's published example

Standard library only.
"""
import datetime, hashlib, hmac, json, os, re, shutil, sys, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

ALLOWED = re.compile(r"^(state\.json|recap-(week|month)\.txt)$")     # nothing else is ever published
TYPES = {".json": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8"}
MIN_KEY_LEN = 24
MAX_FILE = 20 * 1024 * 1024      # a board file is a few hundred kilobytes at most
EMPTY_SHA = hashlib.sha256(b"").hexdigest()


def env(name, default=None, required=False):
    v = os.environ.get(name, default)
    if required and not v:
        sys.exit(f"publish: {name} is not set")
    return v


def mask(path):
    """Never write the key folder's name to a log: show its first 4 characters only."""
    parts = path.split("/")
    return "/".join((p[:4] + "…" if len(p) >= MIN_KEY_LEN else p) for p in parts)


# ---------------------------------------------------------------- what to publish

def collect(source):
    """{relative path: bytes} for every publishable file. Refuses anything that looks wrong."""
    source = os.path.abspath(source)
    # Only the folder itself is checked: on macOS /tmp and /var live under /private, so a
    # "private" anywhere in the path is not a sign of the private export.
    if os.path.basename(source) != "public" or os.path.basename(os.path.dirname(source)) != "export":
        sys.exit("publish: PUBLISH_SOURCE must be the export/public folder")
    if not os.path.isdir(source):
        sys.exit("publish: source folder not found")
    out = {}
    for key in sorted(os.listdir(source)):
        folder = os.path.join(source, key)
        if key.startswith(".") or not os.path.isdir(folder):
            continue
        # The source is written by the public server's account, which this job trusts less than
        # itself. A link there could point at a file only this account can read, so links are refused.
        if os.path.islink(folder):
            sys.exit("publish: a folder in the source is a link; refusing to publish")
        if len(key) < MIN_KEY_LEN or not re.fullmatch(r"[A-Za-z0-9_\-]+", key):
            sys.exit("publish: a folder in the source is not a valid key folder; refusing to publish")
        for name in sorted(os.listdir(folder)):
            if ALLOWED.match(name):
                path = os.path.join(folder, name)
                if os.path.islink(path) or not os.path.isfile(path):
                    sys.exit("publish: a file in the source is a link or not a plain file; refusing to publish")
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
                with os.fdopen(fd, "rb") as f:
                    data = f.read(MAX_FILE + 1)
                if len(data) > MAX_FILE:
                    sys.exit("publish: a file in the source is far too large; refusing to publish")
                out[f"{key}/{name}"] = data
    return out


# ---------------------------------------------------------------- S3-compatible destination

def _hmac(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sign(method, host, path, query, headers, payload_hash, access_key, secret_key, region, amzdate, service="s3"):
    """AWS Signature Version 4. Returns (Authorization header value, signature)."""
    canonical_query = "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}" for k, v in sorted(query.items()))
    hdrs = {k.lower(): " ".join(str(v).split()) for k, v in headers.items()}
    hdrs["host"] = host
    signed = ";".join(sorted(hdrs))
    canonical = "\n".join([method, urllib.parse.quote(path, safe="/-_.~"), canonical_query,
                           "".join(f"{k}:{hdrs[k]}\n" for k in sorted(hdrs)), signed, payload_hash])
    date = amzdate[:8]
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amzdate, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _hmac(_hmac(_hmac(_hmac(("AWS4" + secret_key).encode(), date), region), service), "aws4_request")
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={signature}", signature


class S3:
    def __init__(self):
        self.endpoint = env("S3_ENDPOINT", required=True).rstrip("/")
        self.bucket = env("S3_BUCKET", required=True)
        self.ak = env("S3_ACCESS_KEY_ID", required=True)
        self.sk = env("S3_SECRET_ACCESS_KEY", required=True)
        self.region = env("S3_REGION", "auto")
        u = urllib.parse.urlparse(self.endpoint)
        if u.scheme != "https" and u.hostname not in ("127.0.0.1", "localhost"):
            sys.exit("publish: S3_ENDPOINT must be https")
        self.host = u.netloc

    def call(self, method, key="", query=None, body=b"", headers=None):
        query = query or {}
        path = f"/{self.bucket}" + (f"/{key}" if key else "")
        payload_hash = hashlib.sha256(body).hexdigest()
        h = dict(headers or {})
        h["x-amz-content-sha256"] = payload_hash
        h["x-amz-date"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        h["Authorization"], _ = sign(method, self.host, path, query, h, payload_hash, self.ak, self.sk, self.region, h["x-amz-date"])
        url = self.endpoint + urllib.parse.quote(path, safe="/-_.~") + ("?" + urllib.parse.urlencode(sorted(query.items())) if query else "")
        req = urllib.request.Request(url, data=body if method in ("PUT", "POST") else None, method=method, headers=h)
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()

    def listing(self, prefix):
        keys, token = [], None
        while True:
            q = {"list-type": "2", "prefix": prefix}
            if token:
                q["continuation-token"] = token
            root = ET.fromstring(self.call("GET", query=q))
            ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
            keys += [c.findtext(f"{ns}Key") for c in root.findall(f"{ns}Contents")]
            if root.findtext(f"{ns}IsTruncated") != "true":
                return keys
            token = root.findtext(f"{ns}NextContinuationToken")

    def put(self, key, data, ctype, max_age):
        self.call("PUT", key, body=data, headers={"Content-Type": ctype, "Cache-Control": f"public, max-age={max_age}"})

    def delete(self, key):
        self.call("DELETE", key)


class Folder:
    """Local folder destination: used for testing, or for a host that syncs a folder by itself."""
    def __init__(self, root):
        self.root = os.path.abspath(root)

    def listing(self, prefix):
        out = []
        base = os.path.join(self.root, prefix)
        for d, _, files in os.walk(base):
            out += [os.path.relpath(os.path.join(d, f), self.root).replace(os.sep, "/") for f in files]
        return out

    def put(self, key, data, ctype, max_age):
        p = os.path.join(self.root, key)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, p)

    def delete(self, key):
        p = os.path.join(self.root, key)
        os.remove(p)
        d = os.path.dirname(p)
        if d != self.root and not os.listdir(d):
            os.rmdir(d)


def destination():
    dest = env("DEST", required=True)
    if dest == "s3":
        return S3()
    if dest.startswith("dir:"):
        return Folder(dest[4:])
    sys.exit("publish: DEST must be s3 or dir:/path")


# ---------------------------------------------------------------- the job

class Job:
    def __init__(self):
        self.source = env("PUBLISH_SOURCE", required=True)
        self.prefix = env("PUBLISH_PREFIX", "smash").strip("/")
        if not re.fullmatch(r"[A-Za-z0-9_\-]+(/[A-Za-z0-9_\-]+)*", self.prefix):
            sys.exit("publish: PUBLISH_PREFIX must name a folder (everything else under it is deleted)")
        self.state_dir = env("PUBLISH_STATE", os.path.dirname(os.path.abspath(__file__)))
        self.max_age = int(env("PUBLISH_MAX_AGE", "10"))
        self.state_file = os.path.join(self.state_dir, "publish_state.json")
        self.log_file = os.path.join(self.state_dir, "publish.log")
        self.dest = None

    def log(self, msg):
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {msg}"
        print(line, flush=True)
        try:
            with open(self.log_file, "a") as f:
                f.write(line + "\n")
        except OSError:
            pass

    def published(self):
        try:
            with open(self.state_file) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def run(self, check=False, full=False):
        """Publish what changed. `full` also lists the host and deletes anything that should not be there."""
        files = collect(self.source)
        if not files:
            # An empty source means the server has not written yet or its folder is missing, not
            # that the boards should vanish. Leave the host as it is.
            if check:
                print("nothing in the source; the host would be left as it is")
            else:
                self.log("nothing in the source; leaving the host as it is")
            return 0
        want = {f"{self.prefix}/{rel}": data for rel, data in files.items()}
        hashes = {k: hashlib.sha256(v).hexdigest() for k, v in want.items()}
        before = self.published()
        changed = [k for k in want if before.get(k) != hashes[k]]
        gone = [k for k in before if k not in want]
        if not changed and not gone and not full and not check:
            return 0
        if check:
            for k in changed:
                print("would upload", mask(k), len(want[k]), "bytes")
            for k in gone:
                print("would delete", mask(k))
            if not changed and not gone:
                print("nothing to publish")
            return 0
        self.dest = self.dest or destination()
        for k in changed:
            self.dest.put(k, want[k], TYPES.get(os.path.splitext(k)[1], "application/octet-stream"), self.max_age)
            self.log(f"uploaded {mask(k)} ({len(want[k])} bytes)")
        stale = set(gone)
        if full or gone:
            stale |= {k for k in self.dest.listing(self.prefix + "/") if k not in want}
        for k in sorted(stale):
            self.dest.delete(k)
            self.log(f"deleted {mask(k)}")
        os.makedirs(self.state_dir, exist_ok=True)
        tmp = self.state_file + ".part"
        with open(tmp, "w") as f:
            json.dump(hashes, f)
        os.replace(tmp, self.state_file)
        return len(changed) + len(stale)

    def watch(self, every):
        self.log(f"watching every {every}s")
        delay, first = every, True
        while True:
            try:
                self.run(full=first)                # one full reconcile at start, then changes only
                first, delay = False, every
            except (urllib.error.URLError, OSError, ET.ParseError) as e:
                delay = min(delay * 2, 300)         # back off, keep the last good state on the host
                self.log(f"failed: {type(e).__name__} {getattr(e, 'code', '')} {getattr(e, 'reason', '')}; retry in {delay}s".replace("  ", " "))
            time.sleep(delay)


def selftest():
    """Amazon's published Signature Version 4 example for S3 (GET Object, 2013-05-24)."""
    _, sig = sign("GET", "examplebucket.s3.amazonaws.com", "/test.txt", {},
                  {"Range": "bytes=0-9", "x-amz-content-sha256": EMPTY_SHA, "x-amz-date": "20130524T000000Z"}, EMPTY_SHA,
                  "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "us-east-1", "20130524T000000Z")
    ok = sig == "f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"
    _, sig2 = sign("GET", "examplebucket.s3.amazonaws.com", "/", {"max-keys": "2", "prefix": "J"},
                   {"x-amz-content-sha256": EMPTY_SHA, "x-amz-date": "20130524T000000Z"}, EMPTY_SHA,
                   "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "us-east-1", "20130524T000000Z")
    ok2 = sig2 == "34b48302e7b5fa45bde8084f4b7868a86f0a534bc59db6670ed5711ef69dc6f7"
    print("signing, GET object example:", "ok" if ok else "MISMATCH")
    print("signing, list with query example:", "ok" if ok2 else "MISMATCH")
    return 0 if ok and ok2 else 1


if __name__ == "__main__":
    a = sys.argv[1:]
    if a == ["--selftest"]:
        sys.exit(selftest())
    job = Job()
    try:
        if a == ["--once"]:
            n = job.run(full=True)
            job.log(f"done, {n} change(s)")
        elif a == ["--check"]:
            job.run(check=True)
        elif len(a) == 2 and a[0] == "--watch" and a[1].isdigit():
            job.watch(max(2, int(a[1])))
        else:
            sys.exit(__doc__)
    except (urllib.error.URLError, OSError, ET.ParseError) as e:
        job.log(f"failed: {type(e).__name__} {getattr(e, 'code', '')} {getattr(e, 'reason', '')}")
        sys.exit(1)
