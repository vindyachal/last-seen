"""Use Last Seen from a phone on the same Wi-Fi.

Off until you switch it on. The connection is encrypted with a certificate made on this Mac, and a phone
must be paired once with a code that is only shown on the Mac. Everything still runs on the Mac."""
import base64, hashlib, hmac, ipaddress, json, os, re, secrets, socket, ssl, subprocess, sys, tempfile, threading, time
from http.server import ThreadingHTTPServer
from pathlib import Path

import cv2
import numpy as np

CODE_LIFE, TRIES = 600, 5            # seconds a pairing code works, and wrong tries before it is cancelled
OPENSSL = "/usr/bin/openssl"


def host_name():
    try: name = subprocess.run(["/usr/sbin/scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5).stdout.strip()
    except OSError: name = ""
    return (name or socket.gethostname().split(".")[0]).lower() + ".local"


def addresses():
    """This computer's addresses on home networks."""
    try: text = subprocess.run(["/sbin/ifconfig"], capture_output=True, text=True, timeout=5).stdout
    except OSError: text = ""
    found = [ipaddress.ip_address(a) for a in re.findall(r"\binet (\d+\.\d+\.\d+\.\d+)", text)]
    return [str(a) for a in found if a.is_private and not a.is_loopback and not a.is_link_local]


def make_certificate(folder, name, ips):
    """A certificate for this Mac only. The key that signed it is thrown away, so it can never sign for anything else."""
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        names = ",".join([f"DNS:{name}", "DNS:localhost", *(f"IP:{i}" for i in ips)])
        (t / "c.cnf").write_text(f"""[req]
distinguished_name=dn
prompt=no
[dn]
CN=Last Seen on {name}
[ca]
basicConstraints=critical,CA:TRUE,pathlen:0
keyUsage=critical,keyCertSign
subjectKeyIdentifier=hash
nameConstraints=critical,permitted;DNS:{name},permitted;DNS:localhost
[leaf]
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName={names}
""")
        def run(*a): subprocess.run([OPENSSL, *map(str, a)], check=True, capture_output=True, timeout=30, cwd=tmp)
        for k in ("ca", "leaf"): run("ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", t / f"{k}.key")
        run("req", "-new", "-x509", "-sha256", "-days", 800, "-key", t / "ca.key", "-config", t / "c.cnf", "-extensions", "ca", "-out", t / "ca.crt")
        run("req", "-new", "-sha256", "-key", t / "leaf.key", "-subj", f"/CN={name}", "-config", t / "c.cnf", "-out", t / "leaf.csr")
        run("x509", "-req", "-sha256", "-days", 800, "-in", t / "leaf.csr", "-CA", t / "ca.crt", "-CAkey", t / "ca.key",
            "-set_serial", secrets.randbits(63), "-extfile", t / "c.cnf", "-extensions", "leaf", "-out", t / "leaf.crt")
        (folder / "chain.pem").write_text((t / "leaf.crt").read_text() + (t / "ca.crt").read_text())
        (folder / "last-seen.crt").write_bytes((t / "ca.crt").read_bytes())
        (folder / "key.pem").write_bytes((t / "leaf.key").read_bytes()); os.chmod(folder / "key.pem", 0o600)


class SecureServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler, context):
        self.context, self.knock = context, None         # knock: the last other device that reached us
        super().__init__(address, handler)

    def process_request_thread(self, request, client):
        if client[0] not in ("127.0.0.1", *addresses()): self.knock = (client[0], time.time())
        try:                                             # here, so that one slow phone can't hold up the others
            request.settimeout(30)
            request = self.context.wrap_socket(request, server_side=True)
        except OSError:
            return self.shutdown_request(request)
        super().process_request_thread(request, client)

    def handle_error(self, request, client):
        if not isinstance(sys.exc_info()[1], OSError): super().handle_error(request, client)      # a phone went away: not an error


class Phone:
    def __init__(self, folder, handler, port):
        self.dir, self.handler, self.port = Path(folder) / "phone", handler, port
        self.lock, self.server, self.awake = threading.RLock(), None, None
        self.code, self.until, self.wrong = None, 0, 0
        self.file = self.dir / "phone.json"
        self.saved = json.loads(self.file.read_text()) if self.file.exists() else dict(on=False, devices=[])
        self.name = host_name()

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        new = self.file.with_suffix(".new"); new.write_text(json.dumps(self.saved)); new.replace(self.file)

    # ---- on and off
    def turn_on(self):
        with self.lock:
            if self.server: return
            if self.saved.get("name") != self.name or not all((self.dir / f).exists() for f in ("chain.pem", "key.pem", "last-seen.crt")):
                make_certificate(self.dir, self.name, addresses())      # again if this Mac was renamed
                self.saved["name"] = self.name
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(str(self.dir / "chain.pem"), str(self.dir / "key.pem"))
            self.server = SecureServer(("0.0.0.0", self.port), self.handler, context)
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
            try: self.awake = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])       # the phone can't reach a sleeping Mac
            except OSError: pass
            self.saved["on"] = True; self.save()

    def turn_off(self):
        with self.lock:
            if self.server: self.server.shutdown(); self.server.server_close()
            if self.awake: self.awake.terminate(); self.awake.wait()
            self.server = self.awake = self.code = None
            self.saved["on"] = False; self.save()

    # ---- pairing
    def new_code(self):
        with self.lock:
            self.code, self.until, self.wrong = f"{secrets.randbelow(10 ** 6):06d}", time.time() + CODE_LIFE, 0

    def pair(self, code, agent):
        """A secret for this phone if the code is right. A code works once."""
        with self.lock:
            if not self.code or time.time() > self.until: return None
            if not hmac.compare_digest(re.sub(r"\D", "", str(code)).encode(), self.code.encode()):
                self.wrong += 1
                if self.wrong >= TRIES: self.code = None
                return None
            self.code, token = None, secrets.token_urlsafe(32)
            kind = next((k for k in ("iPhone", "iPad", "Android") if k in agent), "Other device")
            self.saved["devices"].append(dict(id=secrets.token_hex(4), name=kind, added=time.strftime("%d %b %Y, %H:%M"), hash=self.hash(token)))
            self.save()
            return token

    @staticmethod
    def hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def device(self, token):
        h = self.hash(token or "")
        with self.lock:
            return next((d for d in self.saved["devices"] if hmac.compare_digest(d["hash"], h)), None)

    def forget(self, i):
        with self.lock:
            self.saved["devices"] = [d for d in self.saved["devices"] if d["id"] != i]; self.save()

    # ---- for the page on the Mac
    def info(self):
        with self.lock:
            on, live = bool(self.server), bool(self.code) and time.time() < self.until
            # the number address first: many phones, above all Android ones, can't find a computer by its name
            named, ips = f"https://{self.name}:{self.port}", addresses()
            url = f"https://{ips[0]}:{self.port}" if ips else named
            knock = self.server.knock if on else None
            out = dict(on=on, url=url, other=named if ips else None, wifi=bool(ips),
                       knock=knock[0] if knock and time.time() - knock[1] < 120 else None, code=self.code if on and live else None,
                       devices=[{k: d[k] for k in ("id", "name", "added")} for d in self.saved["devices"]])
            if out["code"]:
                q = cv2.QRCodeEncoder.create().encode(f"{url}/#{self.code}")
                q = cv2.copyMakeBorder(q, 3, 3, 3, 3, cv2.BORDER_CONSTANT, value=255)
                png = cv2.imencode(".png", cv2.resize(q, None, fx=8, fy=8, interpolation=cv2.INTER_NEAREST))[1]
                out["qr"] = "data:image/png;base64," + base64.b64encode(png).decode()
            return out

    def hosts(self):
        return {f"{h}:{self.port}" for h in (self.name, "localhost", *addresses())}
