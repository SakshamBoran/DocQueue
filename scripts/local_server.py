"""Local mock of the whole pipeline, for developing the frontend without AWS.

It serves the frontend, imitates the REST API, accepts uploads like a
pre-signed S3 URL would, and processes them through an in-memory queue using
the real worker code (worker/ocr.py and worker/analyze.py). After each document
it "publishes" an event to two in-memory subscribers, like the SNS topic does
in AWS: a deadline indexer, and an email notifier that prints to this terminal.

Needs Tesseract installed locally (with the Hindi language pack for Hindi).

Usage (from the project root):
    pip install pillow pytesseract
    python scripts/local_server.py            # then open http://localhost:8000
    python scripts/local_server.py --fail     # simulate FAIL_MODE retries
    python scripts/local_server.py --fake-auth  # practise sign-up and sign-in with a fake Cognito
                                                # (verification codes are printed in this terminal)
"""

import argparse
import base64
import json
import os
import queue
import re
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote_plus, urlencode

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND = os.path.join(ROOT, "frontend")
sys.path.insert(0, os.path.join(ROOT, "worker"))

from analyze import IST, analyze  # noqa: E402

try:
    from ocr import run_ocr  # noqa: E402
except ImportError:
    print("pytesseract/pillow missing: install them with 'pip install pillow pytesseract'.")
    raise

DOCS = {}
DEADLINES = []
LOCK = threading.Lock()
JOBS = queue.Queue()
UPLOAD_DIR = tempfile.mkdtemp(prefix="docqueue-")
SETTINGS = {"fail": False, "max_receives": 3, "visibility_s": 4, "fake_auth": False}
PROFILES = {}
LOCAL_USER = {"sub": "local-user", "email": "student@thapar.edu", "name": "Test Student"}


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def today_ist():
    return datetime.now(IST).date().isoformat()


# ------------------------------------------------------------ "SNS" subscribers

def indexer_subscriber(event):
    with LOCK:
        DEADLINES[:] = [d for d in DEADLINES if d["docId"] != event["docId"]]
        for n, d in enumerate(event["dates"]):
            if d["kind"] in ("deadline", "event"):
                DEADLINES.append({**d, "docId": event["docId"], "filename": event["filename"],
                                  "docType": event["docType"], "docTypeLabel": event["docTypeLabel"],
                                  "id": f"{d['date']}_{event['docId']}_{n}"})
        DEADLINES.sort(key=lambda d: (d["date"], d["time"]))


def email_subscriber(event):
    upcoming = [d for d in event["dates"] if d["kind"] in ("deadline", "event") and d["date"] >= today_ist()]
    if not upcoming:  # same rule as the SNS filter policy: only documents with deadlines
        return
    print(f"\n  [email alert] {event['docTypeLabel']}: {event['filename']}")
    for d in upcoming:
        print(f"    - {d['kind'].upper():8} {d['date']} {d['time']:5}  {d['title']}")


SUBSCRIBERS = [indexer_subscriber, email_subscriber]


def publish(event):
    for subscriber in SUBSCRIBERS:
        threading.Thread(target=subscriber, args=(event,), daemon=True).start()


# ------------------------------------------------------------ "SQS + Lambda" worker

def worker_loop():
    """Imitates SQS + Lambda: retries after a visibility timeout, then DLQ."""
    while True:
        doc_id, receive_count = JOBS.get()
        with LOCK:
            doc = DOCS[doc_id]
            doc.update(status="PROCESSING", attempts=receive_count, startedAt=now_iso())
        time.sleep(0.6)
        try:
            if SETTINGS["fail"]:
                raise RuntimeError("Simulated worker failure (FAIL_MODE is on)")
            started = time.perf_counter()
            result = run_ocr(doc["path"], doc.get("lang", "eng"))
            ocr_ms = int((time.perf_counter() - started) * 1000)
            info = analyze(result["text"])
            with LOCK:
                doc.update(status="DONE", text=result["text"], wordCount=len(result["text"].split()),
                           ocrMs=ocr_ms, confidence=result["confidence"], quality=result["quality"],
                           lowConfidenceWords=result["lowConfidenceWords"],
                           processedAt=now_iso(), lastError="", **info)
            publish({"type": "DocumentProcessed", "docId": doc_id, "filename": doc["filename"],
                     "docType": info["docType"], "docTypeLabel": info["docTypeLabel"],
                     "dates": info["dates"]})
        except Exception as exc:  # noqa: BLE001
            final = receive_count >= SETTINGS["max_receives"]
            with LOCK:
                doc.update(status="FAILED" if final else "RETRYING", lastError=str(exc))
            if not final:
                threading.Timer(SETTINGS["visibility_s"],
                                JOBS.put, args=((doc_id, receive_count + 1),)).start()


SUMMARY_KEYS = ("docId", "filename", "status", "attempts", "createdAt", "uploadedAt", "startedAt",
                "processedAt", "ocrMs", "wordCount", "lastError", "lang", "language", "confidence",
                "quality", "docType", "docTypeLabel", "nextDate", "deadlineCount")


def summary(d, full=False):
    out = {k: d.get(k) for k in SUMMARY_KEYS}
    out["preview"] = (d.get("text") or "")[:160]
    if full:
        out.update(text=d.get("text") or "", dates=d.get("dates", []), amounts=d.get("amounts", []),
                   rooms=d.get("rooms", []), lowConfidenceWords=d.get("lowConfidenceWords", 0))
    return out


# ------------------------------------------------------------ "Cognito" (fake, for --fake-auth)

def fake_jwt(claims):
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")
    return f"{part({'alg': 'none'})}.{part(claims)}.fake"


COGNITO_USERS = {}


def cognito_error(kind, message):
    return 400, {"__type": kind, "message": message}


def tokens_for(user):
    claims = {"sub": user["sub"], "email": user["email"], "name": user["name"]}
    return {"AuthenticationResult": {"IdToken": fake_jwt(claims), "AccessToken": fake_jwt(claims),
                                     "RefreshToken": user["email"], "ExpiresIn": 3600}}


def new_code(user, why):
    user["code"] = f"{uuid.uuid4().int % 1000000:06d}"
    print(f"\n  [fake Cognito] {why} code for {user['email']}: {user['code']}")


def fake_cognito(action, body):
    """Just enough of the Cognito user pool API for the sign-in page."""
    email = str(body.get("Username", "")).lower()
    with LOCK:
        user = COGNITO_USERS.get(email)
        if action == "SignUp":
            if user:
                return cognito_error("UsernameExistsException", "User already exists")
            pw = body.get("Password", "")
            if len(pw) < 8 or not re.search(r"[a-z]", pw) or not re.search(r"\d", pw):
                return cognito_error("InvalidPasswordException", "Password did not conform with policy")
            attrs = {a["Name"]: a["Value"] for a in body.get("UserAttributes", [])}
            user = {"email": email, "name": attrs.get("name", ""), "password": pw,
                    "sub": uuid.uuid4().hex, "confirmed": False}
            COGNITO_USERS[email] = user
            new_code(user, "Verification")
            return 200, {"UserConfirmed": False, "UserSub": user["sub"]}
        if action in ("ConfirmSignUp", "ConfirmForgotPassword"):
            if not user or body.get("ConfirmationCode") != user.get("code"):
                return cognito_error("CodeMismatchException", "Invalid verification code provided")
            user["confirmed"] = True
            user.pop("code", None)
            if action == "ConfirmForgotPassword":
                user["password"] = body.get("Password", "")
            return 200, {}
        if action in ("ResendConfirmationCode", "ForgotPassword"):
            if user:
                new_code(user, "Verification" if action.startswith("Resend") else "Password reset")
            return 200, {"CodeDeliveryDetails": {"Destination": email, "DeliveryMedium": "EMAIL"}}
        if action == "InitiateAuth":
            params = body.get("AuthParameters", {})
            if body.get("AuthFlow") == "REFRESH_TOKEN_AUTH":
                user = COGNITO_USERS.get(params.get("REFRESH_TOKEN", ""))
                if not user:
                    return cognito_error("NotAuthorizedException", "Invalid Refresh Token")
                out = tokens_for(user)
                out["AuthenticationResult"].pop("RefreshToken")
                return 200, out
            user = COGNITO_USERS.get(str(params.get("USERNAME", "")).lower())
            if not user or user["password"] != params.get("PASSWORD"):
                return cognito_error("NotAuthorizedException", "Incorrect username or password.")
            if not user["confirmed"]:
                return cognito_error("UserNotConfirmedException", "User is not confirmed.")
            return 200, tokens_for(user)
        if action == "GlobalSignOut":
            return 200, {}
    return cognito_error("InvalidParameterException", f"Unsupported action {action}")


def claims_from(headers):
    auth = headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return dict(LOCAL_USER)
    try:
        payload = auth.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return dict(LOCAL_USER)


def profile_body(p):
    out = {k: p.get(k, "") for k in ("email", "name", "branch", "year", "createdAt")}
    out["alertsOn"] = bool(p.get("alertsOn"))
    out["reminderDays"] = int(p.get("reminderDays") or 0)
    out["alertStatus"] = "confirmed" if p.get("alertsOn") else "off"
    return out


def get_profile(claims):
    with LOCK:
        if claims["sub"] not in PROFILES:
            PROFILES[claims["sub"]] = {"email": claims.get("email", ""), "name": claims.get("name", ""),
                                       "branch": "", "year": "", "alertsOn": False, "reminderDays": 0,
                                       "createdAt": now_iso()}
        return PROFILES[claims["sub"]]


# ------------------------------------------------------------ "API Gateway + S3"

class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=FRONTEND, **kwargs)

    def log_message(self, fmt, *args):
        line = args[0] if args else ""
        if "/api/documents" not in line and "/api/deadlines" not in line:
            super().log_message(fmt, *args)

    def send_json(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path, _, qs = self.path.partition("?")
        if path == "/config.js":
            if SETTINGS["fake_auth"]:
                js = (b'window.DOCQUEUE_CONFIG = { apiUrl: window.location.origin + "/api", auth: '
                      b'{ endpoint: window.location.origin + "/fake-cognito/", clientId: "local" } };')
            else:
                js = b'window.DOCQUEUE_CONFIG = { apiUrl: window.location.origin + "/api" };'
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.send_header("Content-Length", str(len(js)))
            self.end_headers()
            self.wfile.write(js)
            return
        if path == "/api/documents":
            m = re.search(r"(?:^|&)q=([^&]*)", qs)
            q = unquote_plus(m.group(1)).strip().lower() if m else ""
            with LOCK:
                items = [d for d in DOCS.values()
                         if not q or q in (d.get("text") or "").lower() or q in d["filename"].lower()]
                items.sort(key=lambda d: d["createdAt"], reverse=True)
                docs = [summary(d) for d in items]
            self.send_json(200, {"count": len(docs), "query": q, "documents": docs})
            return
        if path == "/api/profile":
            self.send_json(200, profile_body(get_profile(claims_from(self.headers))))
            return
        if path == "/api/deadlines":
            with LOCK:
                items = [d for d in DEADLINES if d["date"] >= today_ist()][:50]
            self.send_json(200, {"today": today_ist(), "count": len(items), "deadlines": items})
            return
        m = re.fullmatch(r"/api/documents/([a-f0-9]{32})", path)
        if m:
            with LOCK:
                d = DOCS.get(m.group(1))
                body = summary(d, full=True) if d else None
            if body:
                self.send_json(200, body)
            else:
                self.send_json(404, {"error": "Document not found."})
            return
        super().do_GET()

    def do_POST(self):
        if self.path == "/fake-cognito/":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            action = self.headers.get("X-Amz-Target", "").split(".")[-1]
            status, out = fake_cognito(action, body)
            self.send_json(status, out)
            return
        if self.path != "/api/upload-url":
            self.send_json(404, {"error": "Not found"})
            return
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length) or b"{}")
        if body.get("contentType") not in ("image/png", "image/jpeg"):
            self.send_json(400, {"error": "Only PNG and JPEG images are supported."})
            return
        lang = body.get("language", "eng")
        if lang not in ("eng", "eng+hin"):
            self.send_json(400, {"error": "Language must be 'eng' or 'eng+hin'."})
            return
        doc_id = uuid.uuid4().hex
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(body.get("filename") or "doc"))
        with LOCK:
            DOCS[doc_id] = {"docId": doc_id, "filename": name, "status": "UPLOADING",
                            "createdAt": now_iso(), "attempts": 0, "lang": lang}
        url = f"http://{self.headers['Host']}/local-s3/{doc_id}"
        self.send_json(200, {"docId": doc_id, "key": f"uploads/{doc_id}/{name}",
                             "uploadUrl": url, "expiresIn": 300})

    def do_DELETE(self):
        m = re.fullmatch(r"/api/deadlines/(\d{4}-\d{2}-\d{2}_[a-f0-9]{32}_\d{1,3})", self.path)
        if not m:
            self.send_json(400, {"error": "Invalid deadline id."})
            return
        with LOCK:
            before = len(DEADLINES)
            DEADLINES[:] = [d for d in DEADLINES if d.get("id") != m.group(1)]
            removed = len(DEADLINES) < before
        if removed:
            self.send_json(200, {"removed": m.group(1)})
        else:
            self.send_json(404, {"error": "That event was already removed."})

    def do_PUT(self):
        if self.path == "/api/profile":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            if "year" in body and str(body["year"]) not in ("", "1", "2", "3", "4", "5"):
                self.send_json(400, {"error": "Year must be 1 to 5."})
                return
            profile = get_profile(claims_from(self.headers))
            with LOCK:
                for key in ("name", "branch", "year", "alertsOn", "reminderDays"):
                    if key in body:
                        profile[key] = body[key]
            self.send_json(200, profile_body(profile))
            return
        m = re.fullmatch(r"/local-s3/([a-f0-9]{32})", self.path)
        if not m or m.group(1) not in DOCS:
            self.send_json(404, {"error": "Unknown upload"})
            return
        doc_id = m.group(1)
        length = int(self.headers.get("Content-Length", 0))
        path = os.path.join(UPLOAD_DIR, doc_id)
        with open(path, "wb") as f:
            f.write(self.rfile.read(length))
        with LOCK:
            DOCS[doc_id].update(path=path, uploadedAt=now_iso())
        JOBS.put((doc_id, 1))  # the "S3 event -> SQS" step
        self.send_response(200)
        self.end_headers()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--fail", action="store_true", help="simulate FAIL_MODE")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--fake-auth", action="store_true", help="pretend Cognito sign-in")
    args = parser.parse_args()
    SETTINGS["fail"] = args.fail
    SETTINGS["fake_auth"] = args.fake_auth

    for _ in range(args.workers):
        threading.Thread(target=worker_loop, daemon=True).start()

    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"DocQueue local mock running at http://localhost:{args.port}"
          f"{'  (FAIL_MODE on)' if args.fail else ''}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
