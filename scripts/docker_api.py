import io
import json
import sys
import tarfile
from pathlib import Path

PIPE = r"\\.\pipe\docker_engine"


def _decode_chunked(body: bytes) -> bytes:
    out = bytearray()
    i = 0
    while True:
        j = body.find(b"\r\n", i)
        if j < 0:
            break
        size_line = body[i:j].split(b";")[0].strip()
        try:
            size = int(size_line, 16)
        except ValueError:
            break
        if size == 0:
            break
        i = j + 2
        out += body[i:i + size]
        i += size + 2
    return bytes(out)


def docker_request(method: str, path: str, body: bytes = b"", headers: dict | None = None):
    hdrs = {"Host": "docker", "Connection": "close"}
    if body:
        hdrs["Content-Length"] = str(len(body))
    if headers:
        hdrs.update(headers)
    raw = f"{method} {path} HTTP/1.1\r\n" + "".join(
        f"{k}: {v}\r\n" for k, v in hdrs.items()
    ) + "\r\n"
    with open(PIPE, "r+b", buffering=0) as pipe:
        pipe.write(raw.encode("utf-8") + body)
        chunks = []
        while True:
            chunk = pipe.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
    data = b"".join(chunks)
    head, _, payload = data.partition(b"\r\n\r\n")
    status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
    status = int(status_line.split(" ")[1])
    if b"transfer-encoding: chunked" in head.lower():
        payload = _decode_chunked(payload)
    return status, payload


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "ps"
    if cmd == "ps":
        status, payload = docker_request("GET", "/containers/json?all=1")
        print(status)
        for c in json.loads(payload):
            print(c["Id"][:12], c["Names"], c["State"], c["Image"])
    elif cmd == "inspect":
        status, payload = docker_request("GET", "/containers/json?all=1")
        for c in json.loads(payload):
            print(c["Id"][:12], c["Names"])
            status, p = docker_request("GET", f"/containers/{c['Id']}/json")
            info = json.loads(p)
            print("  mounts:", [(m.get("Source"), m.get("Destination")) for m in info.get("Mounts", [])])
            print("  workdir:", info["Config"].get("WorkingDir"), "cmd:", info["Config"].get("Cmd"))
    elif cmd == "restart":
        name = sys.argv[2]
        status, payload = docker_request("POST", f"/containers/{name}/restart?t=5")
        print("restart", status, payload[:300])
    elif cmd == "copy":
        name = sys.argv[2]
        local = Path(sys.argv[3])
        dest_dir = sys.argv[4]
        if not dest_dir.startswith("/"):
            dest_dir = "/" + dest_dir
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            tar.add(local, arcname=local.name)
        body = buf.getvalue()
        status, payload = docker_request(
            "PUT",
            f"/containers/{name}/archive?path={dest_dir}",
            body=body,
            headers={"Content-Type": "application/x-tar"},
        )
        print("copy", local.name, "->", dest_dir, status, payload[:300])
    elif cmd == "logs":
        name = sys.argv[2]
        tail = sys.argv[3] if len(sys.argv) > 3 else "80"
        status, payload = docker_request(
            "GET", f"/containers/{name}/logs?stdout=1&stderr=1&tail={tail}"
        )
        print(status, payload.decode("utf-8", "replace")[:8000])


if __name__ == "__main__":
    main()
