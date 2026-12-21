import os

pipes = []
try:
    pipes = [p for p in os.listdir(r"\\.\pipe") if "docker" in p.lower()]
except Exception as e:
    print("list pipes err", e)
print("pipes:", pipes)
for name in [p for p in pipes if p in ("docker_engine", "dockerDesktopLinuxEngine")]:
    path = "\\\\.\\pipe\\" + name
    try:
        f = open(path, "r+b", buffering=0)
        f.write(b"GET /version HTTP/1.1\r\nHost: docker\r\nConnection: close\r\n\r\n")
        data = b""
        while len(data) < 5000:
            chunk = f.read(4096)
            if not chunk:
                break
            data += chunk
        print(name, "->", data[:600])
        f.close()
    except Exception as e:
        print(name, "ERR", type(e).__name__, e)
