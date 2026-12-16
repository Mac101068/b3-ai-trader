import os

base = r"C:\Users\Lucas\AppData\Roaming\MetaQuotes\Terminal\29E91DA909EB4475AB204481D1C2CE7D"
p = os.path.join(base, "logs", "20261216.log")
raw = open(p, "rb").read()
try:
    text = raw.decode("utf-16")
except UnicodeDecodeError:
    text = raw.decode("utf-8", "ignore")
lines = text.splitlines()
print("total", len(lines), "arquivo", os.path.getsize(p), flush=True)
for l in lines[-80:]:
    print(l, flush=True)
